//! What the C calls the functions and the data of a program.
//!
//! The names in a program are for its linker. Two files can have a function of
//! the same name, C++ has names with any sign in them, and who wants to do harm
//! may call a function `int`. In the C each name means one thing.

use std::borrow::Cow;
use std::sync::LazyLock;

use ouro_print::{Language, fitting};
use ouro_program::{Program, Sources};
use rayon::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};

use crate::project::OURO;

/// Words that a compiler has a meaning for, although they are none of C's.
const DEFINED: [&str; 3] = ["i386", "linux", "unix"];

/// How the names begin that the C has for what is in a function, and for what
/// has no name. A number follows.
const NUMBERED: [&str; 7] = [
    "DAT_", "FUN_", "frame_", "local_", "param_", "stack_", "uninit_",
];

/// The names that have a meaning in every file.
static OURS: LazyLock<FxHashSet<&str>> =
    LazyLock::new(|| OURO.lines().filter_map(defined).chain(DEFINED).collect());

/// What a line of `ouro.h` defines or declares: a macro, a type or a function.
fn defined(line: &str) -> Option<&str> {
    if let Some(rest) = line.strip_prefix("#define ") {
        return rest.split([' ', '(']).next();
    }
    // Each declaration starts at the first letter of a line, and no comment does.
    if !line.starts_with(|first: char| first.is_ascii_alphabetic()) {
        return None;
    }
    let start = line.split(" __attribute__").next()?;
    let start = start.split('(').next()?;
    start.trim_end_matches(';').rsplit(' ').next()
}

/// The names that are others in the C than in the program, by the address of
/// what has them.
#[derive(Default, Debug)]
pub(crate) struct Renamed(FxHashMap<u64, Box<str>>);

/// A name as C can have it, and who wants it.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
struct Wanted<'a> {
    name: Cow<'a, str>,
    /// Whether it is not that of a library's function, which has to have it.
    is_free: bool,
    address: u64,
}

impl Renamed {
    pub fn of(program: &Program<'_>) -> Self {
        let stubs = program.functions().iter();
        let stubs = stubs.filter(|start| start.said_by.has(Sources::STUB));
        let stubs: FxHashSet<u64> = stubs.map(|start| start.address).collect();
        let names: Vec<(u64, &str)> = program.names().collect();
        Self::given(&names, &stubs)
    }

    /// What is called in another way of what has these names, some of which are
    /// those of functions that only lead to a library.
    fn given(names: &[(u64, &str)], stubs: &FxHashSet<u64>) -> Self {
        let wanted = names.par_iter().map(|(address, name)| Wanted {
            name: fitting(name, Language::C),
            is_free: !stubs.contains(address),
            address: *address,
        });
        let mut wanted: Vec<Wanted<'_>> = wanted.collect();
        wanted.par_sort_unstable();
        Self(renamed(&wanted))
    }

    /// The name that something with a name has in the C.
    pub fn name<'a>(&'a self, address: u64, name: &'a str) -> Cow<'a, str> {
        match self.0.get(&address) {
            Some(name) => Cow::Borrowed(name),
            None => fitting(name, Language::C),
        }
    }
}

/// The new name of each that cannot have the one it wants. They are in order.
fn renamed(wanted: &[Wanted<'_>]) -> FxHashMap<u64, Box<str>> {
    let mut renamed = FxHashMap::default();
    for same in wanted.chunk_by(|one, other| one.name == other.name) {
        // The first one keeps the name.
        let kept = usize::from(!is_ours(&same[0].name) || !same[0].is_free);
        let others = same[kept..].iter();
        renamed.extend(others.map(|one| (one.address, new_name(one, wanted))));
    }
    renamed
}

/// A name with the address behind it, which is none that anything else wants.
fn new_name(one: &Wanted<'_>, wanted: &[Wanted<'_>]) -> Box<str> {
    let is_taken = |name: &str| {
        let at = wanted.partition_point(|one| *one.name < *name);
        wanted.get(at).is_some_and(|one| one.name == name)
    };
    let mut name = format!("{}_{:x}", one.name, one.address);
    while is_taken(&name) {
        name.push('_');
    }
    name.into()
}

/// Whether a name means something else in the C already.
fn is_ours(name: &str) -> bool {
    let is_number = |rest: &str| {
        let mut digits = rest.bytes();
        !rest.is_empty() && digits.all(|digit| digit.is_ascii_hexdigit())
    };
    let mut starts = NUMBERED.iter();
    OURS.contains(name) || starts.any(|start| name.strip_prefix(start).is_some_and(is_number))
}

#[cfg(test)]
mod tests {
    use ouro_print::Names;

    use super::*;
    use crate::survey::survey;
    use crate::testing::{corpus, ground};

    /// The names of what is at 16, 32 and so on.
    fn names<const N: usize>(names: [&str; N]) -> [String; N] {
        names_beside(&[], names)
    }

    /// The same, where those at some of the addresses only lead to a library.
    fn names_beside<const N: usize>(stubs: &[u64], names: [&str; N]) -> [String; N] {
        let mut places = (16..).step_by(16);
        let given = names.map(|name| (places.next().unwrap(), name));
        let renamed = Renamed::given(&given, &stubs.iter().copied().collect());
        given.map(|(address, name)| renamed.name(address, name).into_owned())
    }

    #[test]
    fn each_name_means_one_thing() {
        assert_eq!(names(["lock", "a", "lock"]), ["lock", "a", "lock_30"]);
        // Two that only differ in what C cannot write.
        assert_eq!(names(["f.part.0", "f_part.0"]), ["f_part_0", "f_part_0_20"]);
        // What a new name would be is somebody's.
        assert_eq!(names(["a", "a", "a_20"]), ["a", "a_20_", "a_20"]);
    }

    #[test]
    fn a_name_is_none_that_the_c_has_a_meaning_for() {
        let words = [
            "uint64_t",
            "carry8",
            "LOCK",
            "code",
            "param_1",
            "DAT_00001000",
        ];
        let found = names(words);
        assert_eq!(found[..3], ["uint64_t_", "carry8_20", "LOCK_30"]);
        assert_eq!(found[3..], ["code_", "param_1_50", "DAT_00001000_60"]);
        let words = [
            "uint128_t",
            "uint512_t",
            "sqrtl",
            "as_float",
            "ANYTHING",
            "unix",
        ];
        let found = names(words);
        assert_eq!(found[..3], ["uint128_t_10", "uint512_t_20", "sqrtl_30"]);
        assert_eq!(found[3..], ["as_float_40", "ANYTHING_50", "unix_60"]);
        // Those that `ouro.h` only has in a comment or for a parameter are free.
        let kept = ["a", "from", "both", "with", "bytes", "carry7"];
        assert_eq!(names(kept), kept);
        let kept = ["param_list", "local_time", "stack_size", "FUN_", "add"];
        assert_eq!(names(kept), kept);
    }

    #[test]
    fn a_hostile_name_is_only_a_name() {
        let hostile = [
            "int",
            "a\n#include \"/etc/passwd\"\n",
            "*/ int main() { system(\"x\"); } /*",
            "",
            "9lives",
            "\u{202e}evil",
        ];
        for name in names(hostile) {
            let mut letters = name.chars();
            assert!(letters.all(|one| one == '_' || one.is_ascii_alphanumeric()));
            assert!(ouro_print::fits(&name, Language::C), "{name}");
        }
    }

    #[test]
    fn each_function_of_a_program_has_a_name_of_its_own() {
        // Its copy of the C library has several functions of the same name.
        let bytes = corpus("basic.static");
        let program = Program::read(&bytes).unwrap();
        let (ground, _) = survey(&program, ground(b"").target, &[]);
        let starts = ground.functions.starts().iter();
        let names = starts.map(|start| {
            let mut name = String::new();
            ground.function(*start, &mut name);
            name
        });
        let mut names: Vec<String> = names.collect();
        let count = names.len();
        names.sort_unstable();
        names.dedup();
        assert_eq!((names.len(), count > 1000), (count, true));
        assert!(names.contains(&"main".to_owned()));
    }

    #[test]
    fn a_function_of_a_library_keeps_its_name() {
        let found = names_beside(&[32], ["strlen", "strlen"]);
        assert_eq!(found, ["strlen_10", "strlen"]);
        // `ouro.h` declares it as the library has it.
        assert_eq!(names_beside(&[16], ["sqrt"]), ["sqrt"]);
    }
}
