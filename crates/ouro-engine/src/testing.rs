//! A small program and a small processor for the tests.
//!
//! An operand is written as `r8:4` for four bytes of the registers from 8 on,
//! `u0:8` for a temporary, `#10:8` for a number, and `@1000:8` for a place in
//! memory. All numbers but the sizes are in base sixteen.

use std::path::{Path, PathBuf};
use std::{env, fs, process};

use ouro_core::Opcode;
use ouro_ir::objects::Reference;
use ouro_program::Program;
use ouro_sleigh::pcode::{CONST_SPACE, PcodeOp, Varnode};
use rustc_hash::FxHashMap;
use serde_json::json;

use crate::body::Body;
use crate::ground::{Functions, Ground, Jumps};
use crate::library::Library;
use crate::names::Renamed;
use crate::structures::Structures;
use crate::target::Target;

/// Where the function starts.
pub(crate) const CODE: u64 = 0x1000;

/// Where the constants of the program are.
pub(crate) const CONSTANTS: u64 = 0x2000;

/// Where its variables are. All start as zero.
pub(crate) const VARIABLES: u64 = 0x3000;

/// How many bytes each instruction has.
pub(crate) const LENGTH: u32 = 4;

pub(crate) fn varnode(text: &str) -> Varnode {
    let (place, size) = text.split_once(':').unwrap();
    let (kind, offset) = place.split_at(1);
    let space = match kind {
        "#" => CONST_SPACE,
        "u" => 2,
        "@" => 3,
        "r" => 4,
        _ => panic!("{text} is in no space"),
    };
    Varnode {
        space,
        size: size.parse().unwrap(),
        offset: u64::from_str_radix(offset, 16).unwrap(),
    }
}

/// An operation: what it makes, if anything, and what it reads.
pub(crate) fn op(opcode: Opcode, made: &str, read: &str) -> PcodeOp {
    PcodeOp {
        opcode,
        output: (!made.is_empty()).then(|| varnode(made)),
        inputs: read.split_whitespace().map(varnode).collect(),
    }
}

/// A program with these constants. A second function starts in the middle of
/// its code.
pub(crate) fn ground(constants: &[u8]) -> Ground<'static> {
    ground_of(elf(constants))
}

/// The same with this for its first bytes of code. If it is `movable`, its file
/// leaves open where it is put, and that is at its [`base`](Program::base).
pub(crate) fn ground_with(code: &[u8], constants: &[u8], movable: bool) -> Ground<'static> {
    let mut file = elf(constants);
    file[CODE as usize..][..code.len()].copy_from_slice(code);
    // What kind of file it is.
    file[16] += u8::from(movable);
    ground_of(file)
}

/// The same where compilers moved parts of functions away: each of these goes
/// from its start to its end. The file says so by where their frames are, in a
/// table behind the constants.
pub(crate) fn ground_in_parts(constants: &[u8], parts: &[(u64, u64)]) -> Ground<'static> {
    let header = CONSTANTS + constants.len() as u64;
    let to_table = (header + 12).to_le_bytes();
    // Who is called has the frame 8 bytes from what register 7 holds.
    let mut table = b"\x0c\0\0\0\0\0\0\0\x01\0\x01\x78\x10\x0c\x07\x08".to_vec();
    let mut add = |(start, end): (u64, u64), frame: [u8; 4]| {
        let back = table.len() as u32 + 4;
        table.extend([24, back].map(u32::to_le_bytes).concat());
        table.extend([start, end - start].map(u64::to_le_bytes).concat());
        table.extend(frame);
    };
    add((CODE, CODE + 0x800), [0; 4]);
    for (part, away) in parts.iter().zip((16..).step_by(8)) {
        add(*part, [0x0c, 6, away, 0]);
    }
    let constants = [constants, b"\x01\x04\xff\xff", &to_table, &table].concat();
    let mut file = elf(&constants);
    // One more segment: the header of that table.
    file[56] += 1;
    file[64 + 3 * 56..][..4].copy_from_slice(&0x6474_e550_u32.to_le_bytes());
    file[64 + 3 * 56 + 16..][..8].copy_from_slice(&header.to_le_bytes());
    let ground = ground_of(file);
    assert_eq!(ground.program.parts().len(), parts.len());
    ground
}

fn ground_of(file: Vec<u8>) -> Ground<'static> {
    let program = Program::read(file.leak()).unwrap();
    let code = program.base() + CODE;
    Ground {
        program: Box::leak(Box::new(program)),
        target: Box::leak(Box::new(target())),
        library: Library::default(),
        names: Renamed::default(),
        functions: Functions::new(vec![code, code + 0x800]),
        named: Vec::new(),
        choices: FxHashMap::default(),
        varying: FxHashMap::default(),
        structures: Structures::default(),
    }
}

/// What is known of a program before anything was looked at.
pub(crate) fn unseen<'a>(program: &'a Program<'a>) -> Ground<'a> {
    let starts = program.functions().iter().map(|start| start.address);
    Ground {
        program,
        library: Library::of(program),
        functions: Functions::new(starts.collect()),
        ..ground(b"")
    }
}

/// An address that code names, and does nothing with that is known.
pub(crate) const fn named(address: u64) -> Reference {
    Reference {
        address,
        is_taken: false,
        is_reached: false,
        written: 0,
    }
}

/// A table with these entries, each of four bytes.
pub(crate) fn table(entries: &[u64], base: u64) -> Vec<u8> {
    let entries = entries.iter().map(|entry| entry.wrapping_sub(base) as u32);
    entries.flat_map(u32::to_le_bytes).collect()
}

/// Put instructions into a program, one after the other from each of these
/// addresses on.
pub(crate) fn put<Ops: AsRef<[PcodeOp]>>(ground: &Ground<'_>, code: &[(u64, &[Ops])]) {
    let code = code.iter().flat_map(|(start, code)| {
        let addresses = (*start..).step_by(LENGTH as usize);
        let code = code.iter().map(|ops| (LENGTH, ops.as_ref().to_vec()));
        addresses.zip(code)
    });
    ground.target.code.set(code.collect()).unwrap();
}

/// The function with this code. For some of its jumps it is known where they
/// go.
pub(crate) fn body<Ops: AsRef<[PcodeOp]>>(
    ground: &Ground<'_>,
    jumps: &Jumps,
    code: &[Ops],
) -> Body {
    put(ground, &[(CODE, code)]);
    let mut body = Body::default();
    body.follow(ground.job(CODE, jumps));
    body
}

/// Jump to where the table at an address says for the number in register 0.
pub(crate) fn jump(table: u64) -> Vec<PcodeOp> {
    use Opcode::{BranchInd, IntAdd, IntMult, IntSExt, IntZExt, Load};
    vec![
        op(IntZExt, "r8:8", "r0:4"),
        op(IntMult, "u0:8", "r8:8 #4:8"),
        op(IntAdd, "u8:8", &format!("u0:8 #{table:x}:8")),
        op(Load, "u10:4", "#3:4 u8:8"),
        op(IntSExt, "r8:8", "u10:4"),
        op(IntAdd, "r8:8", &format!("r8:8 #{table:x}:8")),
        op(BranchInd, "", "r8:8"),
    ]
}

/// One of the programs for x86-64 that all tests share.
pub(crate) fn corpus(name: &str) -> Vec<u8> {
    let folder = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/corpus/elf-x86_64");
    fs::read(Path::new(folder).join(name)).unwrap()
}

/// A program whose loader does something of this kind at 103fc8, with this
/// number. In the corpus that is where the address of `strtol` comes.
pub(crate) fn relinked(kind: u8, added: i64) -> Vec<u8> {
    let mut bytes = corpus("basic.O2");
    let slot = 0x3FC8_u64.to_le_bytes();
    let entry = bytes.windows(8).position(|part| part == slot).unwrap();
    assert_eq!(bytes[entry + 8], 7);
    bytes[entry + 8] = kind;
    bytes[entry + 16..entry + 24].copy_from_slice(&added.to_le_bytes());
    bytes
}

/// An empty folder for one test, which is deleted after it.
pub(crate) struct Folder(PathBuf);

impl Folder {
    pub fn new(name: &str) -> Self {
        let path = env::temp_dir().join(format!("ouro-engine-{name}-{}", process::id()));
        // One that was left over by a test that was stopped.
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).unwrap();
        Self(path)
    }

    pub fn path(&self) -> &Path {
        &self.0
    }

    /// All files in it, each with its path from here and its text.
    pub fn files(&self) -> Vec<(String, String)> {
        let mut found = Vec::new();
        files_in(&self.0, "", &mut found);
        found.sort_unstable();
        found
    }
}

/// Find the files in a folder that has this path, and those below it.
fn files_in(folder: &Path, path: &str, found: &mut Vec<(String, String)>) {
    for entry in fs::read_dir(folder).unwrap() {
        let entry = entry.unwrap();
        let name = format!("{path}{}", entry.file_name().to_str().unwrap());
        if entry.path().is_dir() {
            files_in(&entry.path(), &format!("{name}/"), found);
        } else {
            found.push((name, fs::read_to_string(entry.path()).unwrap()));
        }
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// A program for x86-64 with a page of code, its constants, and room for three
/// variables.
fn elf(constants: &[u8]) -> Vec<u8> {
    let size = constants.len() as u64;
    let segments = [
        (5, CODE, [0x1000; 2]),
        (4, CONSTANTS, [size; 2]),
        (6, VARIABLES, [0, 0x18]),
    ];
    let mut file = b"\x7fELF\x02\x01\x01\0\0\0\0\0\0\0\0\0\x02\0\x3e\0\x01\0\0\0".to_vec();
    file.extend([CODE, 64, 0].iter().flat_map(|word| word.to_le_bytes()));
    let halves = [0_u16, 0, 64, 56, segments.len() as u16, 0, 0, 0];
    file.extend(halves.iter().flat_map(|half| half.to_le_bytes()));
    for (flags, start, [filled, size]) in segments {
        file.extend([1_u32, flags].iter().flat_map(|word| word.to_le_bytes()));
        let words = [start, start, start, filled, size, 0x1000];
        file.extend(words.iter().flat_map(|word| word.to_le_bytes()));
    }
    file.resize(CONSTANTS as usize, 0);
    file.extend(constants);
    file
}

/// Where the words of a language begin that tell its instructions: after its header and the
/// masks of its five spaces.
pub(crate) const DECODER: i64 = 21;

/// A processor that knows no instruction. Its functions take what they need in
/// the registers 38 and 30, give back what is in 0, or in 0 and 10, or a number
/// with a fraction in 80, and keep 18.
pub(crate) fn target() -> Target {
    target_with(&[2, 0])
}

/// The same processor with these words, from [`DECODER`] on, for how its instructions are
/// told from one another and what they do.
pub(crate) fn target_with(decoder: &[i64]) -> Target {
    let mut words = vec![0x4F55_524F_494D_4731_i64, 3, 0, 0, 64, 0, 0, 0, 0, 0];
    words.extend([5, 16, DECODER, 0, 0, 0]);
    words.extend([-1; 5]);
    words.extend(decoder);
    words[2] = words.len() as i64;
    let image: Vec<u8> = words.iter().flat_map(|word| word.to_le_bytes()).collect();
    let told = json!({
        "ram": 3, "pointer_size": 8, "context": null,
        "space_bigendian": [false, false, false, false, false],
        "bigendian": false, "register": 4, "unique": 2, "ranks": [0, 1, 2, 3, 4],
        "arguments": [[4, 0x38, 8], [4, 0x30, 8]], "results": [[4, 0, 8], [4, 0x80, 8], [4, 0x10, 8]],
        "unaffected": [[4, 0x18, 8], [4, 0x20, 8]], "pointer": [4, 0x20, 8], "extra_pop": 8,
        "integers": [[4, 0x38, 8], [4, 0x30, 8]], "integer_result": [4, 0, 8],
        "reals": [], "by_place": false, "stack": null, "guards": ["__stack_chk_fail_local"], "writes": [],
        "memory_bigendian": false, "entered": [], "registers": [], "userops": ["cpuid", "syscall"],
        "kernel": {
            "entries": [1], "number": [4, 0, 8], "arguments": [[4, 0x38, 8], [4, 0x30, 8]],
            "result": [4, 0, 8], "services": {"60": ["exit", 1]},
        },
    });
    Target::read(&image, told.to_string().as_bytes()).unwrap()
}
