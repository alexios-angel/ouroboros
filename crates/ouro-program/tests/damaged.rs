//! Damaged copies of small programs. Each has to be read or refused: nothing
//! may panic, go on for ever or find more than the file has room for.

use std::path::Path;

use ouro_program::Program;

const PROGRAMS: [&str; 3] = [
    "elf-aarch64/basic.O1",
    "elf-i386/stubs.O1",
    "nosh-elf-x86_64/basic.O1",
];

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
    for name in PROGRAMS {
        let whole = bytes_of(name);
        assert!(survives(&whole), "{name}");
        let read: Vec<usize> = (0..whole.len())
            .step_by(5)
            .filter(|n| survives(&whole[..*n]))
            .collect();
        // The table of sections is at the end of a file. The one that has
        // none is whole as soon as its last segment is.
        let last = if name.starts_with("nosh") {
            0x3020
        } else {
            whole.len()
        };
        assert_eq!(read.iter().find(|length| **length < last), None, "{name}");
    }
}

#[test]
fn a_program_with_one_wrong_byte_is_read_or_refused() {
    let values = [0, 1, 0x7f, 0x80, 0xff];
    for name in PROGRAMS {
        let mut bytes = bytes_of(name);
        for at in 0..bytes.len() {
            let right = std::mem::replace(&mut bytes[at], values[at % values.len()]);
            survives(&bytes);
            bytes[at] = right;
        }
    }
}
