//! Which source file has what, and which of it others use.

use std::sync::atomic::{AtomicBool, Ordering};

use ouro_files::Files;
use ouro_program::{Sources, Start};
use ouro_tree::Ty;
use rayon::prelude::*;

use super::Kept;
use super::data::Data;
use super::mentions::{Global, Mentions};
use super::structures::{COMMON, Shared};
use crate::ground::Ground;
use crate::order::Lists;

/// What says of a function that somebody outside of the program calls it.
const ASKED_FOR: Sources = Sources::ENTRY.with(Sources::EXPORT);

/// Where everything in a program goes.
pub(crate) struct Plan {
    pub files: Files,
    /// The path of the header that each file has if others use something of it,
    /// and last that of the one for the structures that several have.
    pub headers: Vec<String>,
    /// The functions of each file, by their numbers.
    pub functions: Lists,
    /// Of each function, whether more than its file uses it.
    pub shared: Vec<bool>,
    /// What is in memory, the lowest address first.
    pub globals: Vec<Placed>,
    /// What of it each file defines, by the places there.
    pub defined: Lists,
    pub structures: Shared,
}

/// Something in memory that has a file.
pub(crate) struct Placed {
    pub global: Global,
    /// The file that defines it.
    pub file: u32,
    /// Whether others use it too.
    pub is_shared: bool,
    /// What it holds the addresses of when the program starts.
    pub mentions: Mentions,
}

impl Plan {
    /// Where all goes that there is of these functions, but for the structures.
    pub fn of(files: Files, kept: &[Option<Kept>], data: &Data<'_>) -> Self {
        let globals = with_named(placed(&uses(kept, &files.of)), data);
        let mut headers = files.headers(&["ouro.h", COMMON]);
        headers.push(COMMON.to_owned());
        Self {
            headers,
            functions: gathered(files.of.iter().copied(), files.names.len()),
            shared: shared(kept, &globals, &files.of, data.ground()),
            defined: gathered(globals.iter().map(|one| one.file), files.names.len()),
            structures: Shared::default(),
            globals,
            files,
        }
    }

    /// What is at an address that a function mentions, or some data.
    pub fn global(&self, address: u64) -> &Placed {
        let at = index_of(&self.globals, address);
        &self.globals[at.expect("every one that is mentioned has a file")]
    }

    /// Whether others use something that a file has.
    pub fn is_used(&self, file: usize) -> bool {
        let mut functions = self.functions.of(file).iter();
        let mut defined = self.defined.of(file).iter();
        functions.any(|function| self.shared[*function as usize])
            || defined.any(|global| self.globals[*global as usize].is_shared)
            || self.structures.others.contains_key(&file)
    }
}

/// For each of so many files the places at which it stands.
fn gathered(files: impl Iterator<Item = u32>, count: usize) -> Lists {
    let mut pairs: Vec<(u32, u32)> = files.zip(0..).collect();
    pairs.par_sort_unstable();
    let mut pairs = pairs.into_iter().peekable();
    let mut lists = Lists::new();
    for file in 0..count as u32 {
        let next = || pairs.next_if(|pair| pair.0 == file);
        lists.push(std::iter::from_fn(next).map(|pair| pair.1));
    }
    lists
}

/// The place of what is at an address among all that is in memory.
fn index_of(globals: &[Placed], address: u64) -> Option<usize> {
    let at = globals.binary_search_by_key(&address, |one| one.global.address);
    at.ok()
}

/// Of each function, whether another file mentions it or somebody outside of
/// the program calls it.
fn shared(kept: &[Option<Kept>], globals: &[Placed], of: &[u32], ground: &Ground<'_>) -> Vec<bool> {
    let shared: Vec<AtomicBool> = of.iter().map(|_| AtomicBool::new(false)).collect();
    let share = |function: usize| shared[function].store(true, Ordering::Relaxed);
    let functions = kept.par_iter().zip(of);
    let functions = functions.filter_map(|(kept, file)| Some((&kept.as_ref()?.mentions, *file)));
    let data = globals.par_iter().map(|one| (&one.mentions, one.file));
    functions.chain(data).for_each(|(mentions, file)| {
        let mentioned = mentions.functions.iter().map(|other| *other as usize);
        mentioned.filter(|other| of[*other] != file).for_each(share);
    });
    let starts = ground.program.functions().iter();
    let is_main = |start: &Start| ground.program.name_at(start.address) == Some("main");
    let asked_for = starts.filter(|start| start.said_by.has(ASKED_FOR) || is_main(start));
    let asked_for = asked_for.filter_map(|start| ground.functions.index_of(start.address));
    asked_for.for_each(share);
    shared.into_iter().map(AtomicBool::into_inner).collect()
}

/// That a file uses something in memory.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Use {
    address: u64,
    file: u32,
    size: u64,
    holds: Option<Ty>,
}

/// All that the functions make of what is in memory, by its address.
fn uses(kept: &[Option<Kept>], of: &[u32]) -> Vec<Use> {
    let each = kept.par_iter().zip(of).flat_map_iter(|(kept, file)| {
        let kept = kept.iter();
        kept.flat_map(|kept| uses_by(&kept.mentions, *file))
    });
    let mut uses: Vec<Use> = each.collect();
    uses.par_sort_unstable();
    uses
}

/// What something in a file makes of what is in memory.
fn uses_by(mentions: &Mentions, file: u32) -> impl Iterator<Item = Use> {
    mentions.globals.iter().map(move |global| Use {
        address: global.address,
        file,
        size: global.size,
        holds: global.holds,
    })
}

/// These, all that their data names, and what the data of that names in turn.
/// What only data names is in the file of that.
fn with_named(mut fresh: Vec<Placed>, data: &Data<'_>) -> Vec<Placed> {
    let mut known: Vec<Placed> = Vec::new();
    while !fresh.is_empty() {
        let each = fresh.par_iter_mut();
        each.for_each(|one| one.mentions = data.look_into(&mut one.global));
        let named = fresh.par_iter();
        let named = named.flat_map_iter(|one| uses_by(&one.mentions, one.file));
        let mut named: Vec<Use> = named.collect();
        known.append(&mut fresh);
        known.par_sort_unstable_by_key(|one| one.global.address);
        named.retain(|one| index_of(&known, one.address).is_none());
        named.par_sort_unstable();
        fresh = placed(&named);
    }
    share_named(&mut known);
    known
}

/// Note which of them the data of another file names.
fn share_named(globals: &mut [Placed]) {
    let others = globals.par_iter().flat_map_iter(|one| {
        let named = one.mentions.globals.iter();
        let named = named.filter_map(|global| index_of(globals, global.address));
        named.filter(|at| globals[*at].file != one.file)
    });
    let others: Vec<usize> = others.collect();
    for at in others {
        globals[at].is_shared = true;
    }
}

/// Give each thing in memory to a file: to the only one that uses it, or else
/// to the one whose own things are around it. A linker puts what the files
/// have there in the order of the files.
fn placed(uses: &[Use]) -> Vec<Placed> {
    let users: Vec<&[Use]> = uses.chunk_by(|a, b| a.address == b.address).collect();
    let owners = users.iter().map(|users| {
        let (first, last) = (users[0].file, users[users.len() - 1].file);
        (first == last).then_some(first)
    });
    let owners: Vec<Option<u32>> = owners.collect();
    let before = nearest(owners.iter());
    let mut after = nearest(owners.iter().rev());
    after.reverse();
    let each = users.iter().enumerate().map(|(at, users)| Placed {
        global: Global {
            address: users[0].address,
            size: users.iter().map(|one| one.size).max().unwrap_or(0),
            holds: holds(users),
        },
        file: owners[at].unwrap_or_else(|| home(users, before[at], after[at])),
        is_shared: owners[at].is_none(),
        mentions: Mentions::default(),
    });
    each.collect()
}

/// What most users take the numbers in something for: the narrower ones, where
/// as many take it for others.
fn holds(users: &[Use]) -> Option<Ty> {
    let mut held: Vec<Ty> = users.iter().filter_map(|one| one.holds).collect();
    held.sort_unstable_by_key(|ty| std::cmp::Reverse(*ty));
    let most = held.chunk_by(|one, other| one == other);
    most.max_by_key(|same| same.len()).map(|same| same[0])
}

/// For each place the last owner up to there.
fn nearest<'a>(owners: impl Iterator<Item = &'a Option<u32>>) -> Vec<Option<u32>> {
    let last = owners.scan(None, |last, owner| {
        *last = owner.or(*last);
        Some(*last)
    });
    last.collect()
}

/// The file that defines what several use, by the owners of what is before and
/// after it.
fn home(users: &[Use], before: Option<u32>, after: Option<u32>) -> u32 {
    let uses = |file: &u32| users.iter().any(|one| one.file == *file);
    let around = before.filter(|_| before == after);
    let around = around.or_else(|| before.filter(uses));
    around
        .or_else(|| after.filter(uses))
        .unwrap_or(users[0].file)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What is in memory at 0, 8, 16 and so on, by the files that use it.
    fn placed_by(users: &[&[u32]]) -> Vec<(u32, bool)> {
        let uses = (0..).step_by(8).zip(users).flat_map(|(address, files)| {
            files.iter().map(move |file| Use {
                address,
                file: *file,
                size: 8,
                holds: None,
            })
        });
        let placed = placed(&uses.collect::<Vec<_>>());
        placed.iter().map(|one| (one.file, one.is_shared)).collect()
    }

    #[test]
    fn what_one_file_uses_is_its_own() {
        assert_eq!(placed_by(&[&[3], &[1]]), [(3, false), (1, false)]);
        assert_eq!(placed_by(&[]), []);
    }

    #[test]
    fn what_several_use_is_in_the_file_around_it() {
        // Between two of the same file, although that does not use it.
        assert_eq!(placed_by(&[&[7], &[2, 5], &[7]])[1], (7, true));
        // At the border of two files, one of which uses it.
        assert_eq!(placed_by(&[&[5], &[1, 5], &[2]])[1], (5, true));
        assert_eq!(placed_by(&[&[1], &[1], &[0, 2], &[2]])[2], (2, true));
        // Others that are shared say nothing of where they are.
        assert_eq!(placed_by(&[&[4], &[5, 6], &[5, 6], &[4]])[2], (4, true));
        // Nobody around it uses it, or there is nobody.
        assert_eq!(placed_by(&[&[1], &[8, 9], &[2]])[1], (8, true));
        assert_eq!(placed_by(&[&[8, 9]]), [(8, true)]);
    }

    #[test]
    fn the_largest_size_that_is_mentioned_counts() {
        let uses = [(0, 1, 4), (0, 2, 16), (0, 3, 1)];
        let uses = uses.map(|(address, file, size)| Use {
            address,
            file,
            size,
            holds: None,
        });
        assert_eq!(placed(&uses)[0].global.size, 16);
    }

    #[test]
    fn most_users_say_what_the_numbers_are() {
        let [byte, word] = [8, 32].map(Ty::unsigned);
        let taken = |types: &[Option<Ty>]| {
            let uses = types.iter().zip(0..).map(|(holds, file)| Use {
                address: 0,
                file,
                size: 12,
                holds: *holds,
            });
            placed(&uses.collect::<Vec<_>>())[0].global.holds
        };
        assert_eq!(
            taken(&[Some(word), None, Some(byte), Some(word)]),
            Some(word)
        );
        assert_eq!(taken(&[Some(byte), Some(word)]), Some(byte));
        assert_eq!(taken(&[None, None]), None);
    }

    #[test]
    fn a_file_has_a_header_for_a_structure_alone() {
        let none = || gathered(std::iter::empty(), 1);
        let plan = |structures| Plan {
            files: Files {
                of: Vec::new(),
                names: vec!["a.c".to_owned()],
            },
            headers: vec!["a.h".to_owned()],
            functions: none(),
            shared: Vec::new(),
            globals: Vec::new(),
            defined: none(),
            structures,
        };
        let mut shared = Shared::default();
        shared.others.insert(0, ["s_1_1".into()].into());
        assert!(plan(shared).is_used(0));
        assert!(!plan(Shared::default()).is_used(0));
    }

    #[test]
    fn each_file_has_its_functions_in_order() {
        let lists = gathered([2, 0, 2, 0].into_iter(), 4);
        let lists: Vec<_> = (0..4).map(|file| lists.of(file)).collect();
        assert_eq!(lists, [&[1, 3][..], &[], &[0, 2], &[]]);
    }
}
