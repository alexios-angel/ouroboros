//! Paths that are safe to write to on every system.
//!
//! The names in a program can be anything, and whoever made it may want to do
//! harm with them.

use std::collections::hash_map::Entry;

use rustc_hash::FxHashMap;

use crate::source_name::{is_of_other_language, is_source};

/// A path below the folder that all files are put into, made from a name.
///
/// No part of it is hidden, looks like an option, or is a name that Windows has
/// for a device. No folder ends like a source file or a header, so no file has
/// its name.
/// What is written into the files is C, and one of another language says so.
pub(crate) fn clean(name: &str) -> String {
    let mut folders: Vec<String> = Vec::new();
    // What stands before a colon is a disk.
    let path = name.rsplit(':').next().unwrap_or_default();
    let mut parts = path.split(['/', '\\']);
    let file = parts.next_back().unwrap_or_default();
    for part in parts {
        match part {
            "" | "." => {}
            ".." => drop(folders.pop()),
            _ => folders.push(folder(part)),
        }
    }
    folders.push(safe(file));
    let mut path = folders.join("/");
    let ending = path.rsplit('.').next();
    if ending.is_some_and(is_of_other_language) {
        path.push_str(".c");
    }
    path
}

fn folder(part: &str) -> String {
    let mut folder = safe(part.trim_end_matches('.'));
    let ending = folder.rsplit_once('.').map(|(_, ending)| ending);
    let ending = ending.unwrap_or_default().to_ascii_lowercase();
    if ending == "h" || is_source(&ending) {
        folder.push('_');
    }
    folder
}

fn safe(part: &str) -> String {
    let part = part.trim_start_matches(['.', '-', '~', '@']);
    let stem = part.split('.').next().unwrap_or_default();
    if stem.is_empty() || is_device(stem) {
        format!("_{part}")
    } else {
        part.to_owned()
    }
}

/// Whether Windows takes a file of that name for a device, whatever its ending.
fn is_device(stem: &str) -> bool {
    let stem = stem.to_ascii_lowercase();
    match stem.as_bytes() {
        [b'c', b'o', b'm', number] | [b'l', b'p', b't', number] => number.is_ascii_digit(),
        _ => ["con", "prn", "aux", "nul"].contains(&&stem[..]),
    }
}

/// The paths that have a file.
#[derive(Default)]
pub(crate) struct Paths {
    /// Each in small letters, as some systems do not tell them from large ones,
    /// and the number that the next file of that name gets.
    taken: FxHashMap<String, u32>,
}

impl Paths {
    /// Give a file this path, or one with a number where another file has it.
    pub fn take(&mut self, path: &str) -> String {
        let (stem, ending) = path.rsplit_once('.').unwrap_or((path, ""));
        let wanted = path.to_ascii_lowercase();
        let mut free = path.to_owned();
        let mut number = self.taken.get(&wanted).copied().unwrap_or(1);
        loop {
            if number > 1 {
                free = format!("{stem}_{number}.{ending}");
            }
            number += 1;
            if let Entry::Vacant(place) = self.taken.entry(free.to_ascii_lowercase()) {
                place.insert(2);
                self.taken.insert(wanted, number);
                return free;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::Chance;

    #[test]
    fn a_path_stays_in_its_folder() {
        let cases = [
            ("../../base/x.cc", "base/x.cc"),
            ("/etc/./a//x.c", "etc/a/x.c"),
            ("a/../../../b/x.c", "b/x.c"),
            ("C:\\src\\..\\Main.cpp", "Main.cpp"),
            ("C:x.c", "x.c"),
            ("a:/b:/../x.c", "x.c"),
        ];
        assert_eq!(cases.map(|(name, _)| clean(name)), cases.map(|c| c.1));
    }

    #[test]
    fn a_file_of_another_language_ends_as_c_does() {
        let endings = ["rs", "go", "swift", "zig", "f90", "F", "pas"];
        for ending in endings {
            let name = format!("core/str.{ending}");
            assert_eq!(clean(&name), format!("{name}.c"));
        }
        for ending in ["c", "C", "cc", "cpp", "cxx", "c++", "m", "mm"] {
            let name = format!("core/str.{ending}");
            assert_eq!(clean(&name), name);
        }
    }

    #[test]
    fn no_part_of_a_path_means_something_else() {
        let cases = [
            ("~/.git/-x.c", "_/git/x.c"),
            ("@a/.../...x.c", "a/_/x.c"),
            ("aux/COM1.tar/nul.c", "_aux/_COM1.tar/_nul.c"),
            ("com/com10/lpt9.c", "com/com10/_lpt9.c"),
            ("lpt/lptx/comb.c", "lpt/lptx/comb.c"),
            ("x.c/y.CC./z.c", "x.c_/y.CC_/z.c"),
            ("ouro.h/x.H/h/z.c", "ouro.h_/x.H_/h/z.c"),
            ("c++/v1.2/x.c", "c++/v1.2/x.c"),
        ];
        assert_eq!(cases.map(|(name, _)| clean(name)), cases.map(|c| c.1));
    }

    /// Whether a part of a path is only a name to every system.
    fn is_safe(part: &str) -> bool {
        let is_plain = |sign: char| sign.is_ascii_alphanumeric() || sign == '_' || sign == '+';
        let stem = part.split('.').next().unwrap();
        let has_other = part.contains(['\\', ':']) || part.ends_with('.');
        part.starts_with(is_plain) && !has_other && !is_device(stem)
    }

    #[test]
    fn any_name_becomes_a_safe_path() {
        let mut chance = Chance(3);
        let signs = b"//\\...:-~@+_auxCcoN1h";
        for _ in 0..50_000 {
            let sign = |_| char::from(signs[chance.below(signs.len() as u32) as usize]);
            let name: String = (0..20).map(sign).chain("n.c".chars()).collect();
            let path = clean(&name);
            assert!(path.split('/').all(is_safe), "{name} {path}");
            assert!(path.ends_with("n.c"), "{name} {path}");
            let small = path.to_ascii_lowercase();
            assert!(
                !small.contains(".c/") && !small.contains(".h/"),
                "{name} {path}"
            );
        }
    }

    #[test]
    fn each_file_has_a_path_of_its_own() {
        let mut paths = Paths::default();
        let cases = [
            ("a/x.c", "a/x.c"),
            ("a/X_3.c", "a/X_3.c"),
            ("A/X.c", "A/X_2.c"),
            ("a/x.c", "a/x_4.c"),
            ("a/x_2.c", "a/x_2_2.c"),
            ("b/x.c", "b/x.c"),
        ];
        assert_eq!(cases.map(|(path, _)| paths.take(path)), cases.map(|c| c.1));
        // Nor does it take long where all files say the same name.
        let last = (0..50_000).map(|_| paths.take("y.c")).last();
        assert_eq!(last.unwrap(), "y_50000.c");
    }
}
