//! Where the structures of a program are defined.
//!
//! All that have the same in them are one, called after the first function that
//! has it. Where functions of several files have it, it stands in a header of
//! its own, `structures.h`. Any other stands in the file of its function: in the
//! header where another file uses it, and else before the functions.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::hash::Hash;

use ouro_files::Files;
use rayon::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};

use super::needs::{Headers, words};
use super::source::{START, Writer, put_block, put_structures};
use super::{Kept, packed};
use crate::ground::Ground;

/// The header with the structures that several files have.
pub(crate) const COMMON: &str = "structures.h";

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

/// What structures are called instead.
type Names = HashMap<Box<str>, Box<str>>;

/// A structure that a function has.
struct Own<'a> {
    /// The file of the function.
    file: u32,
    name: &'a str,
    /// What is after the name.
    parts: &'a str,
}

/// Leave one structure of all that have the same in them: that of the first
/// function. Gives those that have to stand in a header.
pub(crate) fn share(kept: &mut [Option<Kept>], files: &Files, ground: &Ground<'_>) -> Shared {
    let common = join(kept, files);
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
fn join(kept: &mut [Option<Kept>], files: &Files) -> FxHashSet<Box<str>> {
    let all = kept.iter().zip(&files.of).flat_map(|(kept, file)| {
        let own = kept.iter().flat_map(|kept| each(&kept.structures));
        own.map(|(name, parts)| Own {
            file: *file,
            name,
            parts,
        })
    });
    let all: Vec<_> = all.collect();
    let first = first_alike(&all).into_iter().map(|first| &all[first]);
    let pairs = all.iter().zip(first);
    let pairs = pairs.filter(|(own, first)| own.name != first.name);
    let common = pairs.clone().filter(|(own, first)| own.file != first.file);
    let common = common.map(|(_, first)| first.name.into()).collect();
    let names = pairs.map(|(own, first)| (own.name.into(), first.name.into()));
    let names: Names = names.collect();
    let kept = kept.par_iter_mut().flatten();
    kept.for_each(|kept| rename(kept, &names));
    common
}

/// For each structure the first one that has the same in it. Where that is the
/// address of another one, those have to be the same as well.
fn first_alike(all: &[Own<'_>]) -> Vec<usize> {
    let numbers = all.iter().enumerate().map(|(at, own)| (own.name, at));
    let numbers: FxHashMap<&str, usize> = numbers.collect();
    let each = all.par_iter().map(|own| {
        let mut others = Vec::new();
        let bare = renamed(own.parts, |name| {
            let other = numbers.get(name);
            others.extend(other);
            other.map_or(name, |_| "")
        });
        (bare, others)
    });
    let (bare, others): (Vec<_>, Vec<Vec<usize>>) = each.unzip();
    let mut first = firsts(bare.iter());
    loop {
        let led = others.iter().map(|others| {
            let others = others.iter().map(|other| first[*other]);
            others.collect::<Vec<_>>()
        });
        let next = firsts(first.iter().zip(led));
        if next == first {
            return first;
        }
        first = next;
    }
}

/// For each of these the first one that equals it.
fn firsts<T: Eq + Hash>(all: impl IntoIterator<Item = T>) -> Vec<usize> {
    let mut known = FxHashMap::default();
    let all = all.into_iter().enumerate();
    all.map(|(at, one)| *known.entry(one).or_insert(at))
        .collect()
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

/// Call structures by other names in all that there is of a function.
fn rename(kept: &mut Kept, names: &Names) {
    let types = &kept.mentions.types;
    if !types.iter().any(|ty| names.contains_key(ty)) {
        return;
    }
    let types = types.iter().map(|ty| names.get(ty).unwrap_or(ty).clone());
    let types: BTreeSet<Box<str>> = types.collect();
    kept.mentions.types = types.into_iter().collect();
    let own = each(&kept.structures).filter(|(name, _)| !names.contains_key(*name));
    let own = own.map(|(name, parts)| format!("struct {name} {parts}\n\n"));
    let renamed = |text: &str| renamed(text, |name| called(name, names));
    kept.structures = renamed(&own.collect::<String>()).into();
    kept.heading = renamed(&kept.heading).into();
    kept.packed = packed(&renamed(&kept.text()));
}

/// What a structure is called in the end.
fn called<'a>(name: &'a str, names: &'a Names) -> &'a str {
    names.get(name).map_or(name, |name| name)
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

/// The file that has a structure. None for what any other type is called.
fn home(name: &str, files: &Files, ground: &Ground<'_>) -> Option<usize> {
    let start = name.strip_prefix("s_")?.split('_').next()?;
    let start = u64::from_str_radix(start, 16).ok()?;
    let function = ground.functions.index_of(start)?;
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
        let all = defined(self.kept.iter().flatten(), |name| common.contains(name));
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
    use super::super::mentions::Mentions;
    use super::*;

    #[test]
    fn a_name_that_another_starts_with_is_not_changed_in_that() {
        let names = Names::from([("s_1_1".into(), "s_0_2".into())]);
        let text = "int f(struct s_1_1 *a, struct s_1_10 *b)\n{\n    struct s_1_1 c;\n}\n";
        let wanted = "int f(struct s_0_2 *a, struct s_1_10 *b)\n{\n    struct s_0_2 c;\n}\n";
        assert_eq!(renamed(text, |name| called(name, &names)), wanted);
    }

    #[test]
    fn structures_are_the_same_only_where_those_they_lead_to_are() {
        let list = |name| format!("{{\n    struct {name} *field_0;\n    uint32_t field_8;\n}};");
        let pair = "{\n    uint64_t field_0;\n    uint32_t field_8;\n};";
        let [first, second, other] = ["s_1_1", "s_2_1", "s_3_2"].map(list);
        let all = [
            (0, "s_1_1", &first[..]),
            (0, "s_2_1", &second),
            (0, "s_3_1", &other),
            (0, "s_3_2", pair),
            (0, "s_4_1", pair),
            (1, "s_5_1", pair),
        ];
        let all = all.map(|(file, name, parts)| Own { file, name, parts });
        assert_eq!(first_alike(&all), [0, 0, 2, 3, 3, 3]);
    }

    /// What there is of a function that takes the address of this structure.
    fn taking(name: &str) -> Kept {
        let heading = format!("void f(struct {name} *a)");
        Kept {
            structures: format!("struct {name} {{\n    int b;\n}};\n\n").into(),
            packed: packed(&format!("{heading}\n{{\n    a->b = 1;\n}}\n")),
            heading: heading.into(),
            mentions: Mentions {
                types: [name.into()].into(),
                ..Mentions::default()
            },
        }
    }

    #[test]
    fn a_function_has_the_structure_of_the_first_wherever_it_names_it() {
        let mut kept = ["s_1_1", "s_2_1"].map(|name| Some(taking(name)));
        let files = |of: [u32; 2]| Files {
            of: of.to_vec(),
            names: Vec::new(),
        };
        // Two files have it.
        assert!(join(&mut kept, &files([0, 1])).contains("s_1_1"));
        let [Some(first), Some(second)] = kept else {
            panic!("nothing is left out");
        };
        assert_eq!(second.heading, first.heading);
        assert_eq!(second.text(), first.text());
        assert_eq!(second.mentions.types, first.mentions.types);
        // Only the first defines it.
        assert!(second.structures.is_empty() && !first.structures.is_empty());
        let mut kept = ["s_1_1", "s_2_1"].map(|name| Some(taking(name)));
        assert!(join(&mut kept, &files([0, 0])).is_empty());
    }
}
