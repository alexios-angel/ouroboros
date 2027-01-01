//! Where the structures of a program are defined.
//!
//! Each is called after a function that has it, and stands in the file of that
//! one: in the header where another file uses it, and else before the
//! functions.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use ouro_files::Files;
use rayon::prelude::*;

use super::needs::words;
use super::source::Writer;
use super::{Kept, packed};
use crate::ground::Ground;

/// The structures that other files use than the one that has them, by that.
pub(crate) type Shared = BTreeMap<usize, BTreeSet<Box<str>>>;

/// What structures are called instead.
type Names = HashMap<Box<str>, Box<str>>;

/// Leave each file one structure of all that have the same in them: that of the
/// first function.
pub(crate) fn share(kept: &mut [Option<Kept>], files: &Files) {
    let all = kept.iter().zip(&files.of).flat_map(|(kept, file)| {
        let own = kept.iter().flat_map(|kept| each(&kept.structures));
        own.map(move |(name, parts)| (name, (*file, parts)))
    });
    let mut first = HashMap::new();
    let mut names = Names::new();
    for (name, what) in all {
        let known = *first.entry(what).or_insert(name);
        if known != name {
            names.insert(name.into(), known.into());
        }
    }
    let kept = kept.par_iter_mut().flatten();
    kept.for_each(|kept| rename(kept, &names));
}

/// The structures in a text, each as its name and what is after that.
fn each(structures: &str) -> impl Iterator<Item = (&str, &str)> {
    let all = structures.split_terminator("\n\n");
    all.filter_map(|one| one.strip_prefix("struct ")?.split_once(' '))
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
    kept.structures = own.collect::<String>().into();
    kept.heading = renamed(&kept.heading, names).into();
    kept.packed = packed(&renamed(&kept.text(), names));
}

/// A text of C with other names for its structures.
// ponytail: this does not ask whether the name is in a string of the program.
// No program but one with its own C in it would have that.
fn renamed(text: &str, names: &Names) -> String {
    let mut parts = text.split("struct ");
    let mut out = parts.next().unwrap_or_default().to_owned();
    for part in parts {
        let name = words(part).next().unwrap_or_default();
        out.push_str("struct ");
        out.push_str(names.get(name).map_or(name, |name| name));
        out.push_str(&part[name.len()..]);
    }
    out
}

/// Find the structures that other files use than the one that has them.
pub(crate) fn shared(kept: &[Option<Kept>], files: &Files, ground: &Ground<'_>) -> Shared {
    let each = kept.par_iter().zip(&files.of);
    let each = each.flat_map_iter(|(kept, user)| {
        let names = kept.iter().flat_map(|kept| &kept.mentions.types);
        let homes = names.filter_map(|name| Some((home(name, files, ground)?, name.clone())));
        homes.filter(|(home, _)| *home != *user as usize)
    });
    let each: Vec<_> = each.collect();
    let mut shared = Shared::new();
    for (home, name) in each {
        shared.entry(home).or_default().insert(name);
    }
    shared
}

/// The file that has a structure. None for what any other type is called.
fn home(name: &str, files: &Files, ground: &Ground<'_>) -> Option<usize> {
    let start = name.strip_prefix("s_")?.split('_').next()?;
    let start = u64::from_str_radix(start, 16).ok()?;
    let function = ground.functions.index_of(start)?;
    Some(files.of[function] as usize)
}

impl Writer<'_> {
    /// The structures that a file has: those that other files use, or the
    /// rest.
    pub(super) fn structures(&self, file: usize, are_shared: bool) -> Vec<String> {
        let shared = self.plan.structures.get(&file);
        let functions = self.plan.functions.of(file).iter();
        let kept = functions.filter_map(|number| self.kept(*number));
        let all = kept.flat_map(|kept| each(&kept.structures));
        let all = all
            .filter(|(name, _)| shared.is_some_and(|shared| shared.contains(*name)) == are_shared);
        all.map(|(name, parts)| format!("struct {name} {parts}"))
            .collect()
    }

    /// Say which structures the headings of these functions name that their
    /// header does not have.
    pub(super) fn named<'a>(
        &'a self,
        file: usize,
        functions: impl Iterator<Item = &'a u32>,
    ) -> BTreeSet<String> {
        let shared = self.plan.structures.get(&file);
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

    /// The file that has a structure. None for any other type.
    pub(super) fn home(&self, name: &str) -> Option<usize> {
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
        assert_eq!(renamed(text, &names), wanted);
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
        let (of, names) = (vec![0, 0], vec!["a.c".to_owned()]);
        share(&mut kept, &Files { of, names });
        let [Some(first), Some(second)] = kept else {
            panic!("nothing is left out");
        };
        assert_eq!(second.heading, first.heading);
        assert_eq!(second.text(), first.text());
        assert_eq!(second.mentions.types, first.mentions.types);
        // Only the first defines it.
        assert!(second.structures.is_empty() && !first.structures.is_empty());
    }
}
