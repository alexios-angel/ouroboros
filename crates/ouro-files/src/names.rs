//! What each source file is called.

use std::cmp::Reverse;

use ouro_program::Program;

use crate::evidence::Evidence;
use crate::origins::Known;
use crate::paths::{Paths, clean};
use crate::said::Said;
use crate::source_name::{is_source, name_in_symbol};

/// How many functions of a file say its name, and that name.
type Called<'a> = Option<(usize, &'a str)>;

/// The number of the file that each place is in.
pub(crate) fn numbers(begins: &[bool]) -> Vec<u32> {
    let numbers = begins.iter().scan(0, |files, begins| {
        *files += u32::from(*begins);
        Some(*files - 1)
    });
    numbers.collect()
}

/// A path for each file of a program.
pub(crate) fn all(program: &Program<'_>, evidence: &Evidence<'_>, numbers: &[u32]) -> Vec<String> {
    let called = called(&evidence.said, numbers);
    let told = told(&evidence.known, program.source_files(), numbers);
    paths(&called, &told, ending(program))
}

/// The name that most functions of each file say.
fn called<'a>(said: &[Said<'a>], numbers: &[u32]) -> Vec<Called<'a>> {
    let files = numbers.last().map_or(0, |last| *last as usize + 1);
    let mut called = vec![None; files];
    let names = said.iter();
    let names = names.map(|(place, name)| (numbers[*place as usize], *name));
    let mut names: Vec<(u32, &str)> = names.collect();
    names.sort_unstable();
    for same in names.chunk_by(|one, other| one == other) {
        let (file, name) = same[0];
        let called = &mut called[file as usize];
        *called = (*called).max(Some((same.len(), name)));
    }
    called
}

/// The name that the symbols give each file, without its folder and perhaps
/// without its ending.
fn told<'a>(known: &[Known], names: &[&'a str], numbers: &[u32]) -> Vec<Option<&'a str>> {
    let files = numbers.last().map_or(0, |last| *last as usize + 1);
    let mut told = vec![None; files];
    for (place, name) in known {
        told[numbers[*place as usize] as usize] = name_in_symbol(names[*name as usize]);
    }
    told
}

/// Join files that say the same name, and those without one between them, unless
/// a file surely begins there.
pub(crate) fn join_same(said: &[Said<'_>], sure: &[bool], begins: &mut [bool]) {
    let numbers = numbers(begins);
    let called = called(said, &numbers);
    let mut before = None;
    for place in 0..begins.len() {
        if sure[place] {
            before = None;
        }
        let Some((_, name)) = called[numbers[place] as usize].filter(|_| begins[place]) else {
            continue;
        };
        if let Some((_, first)) = before.filter(|(before, _)| *before == name) {
            begins[first + 1..=place].fill(false);
        }
        before = Some((name, place));
    }
}

/// A path for each file, by what its functions say and by what the symbols do.
/// One without a name gets its number, and has the ending of the named file
/// before it, or of the next one, or this.
fn paths(called: &[Called<'_>], told: &[Option<&str>], ending: &str) -> Vec<String> {
    let mut taken = Paths::default();
    let called = agreed(called, told);
    let mut paths = named(&called, &mut taken);
    let named: Vec<usize> = (0..paths.len())
        .filter(|file| called[*file].is_some())
        .collect();
    for gap in 0..=named.len() {
        let before = gap.checked_sub(1).map(|gap| named[gap]);
        let after = named.get(gap).copied();
        let path = |file: Option<usize>| file.map_or("", |file| &paths[file][..]);
        let folder = common_folder(path(before), path(after)).to_owned();
        let near = path(before.or(after)).rsplit_once('.');
        let ending = near.map_or(ending, |(_, ending)| ending).to_owned();
        for file in before.map_or(0, |file| file + 1)..after.unwrap_or(paths.len()) {
            paths[file] = taken.take(&(folder.clone() + &silent(told[file], file, &ending)));
        }
    }
    paths
}

/// What a file is called whose functions do not say its name, where its
/// neighbours have this ending.
fn silent(told: Option<&str>, file: usize, ending: &str) -> String {
    let name = told.map_or_else(|| format!("file_{file:05}"), clean);
    let own = name.rsplit_once('.').map(|(_, own)| own);
    if own.is_some_and(is_source) {
        name
    } else {
        format!("{name}.{ending}")
    }
}

/// A path for the header of each file.
pub(crate) fn headers(names: &[String], taken: &[&str]) -> Vec<String> {
    let mut paths = Paths::default();
    let sources = names.iter().map(String::as_str);
    for path in sources.chain(taken.iter().copied()) {
        paths.take(path);
    }
    let stems = names.iter();
    let stems = stems.map(|name| name.rsplit_once('.').map_or(&name[..], |(stem, _)| stem));
    stems.map(|stem| paths.take(&format!("{stem}.h"))).collect()
}

/// What the functions of each file say, unless the symbols say that it is the
/// name of another one, as that of a file which this one includes.
fn agreed<'a>(called: &[Called<'a>], told: &[Option<&str>]) -> Vec<Called<'a>> {
    let is_of = |path: &str, told: &str| {
        let last = path.rsplit(['/', '\\']).next().unwrap_or_default();
        last == told || last.rsplit_once('.').is_some_and(|(stem, _)| stem == told)
    };
    let files = called.iter().zip(told);
    let agreed = files
        .map(|(called, told)| called.filter(|(_, name)| told.is_none_or(|told| is_of(name, told))));
    agreed.collect()
}

/// The paths of the files that have a name. Where several say the same one, it
/// is most likely that of the file that says it most often.
fn named(called: &[Called<'_>], taken: &mut Paths) -> Vec<String> {
    let mut paths = vec![String::new(); called.len()];
    let mut files: Vec<usize> = (0..called.len()).collect();
    files.sort_by_key(|file| Reverse(called[*file]));
    for file in files {
        if let Some((_, name)) = called[file] {
            paths[file] = taken.take(&clean(name));
        }
    }
    paths
}

/// The folder of two paths, as deep as they agree: a linker takes the files of
/// one folder one after the other.
fn common_folder<'a>(one: &'a str, other: &str) -> &'a str {
    let same = one.bytes().zip(other.bytes()).take_while(|(a, b)| a == b);
    let same = same.count();
    one[..same].rfind('/').map_or("", |end| &one[..=end])
}

/// How the source files of a program end that says no name of one: does it have
/// names as C++ makes them?
fn ending(program: &Program<'_>) -> &'static str {
    let imports = program.imports().iter().map(|import| &import.name[..]);
    let starts = program.functions().iter();
    let mut names = imports.chain(starts.filter_map(|start| program.name_at(start.address)));
    let is_cpp = |name: &str| ["_Z", "__Z", "?"].iter().any(|sign| name.starts_with(sign));
    if names.any(is_cpp) { "cc" } else { "c" }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::CORPUS;

    #[test]
    fn a_file_is_called_what_most_of_its_functions_say() {
        let said = [(0, "b.c"), (1, "a.c"), (2, "b.c"), (2, "c.c"), (5, "a.c")];
        let wanted = [Some((2, "b.c")), None, Some((1, "a.c"))];
        assert_eq!(called(&said, &[0, 0, 0, 1, 1, 2, 2]), wanted);
        assert_eq!(called(&[], &[]), []);
    }

    #[test]
    fn files_of_the_same_name_are_joined() {
        // One without a name is between the first two, and one behind them.
        let said = [(1, "a.c"), (4, "a.c"), (7, "b.c"), (8, "a.c"), (9, "a.c")];
        let begins = |ends: &[usize]| (0..11).map(|place| ends.contains(&place)).collect();
        let mut joined: Vec<bool> = begins(&[0, 2, 3, 5, 7, 8, 9, 10]);
        join_same(&said, &begins(&[9]), &mut joined);
        assert_eq!(joined, begins(&[0, 5, 7, 8, 9, 10]));
        let mut kept: Vec<bool> = begins(&[0, 2, 3]);
        join_same(&said[..2], &begins(&[2]), &mut kept);
        assert_eq!(kept, begins(&[0, 2, 3]));
    }

    #[test]
    fn files_have_paths_of_their_own() {
        let called = [
            None,
            Some((1, "../../net/a/x.cc")),
            None,
            Some((3, "/net/a/X.cc")),
            Some((2, "net/b/y.cpp")),
            None,
            Some((1, "net/b/file_00005.cpp")),
            None,
            Some((1, "core/str.rs")),
            None,
        ];
        let wanted = [
            "file_00000.cc",
            "net/a/x_2.cc",
            "net/a/file_00002.cc",
            "net/a/X.cc",
            "net/b/y.cpp",
            "net/b/file_00005_2.cpp",
            "net/b/file_00005.cpp",
            "file_00007.cpp",
            "core/str.rs.c",
            "file_00009.c",
        ];
        assert_eq!(paths(&called, &[None; 10], "c"), wanted);
        assert_eq!(paths(&[None], &[None], "c"), ["file_00000.c"]);
        assert_eq!(paths(&[], &[], "c"), [""; 0]);
    }

    #[test]
    fn a_file_is_called_as_its_symbols_do() {
        let known = [(0, 2), (1, 2), (3, 0)];
        let names = ["b.c", "", "a.o"];
        let wanted = [Some("a"), None, Some("b.c")];
        assert_eq!(told(&known, &names, &[0, 0, 1, 2]), wanted);
        assert_eq!(told(&[], &names, &[]), []);
    }

    #[test]
    fn what_functions_say_is_the_folder_of_a_name() {
        let called = [
            Some((3, "net/a/x.cc")),
            Some((2, "net/a/part.cc")),
            Some((1, "net/b/z.cc")),
            None,
            None,
        ];
        let told = [
            Some("x.cc"),
            Some("y.c"),
            Some("z"),
            Some("../w.x"),
            Some("v.rs"),
        ];
        let wanted = ["net/a/x.cc", "net/y.c", "net/b/z.cc", "w.x.cc", "v.rs.c"];
        assert_eq!(paths(&called, &told, "c"), wanted);
    }

    #[test]
    fn each_file_has_a_header_beside_it() {
        let names = ["net/a.cc", "net/A.c", "b.h", "ouro.c", "std/c.rs.c"];
        let wanted = ["net/a.h", "net/A_2.h", "b_2.h", "ouro_2.h", "std/c.rs.h"];
        assert_eq!(headers(&names.map(str::to_owned), &["ouro.h"]), wanted);
    }

    #[test]
    fn neighbours_agree_on_a_part_of_their_folders() {
        assert_eq!(common_folder("net/ab/x.c", "net/ac/x.c"), "net/");
        assert_eq!(common_folder("net/x.c", "net/xy/z.c"), "net/");
        assert_eq!(common_folder("a.c", "a.cc"), "");
    }

    #[test]
    fn a_program_of_cpp_has_other_endings() {
        let programs = ["elf-x86_64/basic.O2", "lang-elf-x86_64/shapes.cpp.O1"];
        let endings = programs.map(|program| {
            let bytes = std::fs::read(format!("{CORPUS}/{program}")).unwrap();
            ending(&Program::read(&bytes).unwrap())
        });
        assert_eq!(endings, ["c", "cc"]);
    }
}
