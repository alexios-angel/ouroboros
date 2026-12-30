//! What is said of the programs of the test corpus.
//!
//! `programs.txt` has a line for each of them, and then all that is said of a
//! few, address by address: one for each kind of file. The answers were held
//! against those of the Python loaders when they were written there. With
//! `OURO_RECORD=1` set they are written anew: for a change that is meant to
//! change them.

use std::fmt::Write as _;
use std::path::Path;

use ouro_program::{Pointer, Program, Segment, Sources, Start, Unreadable};

const RECORD: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/programs.txt");
const CORPUS: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/corpus");

/// The programs of which all is written down.
const WHOLE: [&str; 8] = [
    "elf-x86_64/data.O2",
    "elf-aarch64/basic.O1",
    "elf-i386/stubs.O1",
    "nosh-elf-x86_64/basic.O1",
    "emu-pe-i386/dllwin.O1.dll",
    "emu-pe-x86_64/ordwin.O1.dll",
    "macho-arm64/data.O1",
    "macho-x86_64/basic.O1",
];

fn heading(name: &str, program: &Program<'_>) -> String {
    format!(
        "{name}: {:?} {} at {:#x}, entry {:#x}, {} segments, {} functions, {} imports\n",
        program.format(),
        program.language(),
        program.base(),
        program.entry().unwrap_or_default(),
        program.segments().len(),
        program.functions().len(),
        program.imports().len(),
    )
}

fn start_at<'a>(program: &'a Program<'_>, address: u64) -> Option<&'a Start> {
    let starts = program.functions();
    let at = starts.binary_search_by_key(&address, |start| start.address);
    at.ok().map(|at| &starts[at])
}

/// All that is said of one address, or nothing.
fn line(program: &Program<'_>, address: u64) -> String {
    let mut said = String::new();
    if let Some(name) = program.name_at(address) {
        write!(said, " {name}").unwrap();
    }
    if let Some(start) = start_at(program, address) {
        let size = start.end.map(|end| format!(" of {} bytes", end - address));
        let size = size.unwrap_or_default();
        write!(said, " (function{size}: {:?})", start.said_by).unwrap();
    }
    match program.pointer_at(address) {
        Some(Pointer::Address(to)) => write!(said, " -> {to:#x}").unwrap(),
        Some(Pointer::Import(import)) => {
            let library = import.library.as_deref().map(|name| format!(" of {name}"));
            write!(said, " -> {}{}", import.name, library.unwrap_or_default()).unwrap();
        }
        Some(Pointer::Chosen(by)) => write!(said, " -> what {by:#x} chooses").unwrap(),
        None => {}
    }
    if said.is_empty() {
        return said;
    }
    format!("  {address:#x}{said}\n")
}

fn segment(program: &Program<'_>, segment: &Segment<'_>) -> String {
    let rights = [
        (segment.readable, 'r'),
        (segment.writable, 'w'),
        (segment.sealed, 's'),
        (segment.executable, 'x'),
    ];
    let rights: String = rights
        .map(|(may, c)| if may { c } else { '-' })
        .iter()
        .collect();
    let Segment {
        name, start, size, ..
    } = segment;
    let held = segment.bytes.len();
    let mut out = format!("{start:#x} {rights} {name}, {size} bytes, {held} in the file\n");
    out.extend((*start..start + size).map(|address| line(program, address)));
    out
}

/// The files of the corpus, by their names in it, in order.
fn files() -> Vec<String> {
    let mut found = Vec::new();
    for folder in std::fs::read_dir(CORPUS).unwrap() {
        let folder = folder.unwrap().path();
        let files = std::fs::read_dir(&folder).into_iter().flatten();
        let files = files
            .map(|file| file.unwrap().path())
            .filter(|p| p.is_file());
        let name = |path: &Path| path.strip_prefix(CORPUS).unwrap().display().to_string();
        found.extend(files.map(|path| name(&path).replace('\\', "/")));
    }
    found.sort_unstable();
    found
}

#[test]
fn the_corpus_says_what_it_did() {
    let (mut lines, mut all) = (String::new(), String::new());
    for name in files() {
        let data = std::fs::read(Path::new(CORPUS).join(&name)).unwrap();
        let program = match Program::read(&data) {
            Ok(program) => program,
            Err(Unreadable::Format) => continue,
            Err(error) => panic!("{name}: {error}"),
        };
        lines += &heading(&name, &program);
        if WHOLE.contains(&&*name) {
            let segments = program.segments().iter();
            let segments: String = segments.map(|s| segment(&program, s)).collect();
            write!(all, "\n=== {name}\n{segments}").unwrap();
        }
    }
    let said = lines + &all;
    if std::env::var_os("OURO_RECORD").is_some() {
        return std::fs::write(RECORD, said).unwrap();
    }
    let record = std::fs::read_to_string(RECORD).unwrap();
    let mut both = record.lines().zip(said.lines());
    assert_eq!(
        None,
        both.find(|(was, is)| was != is),
        "a line is not as it was"
    );
    assert_eq!(record.len(), said.len(), "one of the two has more lines");
}

#[test]
fn a_static_program_chooses_some_functions_when_it_starts() {
    let data = std::fs::read(Path::new(CORPUS).join("elf-x86_64/basic.static")).unwrap();
    let program = Program::read(&data).unwrap();
    let stubs = program.functions().iter();
    let stubs = stubs.filter(|start| start.said_by.has(Sources::STUB));
    let names = stubs.map(|stub| program.name_at(stub.address).unwrap());
    let names = names.collect::<Vec<_>>();
    let wanted = "strcpy strnlen memmove memcpy wcslen strrchr stpcpy strchrnul memchr strstr \
        strncmp memcmp strcasecmp_l wmemchr memset wcsnlen strcmp mempcpy strcspn strspn strlen \
        strchr";
    assert_eq!(names.join(" "), wanted);
    // The stubs jump through the slots in their order.
    for (slot, name) in (0x4a_a000..).step_by(8).zip(names) {
        let Some(Pointer::Chosen(by)) = program.pointer_at(slot) else {
            panic!("nobody chooses {name}");
        };
        let chooser = program.name_at(by).unwrap();
        assert!(chooser.ends_with(&format!("{name}_ifunc")), "{chooser}");
    }
}
