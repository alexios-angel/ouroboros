//! Which source file has what, and which of it others use.

use std::sync::atomic::{AtomicBool, Ordering};

use ouro_files::Files;
use ouro_program::{Sources, Start};
use rayon::prelude::*;

use super::Kept;
use super::mentions::Global;
use crate::ground::Ground;
use crate::order::Lists;

/// What says of a function that somebody outside of the program calls it.
const ASKED_FOR: Sources = Sources::ENTRY.with(Sources::EXPORT);

/// Where everything in a program goes.
pub(crate) struct Plan {
    pub files: Files,
    /// The path of the header that each file has if others use something of it.
    pub headers: Vec<String>,
    /// The functions of each file, by their numbers.
    pub functions: Lists,
    /// Of each function, whether more than its file uses it.
    pub shared: Vec<bool>,
    /// What is in memory, the lowest address first.
    pub globals: Vec<Placed>,
    /// What of it each file defines, by the places there.
    pub defined: Lists,
}

/// Something in memory that has a file.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) struct Placed {
    pub global: Global,
    /// The file that defines it.
    pub file: u32,
    /// Whether others use it too.
    pub is_shared: bool,
}

impl Plan {
    pub fn of(files: Files, kept: &[Option<Kept>], ground: &Ground<'_>) -> Self {
        let globals = placed(&uses(kept, &files.of));
        Self {
            headers: files.headers(&["ouro.h"]),
            functions: gathered(files.of.iter().copied(), files.names.len()),
            shared: shared(kept, &files.of, ground),
            defined: gathered(globals.iter().map(|one| one.file), files.names.len()),
            globals,
            files,
        }
    }

    /// What is at an address that a function mentions.
    pub fn global(&self, address: u64) -> &Placed {
        let globals = &self.globals;
        let at = globals.binary_search_by_key(&address, |one| one.global.address);
        &globals[at.expect("every one that is mentioned has a file")]
    }

    /// Whether others use something that a file has.
    pub fn is_used(&self, file: usize) -> bool {
        let mut functions = self.functions.of(file).iter();
        let mut defined = self.defined.of(file).iter();
        functions.any(|function| self.shared[*function as usize])
            || defined.any(|global| self.globals[*global as usize].is_shared)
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

/// Of each function, whether another file mentions it or somebody outside of
/// the program calls it.
fn shared(kept: &[Option<Kept>], of: &[u32], ground: &Ground<'_>) -> Vec<bool> {
    let shared: Vec<AtomicBool> = of.iter().map(|_| AtomicBool::new(false)).collect();
    let share = |function: usize| shared[function].store(true, Ordering::Relaxed);
    kept.par_iter().zip(of).for_each(|(kept, file)| {
        let mentioned = kept.iter().flat_map(|kept| &kept.mentions.functions);
        let mentioned = mentioned.map(|other| *other as usize);
        mentioned
            .filter(|other| of[*other] != *file)
            .for_each(share);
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
}

/// All uses, each file once for each address.
fn uses(kept: &[Option<Kept>], of: &[u32]) -> Vec<Use> {
    let each = kept.par_iter().zip(of).flat_map_iter(|(kept, file)| {
        let globals = kept.iter().flat_map(|kept| &kept.mentions.globals);
        globals.map(|global| Use {
            address: global.address,
            file: *file,
            size: global.size,
        })
    });
    let mut uses: Vec<Use> = each.collect();
    uses.par_sort_unstable();
    uses.dedup();
    uses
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
        },
        file: owners[at].unwrap_or_else(|| home(users, before[at], after[at])),
        is_shared: owners[at].is_none(),
    });
    each.collect()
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
        });
        assert_eq!(placed(&uses)[0].global.size, 16);
    }

    #[test]
    fn each_file_has_its_functions_in_order() {
        let lists = gathered([2, 0, 2, 0].into_iter(), 4);
        let lists: Vec<_> = (0..4).map(|file| lists.of(file)).collect();
        assert_eq!(lists, [&[1, 3][..], &[], &[0, 2], &[]]);
    }
}
