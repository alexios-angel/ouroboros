//! Damaged copies of small programs. Each has to be read or refused: nothing
//! may panic, go on for ever or find more than the file has room for.

use std::path::Path;

use ouro_program::Program;

/// Small programs, and how much of each has to be there. The names that some
/// PE files have behind that are none of Windows' business.
const PROGRAMS: [(&str, usize); 7] = [
    ("elf-aarch64/basic.O1", 12544),
    ("elf-i386/stubs.O1", 13520),
    // Without its sections it is whole as soon as its last segment is.
    ("nosh-elf-x86_64/basic.O1", 0x3020),
    ("pe-x86_64/basic.O1.exe", 0x4260),
    ("emu-pe-i386/win32.O1.exe", 0x3230),
    ("macho-x86_64/data.O1", 17383),
    // Behind its names is only the signature.
    ("macho-arm64/basic.O1", 0xc32f),
];

/// How many copies of each are tried, more or less.
const COPIES: usize = 2000;

fn bytes_of(name: &str) -> Vec<u8> {
    let corpus = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/corpus");
    std::fs::read(Path::new(corpus).join(name)).unwrap()
}

/// Read a file and ask about each of its functions. Whether it was read.
fn survives(data: &[u8]) -> bool {
    let Ok(program) = Program::read(data) else {
        return false;
    };
    let found = program.functions().len() + program.imports().len() + program.segments().len();
    assert!(
        found <= data.len(),
        "{found} things in {} bytes",
        data.len()
    );
    for start in program.functions() {
        let bytes = program.bytes_at(start.address);
        assert!(bytes.is_empty() || program.segment_at(start.address).is_some());
        let _ = (
            program.name_at(start.address),
            program.pointer_at(start.address),
        );
    }
    true
}

#[test]
fn a_program_that_is_cut_off_is_refused() {
    for (name, needed) in PROGRAMS {
        let whole = bytes_of(name);
        let step = whole.len() / COPIES + 1;
        let lengths = (0..needed).step_by(step);
        let read: Vec<usize> = lengths.filter(|n| survives(&whole[..*n])).collect();
        assert_eq!(read, [], "{name}");
        assert!(!survives(&whole[..needed - 1]), "{name}");
        let lengths = (needed..=whole.len()).step_by(step);
        let refused: Vec<usize> = lengths.filter(|n| !survives(&whole[..*n])).collect();
        assert_eq!(refused, [], "{name}");
    }
}

#[test]
fn a_program_with_one_wrong_byte_is_read_or_refused() {
    let values = [0, 1, 0x7f, 0x80, 0xff];
    for (name, _) in PROGRAMS {
        let mut bytes = bytes_of(name);
        let places = (0..bytes.len()).step_by(bytes.len() / COPIES + 1);
        for (at, value) in places.zip(values.iter().cycle()) {
            let right = std::mem::replace(&mut bytes[at], *value);
            survives(&bytes);
            bytes[at] = right;
        }
    }
}
