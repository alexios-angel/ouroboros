//! Programs of which it is known which file each function is of.

use std::fs;
use std::path::Path;

use ouro_program::{Program, Sources};

use crate::Facts;

/// Where a program that is made here has its code, and what it cannot change.
pub(crate) const CODE: u64 = 0x10_0000;
pub(crate) const CONSTANTS: u64 = 0x80_0000;
/// How many bytes each function has.
pub(crate) const SIZE: u64 = 16;

/// A program for a processor of 64 bits with so many functions and these
/// constants. It always has the same place in memory.
pub(crate) fn made(functions: usize, constants: &[u8]) -> Vec<u8> {
    let code = vec![0x90; functions * SIZE as usize];
    let mut file = b"\x7fELF\x02\x01\x01".to_vec();
    file.resize(16, 0);
    file.extend([2, 0, 62, 0, 1, 0, 0, 0]);
    file.extend([CODE, 64, 0].map(u64::to_le_bytes).concat());
    file.extend([0, 0, 0, 0, 64, 0, 56, 0, 2, 0, 0, 0, 0, 0, 0, 0]);
    // What can be run, and what can only be read.
    let mut from = 64 + 2 * 56;
    for (rights, start, bytes) in [(5_u32, CODE, &code[..]), (4, CONSTANTS, constants)] {
        file.extend([1, rights].map(u32::to_le_bytes).concat());
        let size = bytes.len() as u64;
        file.extend(
            [from, start, start, size, size, 1]
                .map(u64::to_le_bytes)
                .concat(),
        );
        from += size;
    }
    [file, code, constants.to_vec()].concat()
}

/// Where the functions of such a program start.
pub(crate) fn starts(functions: usize) -> Vec<u64> {
    (0..functions as u64)
        .map(|number| CODE + number * SIZE)
        .collect()
}

/// Numbers that look like chance, the same each time.
pub(crate) struct Chance(pub u64);

impl Chance {
    pub fn below(&mut self, end: u32) -> u32 {
        self.0 = self
            .0
            .wrapping_mul(6_364_136_223_846_793_005)
            .wrapping_add(1);
        ((self.0 >> 33) % u64::from(end)) as u32
    }
}

/// A program whose files are known.
#[derive(Default)]
struct Source {
    of: Vec<u32>,
    calls: Vec<(u32, u32)>,
    refers: Vec<(u32, u64)>,
}

impl Source {
    /// Files of 5 to 34 functions.
    fn new(files: u32) -> Self {
        let mut source = Self::default();
        let mut chance = Chance(1);
        for file in 0..files {
            let first = source.of.len() as u32;
            let size = 5 + chance.below(30);
            source.of.extend((0..size).map(|_| file));
            for function in first..first + size {
                source.add(function, first, &mut chance);
            }
        }
        source.calls.sort_unstable();
        source.calls.dedup();
        source.refers.sort_unstable();
        source.refers.dedup();
        source
    }

    /// Let a function call some others of its file and some of all before it, use
    /// constants of its own, and one that others of its file may use too.
    fn add(&mut self, function: u32, first: u32, chance: &mut Chance) {
        let size = self.of.len() as u32 - first;
        for _ in 0..chance.below(3) {
            self.calls.push((function, first + chance.below(size)));
            self.calls.push((function, chance.below(function + 1)));
        }
        let own = |function: u32, at: u32| CONSTANTS + u64::from(function * 16 + at);
        for at in 0..chance.below(3) {
            self.refers.push((function, own(function, at * 4)));
        }
        let other = first + chance.below(size);
        self.refers.push((function, own(other, 8)));
    }
}

/// Of 100 functions, how many are in a file of which most functions are of
/// their true file.
fn right(ours: &[u32], truth: &[u32]) -> usize {
    let mut pairs: Vec<_> = ours.iter().zip(truth).collect();
    pairs.sort_unstable();
    let files = pairs.chunk_by(|one, other| one.0 == other.0);
    let most = files.map(|file| {
        let truths = file.chunk_by(|one, other| one.1 == other.1);
        truths.map(<[_]>::len).max().unwrap_or_default()
    });
    most.sum::<usize>() * 100 / ours.len()
}

impl Source {
    /// Both measures: in the right file, and kept together. The program has
    /// these constants.
    fn measure(&self, constants: &[u8]) -> (usize, usize) {
        let bytes = made(self.of.len(), constants);
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &starts(self.of.len()),
            calls: &self.calls,
            refers: &self.refers,
        };
        let of = facts.files().of;
        (right(&of, &self.of), right(&self.of, &of))
    }
}

#[test]
fn files_are_found_by_calls_and_data() {
    let mut source = Source::new(200);
    let constants = vec![0xff; source.of.len() * 16];
    let (right, together) = source.measure(&constants);
    assert!(right >= 90 && together >= 90, "{right} {together}");
    // Most calls are not known, and then none is.
    source.calls = source.calls.into_iter().step_by(10).collect();
    let (right, together) = source.measure(&constants);
    assert!(right >= 80 && together >= 80, "{right} {together}");
    source.calls.clear();
    let (right, together) = source.measure(&constants);
    assert!(right >= 80 && together >= 80, "{right} {together}");
}

#[test]
fn files_are_found_by_calls_alone() {
    let mut source = Source::new(200);
    source.refers.clear();
    let (right, together) = source.measure(&[]);
    assert!(right >= 75 && together >= 90, "{right} {together}");
}

#[test]
fn a_program_with_nothing_to_go_by_is_one_file() {
    let bytes = made(100, &[]);
    let program = Program::read(&bytes).unwrap();
    for functions in [0, 1, 2, 100] {
        let facts = Facts {
            program: &program,
            starts: &starts(functions),
            calls: &[],
            refers: &[],
        };
        let files = facts.files();
        assert_eq!(files.of, vec![0; functions]);
        assert_eq!(files.names.len(), functions.min(1));
    }
}

pub(crate) const CORPUS: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/corpus");

#[test]
fn the_table_alone_shows_files_of_the_c_library() {
    let bytes = fs::read(Path::new(CORPUS).join("elf-x86_64/basic.static")).unwrap();
    let program = Program::read(&bytes).unwrap();
    let starts: Vec<u64> = program
        .functions()
        .iter()
        .map(|start| start.address)
        .collect();
    let facts = Facts {
        program: &program,
        starts: &starts,
        calls: &[],
        refers: &[],
    };
    let qsort = "do_swap msort_with_tmp.part.0 indirect_msort_with_tmp __qsort_r qsort";
    assert_eq!(file_of("qsort", &facts), qsort);
    let malloc = file_of("malloc_printerr", &facts);
    assert!(
        malloc.contains(" _int_malloc ") && malloc.contains(" _int_free "),
        "{malloc}"
    );
}

/// The names of all functions in the file of one.
fn file_of(function: &str, facts: &Facts<'_>) -> String {
    let of = facts.files().of;
    let name = |at: usize| facts.program.name_at(facts.starts[at]).unwrap_or_default();
    let one = (0..of.len()).find(|at| name(*at) == function).unwrap();
    let file = (0..of.len()).filter(|at| of[*at] == of[one]);
    file.map(name).collect::<Vec<_>>().join(" ")
}

#[test]
fn stubs_are_in_a_file_of_their_own() {
    let bytes = fs::read(Path::new(CORPUS).join("elf-x86_64/basic.O2")).unwrap();
    let program = Program::read(&bytes).unwrap();
    let functions = program.functions();
    let starts: Vec<u64> = functions.iter().map(|start| start.address).collect();
    let facts = Facts {
        program: &program,
        starts: &starts,
        calls: &[],
        refers: &[],
    };
    let files = facts.files();
    let last = files.names.len() as u32 - 1;
    for (start, file) in functions.iter().zip(&files.of) {
        assert_eq!(start.said_by.has(Sources::STUB), *file == last, "{start:?}");
    }
}
