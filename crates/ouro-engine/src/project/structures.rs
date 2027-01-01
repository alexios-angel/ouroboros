//! Where the structures of a program are defined.
//!
//! All that have the same in them are one, called after the first function that
//! has it. Where functions of several files have it, it stands in a header of
//! its own, `structures.h`. Any other stands in the file of its function: in the
//! header where another file uses it, and else before the functions.

use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};
use std::hash::{BuildHasher, Hash};
use std::iter::once;
use std::sync::atomic::{AtomicUsize, Ordering};

use hashbrown::HashTable;
use ouro_files::Files;
use rayon::prelude::*;
use rustc_hash::{FxBuildHasher, FxHashMap, FxHashSet};
use smallvec::SmallVec;

use super::Kept;
use super::needs::{Headers, words};
use super::source::{START, Writer, put_block, put_structures};
use crate::ground::Ground;

/// The header with the structures that several files have.
pub(crate) const COMMON: &str = "structures.h";

/// Into how many parts the structures of a program are divided where each is
/// looked for among the others.
const PARTS: u64 = 16;

/// What stands before the first of those.
const HEADING: &str = "
// Structures that functions of several files have. Two things that only look
// alike may share one.
";

/// The structures that have to stand in a header.
#[derive(Default)]
pub(crate) struct Shared {
    /// Those that several files have.
    pub common: FxHashSet<Box<str>>,
    /// Those that other files use than the one that has them, by that.
    pub others: BTreeMap<usize, BTreeSet<Box<str>>>,
}

/// What structures are called instead in the C of a function: each name, and
/// the other one after it.
#[derive(Default)]
pub(super) struct Names(Box<str>);

/// A structure that a function has.
struct Own<'a> {
    /// The number of the function.
    function: usize,
    /// The file of that.
    file: u32,
    name: &'a str,
    /// What is after the name.
    parts: &'a str,
}

/// The structures of all functions, in the order of those.
struct All<'a> {
    own: Vec<Own<'a>>,
    /// Where those of each function begin there. The last number is where all
    /// of them end.
    starts: Vec<usize>,
    /// Where the functions start, the lowest first.
    entries: &'a [u64],
}

/// The same, where each goes by the name of the first that has the same in it.
struct Joined<'a> {
    all: All<'a>,
    /// For each structure that first one.
    first: Vec<usize>,
}

/// Leave one structure of all that have the same in them: that of the first
/// function. Gives those that have to stand in a header.
pub(crate) fn share(kept: &mut [Option<Kept>], files: &Files, ground: &Ground<'_>) -> Shared {
    let common = join(kept, files, ground.functions.starts());
    let each = kept.par_iter().zip(&files.of);
    let each = each.flat_map_iter(|(kept, user)| {
        let names = kept.iter().flat_map(|kept| &kept.mentions.types);
        let names = names.filter(|name| !common.contains(*name));
        let homes = names.filter_map(|name| Some((home(name, files, ground)?, name.clone())));
        homes.filter(|(home, _)| *home != *user as usize)
    });
    let each: Vec<_> = each.collect();
    let mut others = BTreeMap::<_, BTreeSet<_>>::new();
    for (home, name) in each {
        others.entry(home).or_default().insert(name);
    }
    Shared { common, others }
}

/// Call all structures that have the same in them what the first is called.
/// Gives those that functions of several files have.
fn join(kept: &mut [Option<Kept>], files: &Files, entries: &[u64]) -> FxHashSet<Box<str>> {
    let texts = kept.par_iter_mut().map(|kept| {
        let text = kept.as_mut().map(|kept| &mut kept.structures);
        text.map(std::mem::take).unwrap_or_default()
    });
    let texts: Vec<Box<str>> = texts.collect();
    let all = All::of(&texts, files, entries);
    let first = first_alike(&all);
    let joined = Joined { all, first };
    let kept = kept.par_iter_mut().enumerate();
    kept.for_each(|(function, kept)| {
        if let Some(kept) = kept {
            joined.rename(function, kept);
        }
    });
    joined.common()
}

impl<'a> All<'a> {
    /// Those in the texts that functions have, which start at `entries`.
    fn of(texts: &'a [Box<str>], files: &Files, entries: &'a [u64]) -> Self {
        let texts = texts.par_iter().zip(&files.of).enumerate();
        let own = texts.flat_map_iter(|(function, (text, file))| {
            each(text).map(move |(name, parts)| Own {
                function,
                file: *file,
                name,
                parts,
            })
        });
        let own: Vec<Own<'_>> = own.collect();
        let mut starts = vec![0; files.of.len() + 1];
        for own in &own {
            starts[own.function + 1] += 1;
        }
        for at in 1..starts.len() {
            starts[at] += starts[at - 1];
        }
        Self {
            own,
            starts,
            entries,
        }
    }

    /// The place of the structure with a name. None for what any other type is
    /// called.
    fn place_of(&self, name: &str) -> Option<usize> {
        let function = self.entries.binary_search(&start_in(name)?).ok()?;
        let mut own = self.starts[function]..self.starts[function + 1];
        own.find(|at| self.own[*at].name == name)
    }
}

impl Joined<'_> {
    /// What a type is called from here on.
    fn called<'n>(&'n self, name: &'n str) -> &'n str {
        let place = self.all.place_of(name);
        place.map_or(name, |at| self.all.own[self.first[at]].name)
    }

    /// Call structures by their new names in all that there is of a function,
    /// and leave it only those that are the first.
    fn rename(&self, function: usize, kept: &mut Kept) {
        let renamed = |text: &str| renamed(text, |name| self.called(name));
        let own = self.all.starts[function]..self.all.starts[function + 1];
        let own = own.filter(|at| self.first[*at] == *at);
        let own = own.map(|at| &self.all.own[at]);
        let own = own.map(|own| format!("struct {} {}\n\n", own.name, renamed(own.parts)));
        kept.structures = own.collect::<String>().into();
        let types = kept.mentions.types.iter();
        let types = types.map(|ty| [&**ty, self.called(ty)]);
        let names: Vec<&str> = types.filter(|[old, new]| old != new).flatten().collect();
        if names.is_empty() {
            return;
        }
        kept.names = Names(names.join(" ").into());
        kept.heading = renamed(&kept.heading).into();
        let types = kept.mentions.types.iter();
        let types: BTreeSet<&str> = types.map(|ty| self.called(ty)).collect();
        kept.mentions.types = types.into_iter().map(Box::from).collect();
    }

    /// The names of those that functions of several files have.
    fn common(&self) -> FxHashSet<Box<str>> {
        let own = &self.all.own;
        let pairs = self.first.par_iter().zip(own);
        let others = pairs.filter(|(first, one)| own[**first].file != one.file);
        let mut common: Vec<usize> = others.map(|(first, _)| *first).collect();
        common.par_sort_unstable();
        common.dedup();
        common.into_iter().map(|at| own[at].name.into()).collect()
    }
}

impl Names {
    /// A text of C in which structures are called so.
    pub fn put_into<'t>(&self, text: Cow<'t, str>) -> Cow<'t, str> {
        let mut names = self.0.split(' ');
        let pairs = std::iter::from_fn(|| Some((names.next()?, names.next()?)));
        let pairs: FxHashMap<&str, &str> = pairs.collect();
        if pairs.is_empty() {
            return text;
        }
        renamed(&text, |name| pairs.get(name).unwrap_or(&name)).into()
    }
}

/// For each structure the first one that has the same in it. Where that is the
/// address of another one, those have to be the same as well.
fn first_alike(all: &All<'_>) -> Vec<usize> {
    let each = all.own.par_iter().map(|own| {
        let mut others = Vec::new();
        let bare = renamed(own.parts, |name| {
            let other = all.place_of(name);
            others.extend(other);
            other.map_or(name, |_| "")
        });
        (bare, others)
    });
    let (bare, others): (Vec<_>, Vec<Vec<usize>>) = each.unzip();
    let mut first = firsts(&bare);
    // Nothing changes for one that leads to no other.
    let leading = (0..others.len()).filter(|at| !others[*at].is_empty());
    let leading: Vec<usize> = leading.collect();
    loop {
        let led = leading.par_iter().map(|at| {
            let others = others[*at].iter().map(|other| first[*other]);
            once(first[*at]).chain(others).collect()
        });
        let led: Vec<SmallVec<[usize; 4]>> = led.collect();
        let mut is_changed = false;
        for (at, next) in leading.iter().zip(firsts(&led)) {
            is_changed |= first[*at] != leading[next];
            first[*at] = leading[next];
        }
        if !is_changed {
            return first;
        }
    }
}

/// For each of these the first one that equals it.
fn firsts<T: Eq + Hash + Sync>(all: &[T]) -> Vec<usize> {
    let hashes = all.par_iter().map(|one| FxBuildHasher.hash_one(one));
    let hashes: Vec<u64> = hashes.collect();
    let first = hashes.par_iter().map(|_| AtomicUsize::new(0));
    let first: Vec<AtomicUsize> = first.collect();
    (0..PARTS).into_par_iter().for_each(|part| {
        let mut known = HashTable::new();
        let own = hashes.iter().enumerate();
        for (at, hash) in own.filter(|(_, hash)| **hash % PARTS == part) {
            let is_same = |other: &usize| all[*other] == all[at];
            let found = known.entry(*hash, is_same, |other| hashes[*other]);
            first[at].store(*found.or_insert(at).get(), Ordering::Relaxed);
        }
    });
    first.into_iter().map(AtomicUsize::into_inner).collect()
}

/// The structures in a text, each as its name and what is after that.
fn each(structures: &str) -> impl Iterator<Item = (&str, &str)> {
    let all = structures.split_terminator("\n\n");
    all.filter_map(|one| one.strip_prefix("struct ")?.split_once(' '))
}

/// The definitions of some of the structures that functions have.
fn defined<'a>(
    kept: impl Iterator<Item = &'a Kept>,
    is_wanted: impl Fn(&str) -> bool,
) -> Vec<(&'a Kept, String)> {
    let all = kept.flat_map(|kept| each(&kept.structures).map(move |each| (kept, each)));
    let all = all.filter(|(_, (name, _))| is_wanted(name));
    all.map(|(kept, (name, parts))| (kept, format!("struct {name} {parts}")))
        .collect()
}

/// A text of C with other names for its structures.
// ponytail: this does not ask whether the name is in a string of the program.
// No program but one with its own C in it would have that.
fn renamed<'a>(text: &'a str, mut call: impl FnMut(&'a str) -> &'a str) -> String {
    let mut parts = text.split("struct ");
    let mut out = parts.next().unwrap_or_default().to_owned();
    for part in parts {
        let name = words(part).next().unwrap_or_default();
        out.push_str("struct ");
        out.push_str(call(name));
        out.push_str(&part[name.len()..]);
    }
    out
}

/// Where the function starts that a structure is called after. None for what any
/// other type is called.
fn start_in(name: &str) -> Option<u64> {
    let start = name.strip_prefix("s_")?.split('_').next()?;
    u64::from_str_radix(start, 16).ok()
}

/// The file that has a structure. None for what any other type is called.
fn home(name: &str, files: &Files, ground: &Ground<'_>) -> Option<usize> {
    let function = ground.functions.index_of(start_in(name)?)?;
    Some(files.of[function] as usize)
}

impl Writer<'_> {
    /// The header with the structures that several files have. Empty where there
    /// are none.
    pub fn common(&self) -> String {
        let common = &self.plan.structures.common;
        if common.is_empty() {
            return String::new();
        }
        let kept = self.kept.par_iter().flatten();
        let all = kept.flat_map_iter(|kept| defined(once(kept), |name| common.contains(name)));
        let all: Vec<_> = all.collect();
        let mut headers = Headers::default();
        let named = all.iter();
        named.for_each(|(kept, text)| headers.add_named(text, kept));
        let mut out = START.to_owned();
        put_block(&mut out, headers.lines());
        out.push_str(HEADING);
        put_structures(&mut out, all);
        out
    }

    /// The structures that only one file has: those that other files use, or
    /// the rest. Each is with the function that has it.
    pub(super) fn structures(&self, file: usize, are_shared: bool) -> Vec<(&Kept, String)> {
        let Shared { common, others } = &self.plan.structures;
        let shared = others.get(&file);
        let functions = self.plan.functions.of(file).iter();
        let kept = functions.filter_map(|number| self.kept(*number));
        defined(kept, |name| {
            let is_shared = shared.is_some_and(|shared| shared.contains(name));
            is_shared == are_shared && !common.contains(name)
        })
    }

    /// Say which structures the headings of these functions name that their
    /// header does not have.
    pub(super) fn named<'a>(
        &'a self,
        file: usize,
        functions: impl Iterator<Item = &'a u32>,
    ) -> BTreeSet<String> {
        let shared = self.plan.structures.others.get(&file);
        let kept = functions.filter_map(|number| self.kept(*number));
        let names = kept.flat_map(|kept| {
            let words: BTreeSet<&str> = words(&kept.heading).collect();
            let types = kept.mentions.types.iter();
            types.filter(move |ty| words.contains(&***ty))
        });
        let names = names.filter(|name| self.home(name).is_some());
        let names = names.filter(|name| shared.is_none_or(|shared| !shared.contains(*name)));
        names.map(|name| format!("struct {name};")).collect()
    }

    /// The header that has a structure. None for any other type.
    pub(super) fn home(&self, name: &str) -> Option<usize> {
        if self.plan.structures.common.contains(name) {
            return Some(self.plan.headers.len() - 1);
        }
        home(name, &self.plan.files, self.data.ground())
    }
}

#[cfg(test)]
mod tests {
    use super::super::Text;
    use super::super::mentions::Mentions;
    use super::*;

    /// Functions that are of these files.
    fn files(of: &[u32]) -> Files {
        Files {
            of: of.to_vec(),
            names: Vec::new(),
        }
    }

    #[test]
    fn a_name_that_another_starts_with_is_not_changed_in_that() {
        let names = Names("s_1_1 s_0_2".into());
        let text = "int f(struct s_1_1 *a, struct s_1_10 *b)\n{\n    struct s_1_1 c;\n}\n";
        let wanted = "int f(struct s_0_2 *a, struct s_1_10 *b)\n{\n    struct s_0_2 c;\n}\n";
        assert_eq!(names.put_into(text.into()), wanted);
    }

    fn list(name: &str, next: &str) -> String {
        format!("struct {name} {{\n    struct {next} *field_0;\n    uint32_t field_8;\n}};\n\n")
    }

    fn pair(name: &str) -> String {
        format!("struct {name} {{\n    uint64_t field_0;\n    uint32_t field_8;\n}};\n\n")
    }

    #[test]
    fn structures_are_the_same_only_where_those_they_lead_to_are() {
        let texts = [
            list("s_1_1", "s_1_1"),
            list("s_2_1", "s_2_1"),
            list("s_3_1", "s_3_2") + &pair("s_3_2"),
            pair("s_4_1"),
            pair("s_5_1"),
        ];
        let texts = texts.map(Box::from);
        let all = All::of(&texts, &files(&[0; 5]), &[1, 2, 3, 4, 5]);
        assert_eq!(first_alike(&all), [0, 0, 2, 3, 3, 3]);
    }

    #[test]
    fn structures_differ_where_those_they_lead_to_lead_elsewhere() {
        let other = pair("s_2_3").replace("uint64_t", "double");
        let texts = [
            list("s_1_1", "s_1_2") + &list("s_1_2", "s_1_3") + &pair("s_1_3"),
            list("s_2_1", "s_2_2") + &list("s_2_2", "s_2_3") + &other,
        ];
        let texts = texts.map(Box::from);
        let all = All::of(&texts, &files(&[0; 2]), &[1, 2]);
        assert_eq!(first_alike(&all), [0, 1, 2, 3, 4, 5]);
    }

    /// What there is of a function that takes the address of this structure.
    fn taking(name: &str) -> Kept {
        let heading = format!("void f(struct {name} *a)");
        Kept {
            structures: format!("struct {name} {{\n    int b;\n}};\n\n").into(),
            text: Text::Plain(format!("{heading}\n{{\n    a->b = 1;\n}}\n").into()),
            heading: heading.into(),
            names: Names::default(),
            mentions: Mentions {
                types: [name.into()].into(),
                ..Mentions::default()
            },
        }
    }

    #[test]
    fn a_function_has_the_structure_of_the_first_wherever_it_names_it() {
        let mut kept = ["s_1_1", "s_2_1"].map(|name| Some(taking(name)));
        // Two files have it.
        assert!(join(&mut kept, &files(&[0, 1]), &[1, 2]).contains("s_1_1"));
        let [Some(first), Some(second)] = kept else {
            panic!("nothing is left out");
        };
        assert_eq!(second.heading, first.heading);
        assert_eq!(second.text(), first.text());
        assert_eq!(second.mentions.types, first.mentions.types);
        // Only the first defines it.
        assert!(second.structures.is_empty() && !first.structures.is_empty());
        let mut kept = ["s_1_1", "s_2_1"].map(|name| Some(taking(name)));
        assert!(join(&mut kept, &files(&[0, 0]), &[1, 2]).is_empty());
    }

    #[test]
    fn a_structure_leads_to_the_first_that_is_like_the_one_it_led_to() {
        let own = [pair("s_1_1"), list("s_2_1", "s_2_2") + &pair("s_2_2")];
        let mut kept = own.map(|own| {
            Some(Kept {
                structures: own.into(),
                ..taking("s_2_1")
            })
        });
        join(&mut kept, &files(&[0, 0]), &[1, 2]);
        let second = kept[1].as_ref().expect("nothing is left out");
        assert_eq!(*second.structures, list("s_2_1", "s_1_1"));
    }
}
