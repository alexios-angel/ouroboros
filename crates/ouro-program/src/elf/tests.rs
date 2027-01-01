//! Small files made by hand, for what no program of the test corpus has.

use object::elf;

use super::names::{is_cold, is_mark};
use crate::{Pointer, Program, Sources, Unreadable, Unwound};

/// How a file writes its numbers.
#[derive(Clone, Copy)]
struct Form {
    wide: bool,
    big: bool,
}

/// A section of a file.
#[derive(Default)]
struct Part {
    name: &'static str,
    kind: elf::SectionType,
    address: u64,
    bytes: Vec<u8>,
    link: u64,
    /// Whether it cannot be run.
    is_data: bool,
}

impl Form {
    fn number(self, value: u64, size: usize) -> Vec<u8> {
        let mut bytes = value.to_le_bytes()[..size].to_vec();
        if self.big {
            bytes.reverse();
        }
        bytes
    }

    fn halves(self, values: &[u64]) -> Vec<u8> {
        values.iter().flat_map(|v| self.number(*v, 4)).collect()
    }

    fn words(self, values: &[u64]) -> Vec<u8> {
        let size = if self.wide { 8 } else { 4 };
        values.iter().flat_map(|v| self.number(*v, size)).collect()
    }

    /// The header of a section, with the place of its name and of its bytes.
    /// Every one is memory that can be written.
    fn heading(self, part: &Part, name: usize, at: usize) -> Vec<u8> {
        let size = part.bytes.len() as u64;
        let rights = if part.is_data { 3 } else { 7 };
        [
            self.halves(&[name as u64, part.kind.0.into()]),
            self.words(&[rights, part.address, at as u64, size]),
            self.halves(&[part.link, 0]),
            self.words(&[1, 0]),
        ]
        .concat()
    }

    /// A program that can be put anywhere and starts at 0x1000, with those
    /// sections after the empty one that each file begins with.
    fn file(self, machine: elf::Machine, mut parts: Vec<Part>) -> Vec<u8> {
        let (header, entry) = if self.wide { (64, 64) } else { (52, 40) };
        let names: String = parts.iter().flat_map(|part| [part.name, "\0"]).collect();
        parts.push(Part {
            kind: elf::SHT_STRTAB,
            address: parts[0].address + 0x8000,
            bytes: names.into_bytes(),
            ..Part::default()
        });
        let (mut body, mut table, mut name) = (Vec::new(), vec![0; entry], 0);
        for part in &parts {
            table.extend(self.heading(part, name, header + body.len()));
            body.extend(&part.bytes);
            name += part.name.len() + 1;
        }
        let ident = [
            b"\x7fELF",
            &[1 + u8::from(self.wide), 1 + u8::from(self.big), 1][..],
        ];
        let mut file = ident.concat();
        file.resize(16, 0);
        file.extend(self.number(elf::ET_DYN.0.into(), 2));
        file.extend(self.number(machine.0.into(), 2));
        file.extend(self.halves(&[1]));
        file.extend(self.words(&[0x1000, 0, (header + body.len()) as u64]));
        file.extend(self.halves(&[0]));
        let sizes = [header, 0, 0, entry, parts.len() + 1, parts.len()];
        file.extend(sizes.iter().flat_map(|size| self.number(*size as u64, 2)));
        [file, body, table].concat()
    }
}

fn part(name: &'static str, kind: elf::SectionType, address: u64, bytes: Vec<u8>) -> Part {
    Part {
        name,
        kind,
        address,
        bytes,
        ..Part::default()
    }
}

fn code() -> Part {
    part(".text", elf::SHT_PROGBITS, 0x1000, vec![0; 32])
}

const LITTLE: Form = Form {
    wide: true,
    big: false,
};

#[test]
fn numbers_are_read_in_the_byte_order_of_the_file() {
    let form = Form {
        big: true,
        ..LITTLE
    };
    let moved = form.words(&[0x2000, elf::R_AARCH64_RELATIVE.0.into(), 0x1008]);
    let parts = vec![
        code(),
        part(
            ".init_array",
            elf::SHT_INIT_ARRAY,
            0x2000,
            form.words(&[0, 0x10_1004, u64::MAX, 0]),
        ),
        part(".rela.dyn", elf::SHT_RELA, 0x3000, moved),
    ];
    let file = form.file(elf::EM_AARCH64, parts);
    let program = Program::read(&file).unwrap();
    assert_eq!(program.size(), file.len());
    assert_eq!(program.language(), "AARCH64:BE:64:v8A");
    assert_eq!(
        (program.base(), program.entry()),
        (0x10_0000, Some(0x10_1000))
    );
    assert_eq!(
        program.pointer_at(0x10_2000),
        Some(Pointer::Address(0x10_1008))
    );
    let starts = program.functions().iter().map(|s| (s.address, s.said_by));
    let wanted = [
        (0x10_1000, Sources::ENTRY),
        (0x10_1004, Sources::STARTER),
        (0x10_1008, Sources::STARTER),
    ];
    assert_eq!(starts.collect::<Vec<_>>(), wanted);
}

#[test]
fn a_library_that_has_a_place_of_its_own_stays_there() {
    let text = part(".text", elf::SHT_PROGBITS, 0x40_0000, vec![0; 32]);
    let file = LITTLE.file(elf::EM_X86_64, vec![text]);
    let program = Program::read(&file).unwrap();
    assert_eq!(
        (program.base(), program.segments()[0].start),
        (0, 0x40_0000)
    );
}

/// The code all stubs share, and two that jump through the slots which are 8
/// and 12 bytes into the table. The first has a mark that jumps may lead to it.
fn stubs() -> Vec<u8> {
    let shared = b"\xff\xb3\x04\0\0\0\xff\xa3\x08\0\0\0\xcc\xcc\xcc\xcc";
    let marked = b"\xf3\x0f\x1e\xfb\xff\xa3\x08\0\0\0\xcc\xcc\xcc\xcc\xcc\xcc";
    let plain = b"\xff\xa3\x0c\0\0\0\xcc\xcc\xcc\xcc\xcc\xcc\xcc\xcc\xcc\xcc";
    [&shared[..], marked, plain].concat()
}

/// A 32-bit program whose relocations leave the number to add in memory, and
/// whose stubs find their slots by a table of that name.
fn small_program(table: &'static str) -> Vec<u8> {
    let form = Form {
        wide: false,
        ..LITTLE
    };
    // Each symbol: its name, address and length, then its kind and section.
    let global = 0x10 | 1 << 16;
    let symbols = form.halves(&[0, 0, 0, 0, 0, 0x1010, 0, global, 6, 0, 0, 0x10]);
    let info = |symbol: u64, kind: elf::RelocationType| symbol << 8 | u64::from(kind.0);
    let relocations = [
        (0x2000, info(0, elf::R_386_RELATIVE)),
        (0x2004, info(1, elf::R_386_32)),
        (0x2008, info(2, elf::R_386_JMP_SLOT)),
        (0x200c, info(1, elf::R_386_JMP_SLOT)),
    ];
    let relocations = relocations
        .map(|(slot, info)| form.halves(&[slot, info]))
        .concat();
    let data = form.halves(&[0x1004, u64::from(u32::MAX) - 3, 0x99, 0x99]);
    let parts = vec![
        code(),
        part(table, elf::SHT_PROGBITS, 0x2000, data),
        Part {
            link: 4,
            ..part(".dynsym", elf::SHT_DYNSYM, 0x3000, symbols)
        },
        part(
            ".dynstr",
            elf::SHT_STRTAB,
            0x4000,
            b"there\0away\0".to_vec(),
        ),
        Part {
            link: 3,
            ..part(".rel.dyn", elf::SHT_REL, 0x5000, relocations)
        },
        part(".plt", elf::SHT_PROGBITS, 0x6000, stubs()),
    ];
    form.file(elf::EM_386, parts)
}

#[test]
fn a_relocation_without_a_number_adds_the_one_in_memory() {
    let file = small_program(".got");
    let program = Program::read(&file).unwrap();
    let at = |address| match program.pointer_at(address)? {
        Pointer::Address(to) => Some(format!("{to:#x}")),
        Pointer::Import(import) => Some(import.name.to_string()),
        Pointer::Chosen(_) => None,
    };
    assert_eq!(at(0x10_2000).as_deref(), Some("0x101004"));
    // Four less than the symbol.
    assert_eq!(at(0x10_2004).as_deref(), Some("0x10100c"));
    assert_eq!(at(0x10_2008).as_deref(), Some("away"));
    // What the slot of a stub holds before is no number to add.
    assert_eq!(at(0x10_200c).as_deref(), Some("0x101010"));
    assert_eq!(program.name_at(0x10_1010), Some("there"));
}

/// A program that asks twice for the address of `away`, with the same number.
/// It has `here`, for the loader to copy there what a library has.
fn asking() -> Vec<u8> {
    let info = |symbol: u64, kind: elf::RelocationType| symbol << 32 | u64::from(kind.0);
    let relocations = [
        [0x2000, info(1, elf::R_X86_64_64), 16],
        [0x2008, info(1, elf::R_X86_64_GLOB_DAT), 16],
        [0x2010, info(2, elf::R_X86_64_COPY), 0],
    ];
    // Each has its name, then its kind and section, its address and its length.
    let symbol = |name, section: u64, words| {
        let kind = LITTLE.halves(&[name, 0x11 | section << 16]);
        [kind, LITTLE.words(words)].concat()
    };
    let symbols = [
        vec![0; 24],
        symbol(1, 0, &[0, 0]),
        symbol(6, 2, &[0x2010, 8]),
    ];
    let names = b"\0away\0here\0".to_vec();
    let relocations = LITTLE.words(&relocations.concat());
    let parts = vec![
        code(),
        part(".data", elf::SHT_PROGBITS, 0x2000, vec![0; 24]),
        Part {
            link: 4,
            ..part(".dynsym", elf::SHT_DYNSYM, 0x3000, symbols.concat())
        },
        part(".dynstr", elf::SHT_STRTAB, 0x4000, names),
        Part {
            link: 3,
            ..part(".rela.dyn", elf::SHT_RELA, 0x5000, relocations)
        },
    ];
    LITTLE.file(elf::EM_X86_64, parts)
}

#[test]
fn what_a_library_has_is_asked_for_with_a_number_or_copied() {
    let file = asking();
    let program = Program::read(&file).unwrap();
    let imports = program.imports().iter();
    let imports: Vec<_> = imports
        .map(|one| (one.slot, &*one.name, one.added))
        .collect();
    // Only one of the two kinds adds the number.
    assert_eq!(imports, [(0x10_2000, "away", 16), (0x10_2008, "away", 0)]);
    let copied = [0x10_2008, 0x10_2010].map(|slot| program.is_copied(slot));
    assert_eq!(copied, [false, true]);
    assert_eq!(program.name_at(0x10_2010), Some("here"));
}

#[test]
fn stubs_are_found_where_the_file_does_not_say_how_long_they_are() {
    for table in [".got", ".got.plt"] {
        let file = small_program(table);
        let program = Program::read(&file).unwrap();
        let starts = program.functions().iter();
        let stubs = starts.filter(|start| start.said_by.has(Sources::STUB));
        let stubs = stubs.map(|s| (s.address, s.end, program.name_at(s.address)));
        let wanted = [
            (0x10_6000, Some(0x10_6010), None),
            (0x10_6010, Some(0x10_6020), Some("away")),
        ];
        assert_eq!(stubs.collect::<Vec<_>>(), wanted, "{table}");
        let behind = [0x10_6010, 0x10_6020].map(|stub| program.behind(stub));
        assert_eq!(behind, [None, Some(0x10_1010)], "{table}");
    }
}

/// The stub at a place in the table of them. It jumps through the slot at the same
/// place in theirs, and that counts from where the jump ends.
fn jump_through_slot(place: i32) -> Vec<u8> {
    let away = (0x2000 + 8 * place) - (0x6000 + 16 * place + 6);
    [&[0xff, 0x25][..], &away.to_le_bytes(), &[0xcc; 10]].concat()
}

/// A library with a stub for each of these symbols, which are told by their kind and
/// their address. Before them is one for whose slot the loader is told nothing.
fn library(symbols: &[(elf::SymbolType, u64)]) -> Vec<u8> {
    let count = symbols.len();
    let symbol = |(kind, address): &(elf::SymbolType, u64)| {
        let kind = LITTLE.halves(&[1, u64::from(0x10 | kind.0) | 1 << 16]);
        [kind, LITTLE.words(&[*address, 4])].concat()
    };
    let symbols = [vec![0; 24], symbols.iter().flat_map(symbol).collect()].concat();
    let fill = |number: u64| {
        let info = number << 32 | u64::from(elf::R_X86_64_JUMP_SLOT.0);
        LITTLE.words(&[0x2000 + 8 * number, info, 0])
    };
    let parts = vec![
        code(),
        Part {
            is_data: true,
            ..part(".got", elf::SHT_PROGBITS, 0x2000, vec![0; 8 + 8 * count])
        },
        Part {
            link: 4,
            ..part(".dynsym", elf::SHT_DYNSYM, 0x3000, symbols)
        },
        part(".dynstr", elf::SHT_STRTAB, 0x4000, b"\0own\0".to_vec()),
        Part {
            link: 3,
            ..part(
                ".rela.plt",
                elf::SHT_RELA,
                0x5000,
                (1..).take(count).flat_map(fill).collect(),
            )
        },
        part(
            ".plt",
            elf::SHT_PROGBITS,
            0x6000,
            (0..).take(1 + count).flat_map(jump_through_slot).collect(),
        ),
    ];
    LITTLE.file(elf::EM_X86_64, parts)
}

#[test]
fn a_stub_leads_to_a_function_only_where_the_loader_puts_one() {
    let file = library(&[
        (elf::STT_FUNC, 0x1010),
        // This is data, then comes the stub before it, and a function that chooses.
        (elf::STT_FUNC, 0x2000),
        (elf::STT_FUNC, 0x6010),
        (elf::STT_GNU_IFUNC, 0x1018),
    ]);
    let program = Program::read(&file).unwrap();
    let stubs = [0x10_6000, 0x10_6010, 0x10_6020, 0x10_6030, 0x10_6040];
    // One that leads to another stub does not go on from there.
    let behind = [None, Some(0x10_1010), None, Some(0x10_6010), None];
    assert_eq!(stubs.map(|stub| program.behind(stub)), behind);
    let starts = program.functions().iter();
    let others = starts.filter(|start| start.said_by.has(Sources::STUB));
    let others: Vec<u64> = others.map(|start| start.address).collect();
    assert_eq!(others, [0x10_6000, 0x10_6020, 0x10_6040]);
    assert_eq!(program.chosen_by(0x10_2020), Some(0x10_1018));
}

#[test]
fn a_packed_table_of_relocations_is_read() {
    // An address, and then a bit for each of the words after it. The lowest
    // bit says only that these are bits.
    let packed = LITTLE.words(&[0x2000, 0b1011]);
    let data = LITTLE.words(&[0x1000, 0x1001, 0x1002, 0x1003]);
    let parts = vec![
        code(),
        part(".data", elf::SHT_PROGBITS, 0x2000, data),
        part(".relr.dyn", elf::SHT_RELR, 0x3000, packed),
    ];
    let file = LITTLE.file(elf::EM_X86_64, parts);
    let program = Program::read(&file).unwrap();
    let pointers = [0x10_2000, 0x10_2008, 0x10_2010, 0x10_2018].map(|at| program.pointer_at(at));
    let to = |address| Some(Pointer::Address(address));
    assert_eq!(
        pointers,
        [to(0x10_1000), to(0x10_1001), None, to(0x10_1003)]
    );
}

/// A program that has these functions choose what comes into these slots.
fn program_that_chooses(choices: &[(u64, u64)]) -> Vec<u8> {
    let choose = elf::R_AARCH64_IRELATIVE.0.into();
    let relocations = choices.iter();
    let relocations =
        relocations.flat_map(|(slot, chooser)| LITTLE.words(&[*slot, choose, *chooser]));
    // Two symbols of the kind that names what is chosen.
    let symbol = |name| {
        let kind = LITTLE.halves(&[name, 0x1a | 1 << 16]);
        [kind, LITTLE.words(&[0x1008, 16])].concat()
    };
    let symbols = [vec![0; 24], symbol(1), symbol(9)].concat();
    let parts = vec![
        code(),
        Part {
            is_data: true,
            ..part(".got", elf::SHT_PROGBITS, 0x2000, vec![0; 24])
        },
        Part {
            link: 4,
            ..part(".symtab", elf::SHT_SYMTAB, 0x3000, symbols)
        },
        part(
            ".strtab",
            elf::SHT_STRTAB,
            0x4000,
            b"\0bestf64\0best\0".to_vec(),
        ),
        part(".rela.plt", elf::SHT_RELA, 0x5000, relocations.collect()),
    ];
    LITTLE.file(elf::EM_AARCH64, parts)
}

#[test]
fn a_function_that_chooses_is_one_of_the_program() {
    // The second is at no address of the file, and the third is data.
    let choices = [(0x2000, 0x1008), (0x2008, 0x9000_0000), (0x2010, 0x2000)];
    let file = program_that_chooses(&choices);
    let program = Program::read(&file).unwrap();
    let slots = [0x10_2000, 0x10_2008, 0x10_2010];
    let chosen = slots.map(|slot| program.pointer_at(slot));
    assert_eq!(chosen, [Some(Pointer::Chosen(0x10_1008)), None, None]);
    let choosers = slots.map(|slot| program.chosen_by(slot));
    assert_eq!(choosers, [Some(0x10_1008), None, None]);
    assert_eq!(program.pointers(), []);
    assert_eq!(program.name_at(0x10_1008), Some("best_ifunc"));
    let starts = program.functions().iter().map(|s| (s.address, s.said_by));
    let wanted = [(0x10_1000, Sources::ENTRY), (0x10_1008, Sources::STARTER)];
    assert_eq!(starts.collect::<Vec<_>>(), wanted);
}

#[test]
fn a_symbol_alone_tells_that_the_system_calls_a_function_that_chooses() {
    let file = program_that_chooses(&[]);
    let chooser = Program::read(&file).unwrap().functions()[1];
    assert_eq!(chooser.said_by, Sources::STARTER);
    assert_eq!((chooser.address, chooser.end), (0x10_1008, Some(0x10_1018)));
}

/// Which functions of a program others may ask for, if the table of its symbols
/// is of a kind. Of each symbol it is said where it is and what it is.
fn exports(kind: elf::SectionType, symbols: &[[u64; 2]]) -> Vec<bool> {
    let symbols = symbols.iter().flat_map(|[address, info]| {
        [LITTLE.halves(&[1, *info]), LITTLE.words(&[*address, 0])].concat()
    });
    let symbols = Part {
        link: 3,
        ..part(".symbols", kind, 0x3000, symbols.collect())
    };
    let names = part(".names", elf::SHT_STRTAB, 0x4000, b"\0a\0".to_vec());
    let file = LITTLE.file(elf::EM_X86_64, vec![code(), symbols, names]);
    let program = Program::read(&file).unwrap();
    let functions = program.functions().iter();
    functions
        .map(|start| start.said_by.has(Sources::EXPORT))
        .collect()
}

#[test]
fn others_may_ask_for_what_they_see_in_the_table_for_the_loader() {
    let bound = |bind: elf::SymbolBind, kind: elf::SymbolType| u64::from(bind.0 << 4 | kind.0);
    let seen = |visibility: elf::SymbolVisibility| u64::from(visibility.0) << 8;
    let (function, placed) = (elf::STT_FUNC, 1 << 16);
    let symbols = [
        [0, 0],
        [0x1000, bound(elf::STB_GLOBAL, function) | placed],
        [
            0x1001,
            bound(elf::STB_WEAK, function) | seen(elf::STV_PROTECTED) | placed,
        ],
        [
            0x1002,
            bound(elf::STB_GLOBAL, function) | seen(elf::STV_HIDDEN) | placed,
        ],
        [0x1003, bound(elf::STB_LOCAL, function) | placed],
        // Data, and what another program has.
        [0x1004, bound(elf::STB_GLOBAL, elf::STT_OBJECT) | placed],
        [0x1005, bound(elf::STB_GLOBAL, function)],
    ];
    assert_eq!(
        exports(elf::SHT_DYNSYM, &symbols),
        [true, true, false, false]
    );
    assert_eq!(exports(elf::SHT_SYMTAB, &symbols), [false; 4]);
}

#[test]
fn tables_that_lie_over_one_another_are_refused() {
    let table = || part(".rela.dyn", elf::SHT_RELA, 0x3000, vec![0; 96]);
    let mut file = LITTLE.file(elf::EM_X86_64, vec![code(), table(), table()]);
    assert!(Program::read(&file).is_ok());
    // Both tables are now said to be the whole file, but for what is less than
    // an entry of 24 bytes.
    let headings = file.len() - 5 * 64;
    let size = (file.len() / 24 * 24) as u64;
    for table in [2, 3] {
        let at = headings + table * 64 + 24;
        file[at..at + 16].copy_from_slice(&LITTLE.words(&[0, size]));
    }
    let error = Program::read(&file).unwrap_err();
    assert_eq!(
        error,
        Unreadable::Damaged("its tables lie over one another".into())
    );
}

fn again() -> Unreadable {
    Unreadable::Damaged("it says the same again and again".into())
}

/// A program with one section, and with so many copies of its heading.
fn copied(first: Part, copies: usize) -> Vec<u8> {
    let others = std::iter::repeat_with(Part::default).take(copies);
    let parts = std::iter::once(first).chain(others).collect();
    let mut file = LITTLE.file(elf::EM_X86_64, parts);
    // An empty heading is in front of all, and that of the names behind them.
    let first = file.len() - (copies + 2) * 64;
    for copy in 1..=copies {
        file.copy_within(first..first + 64, first + copy * 64);
    }
    file
}

#[test]
fn a_section_that_is_there_again_and_again_is_refused() {
    let letters: &str = "a".repeat(5000).leak();
    for (name, size) in [(letters, 0), (letters, 16), ("", 5000)] {
        let section = || part(name, elf::SHT_PROGBITS, 0x3000, vec![0; size]);
        assert!(Program::read(&copied(section(), 4)).is_ok());
        let error = Program::read(&copied(section(), 60)).unwrap_err();
        assert_eq!(error, again());
    }
}

/// A 32-bit program that says one long name again and again: so many symbols
/// have it, so many slots wait for it, so many stubs jump through those, so
/// many variables are copied from it, and so many more tables of symbols have
/// their names where it is.
fn repeating([symbols, slots, stubs, copies, tables]: [usize; 5]) -> Vec<u8> {
    let form = Form {
        wide: false,
        ..LITTLE
    };
    // Another program has what the symbols name.
    let symbol = form.halves(&[1, 0, 0, 0x10]);
    let stub = [&b"\xff\x25\0\x20\0\0"[..], &[0xcc; 10]].concat();
    let names = [&b"\0"[..], &[b'a'; 4000], b"\0"].concat();
    let linked = |link, part| Part { link, ..part };
    let asking = |kind: elf::RelocationType, times| {
        let entry = form.halves(&[0x2000, 1 << 8 | u64::from(kind.0)]);
        linked(2, part("", elf::SHT_REL, 0, entry.repeat(times)))
    };
    let symbols = symbol.repeat(symbols);
    let mut parts = vec![
        part("", elf::SHT_STRTAB, 0, names),
        linked(1, part("", elf::SHT_DYNSYM, 0, symbols)),
        asking(elf::R_386_JMP_SLOT, slots),
        asking(elf::R_386_COPY, copies),
        part(".plt", elf::SHT_PROGBITS, 0x3000, stub.repeat(stubs)),
    ];
    let table = || linked(1, part("", elf::SHT_SYMTAB, 0, Vec::new()));
    parts.extend(std::iter::repeat_with(table).take(tables));
    form.file(elf::EM_386, parts)
}

#[test]
fn a_long_name_that_is_said_again_and_again_is_refused() {
    let file = repeating([2; 5]);
    let program = Program::read(&file).unwrap();
    assert_eq!(program.imports()[0].name.len(), 4000);
    assert_eq!(program.names().map(|name| name.1.len()).max(), Some(4000));
    for what in 0..5 {
        let mut counts = [2; 5];
        counts[what] = 400;
        let error = Program::read(&repeating(counts)).unwrap_err();
        assert_eq!(error, again(), "{what}");
    }
}

#[test]
fn a_processor_that_is_not_known_is_named() {
    let file = LITTLE.file(elf::EM_RISCV, vec![code()]);
    assert_eq!(
        Program::read(&file).unwrap_err(),
        Unreadable::Processor(243)
    );
}

#[test]
fn the_part_of_a_function_is_known_by_its_name() {
    for name in ["main.cold", "main.cold.1", "a.cold.b.cold.12.3"] {
        assert!(is_cold(name.as_bytes()), "{name}");
    }
    for name in ["main", "cold", "main.cold.x", "main.colder", "a.cold.1b"] {
        assert!(!is_cold(name.as_bytes()), "{name}");
    }
}

#[test]
fn a_mark_of_the_assembler_is_no_name() {
    for name in ["$a", "$d", "$t.7", "$x.text.main"] {
        assert!(is_mark(name.as_bytes()), "{name}");
    }
    // A name of Swift begins with `$s`.
    for name in ["$s4main", "$dx", "$", "", "x", "a$d"] {
        assert!(!is_mark(name.as_bytes()), "{name}");
    }
}

/// A symbol: its name, what it is, who may see it, and its address.
type Symbol = (&'static str, elf::SymbolType, u64, u64);

/// A program with these symbols. All are of a section.
fn program_with(symbols: &[Symbol]) -> Vec<u8> {
    let (mut names, mut table) = (vec![0], vec![0; 24]);
    for (name, kind, seen, address) in symbols {
        let info = u64::from(kind.0) | seen | 1 << 16;
        let place = if name.is_empty() { 0 } else { names.len() };
        table.extend(LITTLE.halves(&[place as u64, info]));
        table.extend(LITTLE.words(&[*address, 0]));
        names.extend([name.as_bytes(), b"\0"].concat());
    }
    let symbols = Part {
        link: 4,
        ..part(".symtab", elf::SHT_SYMTAB, 0, table)
    };
    let names = part(".strtab", elf::SHT_STRTAB, 0, names);
    let data = part(".data", elf::SHT_PROGBITS, 0x2000, vec![0; 16]);
    LITTLE.file(elf::EM_X86_64, vec![code(), data, symbols, names])
}

#[test]
fn what_stands_behind_the_name_of_a_source_file_is_from_it() {
    let (global, hidden) = (1 << 4, u64::from(elf::STV_HIDDEN.0) << 8);
    let program = program_with(&[
        ("x", elf::STT_OBJECT, 0, 0x2000),
        ("a.c", elf::STT_FILE, 0, 0),
        ("x", elf::STT_FUNC, 0, 0x1000),
        ("x", elf::STT_FUNC, hidden, 0x1004),
        ("x", elf::STT_OBJECT, 0, 0x2008),
        ("$x", elf::STT_NOTYPE, 0, 0x1010),
        ("x", elf::STT_TLS, 0, 0x1010),
        ("x", elf::STT_FUNC, 0, 0x1008),
        ("b.c", elf::STT_FILE, 0, 0),
        // The same place as one of the other file, and one that all may see.
        ("x", elf::STT_FUNC, 0, 0x1008),
        ("x", elf::STT_FUNC, 0, 0x100c),
        ("x", elf::STT_FUNC, global, 0x100c),
        ("x", elf::STT_FUNC, global, 0x1018),
        ("", elf::STT_FILE, 0, 0),
        ("x", elf::STT_FUNC, 0, 0x1014),
    ]);
    let program = Program::read(&program).unwrap();
    assert_eq!(program.source_files(), ["a.c", "b.c"]);
    let origins = program.origins().iter();
    let origins = origins.map(|(at, origin)| (at - program.base(), origin.file, origin.is_own));
    let wanted = [
        (0x1000, 0, true),
        (0x1004, 0, false),
        (0x100c, 1, false),
        (0x2008, 0, true),
    ];
    assert_eq!(origins.collect::<Vec<_>>(), wanted);
}

#[test]
fn a_symbol_says_how_much_data_there_is() {
    let symbol = |name: u64, kind: elf::SymbolType, address: u64, size: u64| {
        let info = (u64::from(elf::STB_GLOBAL.0) << 4 | u64::from(kind.0)) | 1 << 16;
        [LITTLE.halves(&[name, info]), LITTLE.words(&[address, size])].concat()
    };
    let symbols = [
        vec![0; 24],
        symbol(1, elf::STT_OBJECT, 0x2008, 4),
        symbol(3, elf::STT_FUNC, 0x1000, 32),
        symbol(1, elf::STT_OBJECT, 0x2000, 6),
        // Two for one address, and one that does not say it.
        symbol(3, elf::STT_OBJECT, 0x2000, 8),
        symbol(1, elf::STT_NOTYPE, 0x200c, 0),
    ];
    let symbols = Part {
        link: 4,
        ..part(".symtab", elf::SHT_SYMTAB, 0, symbols.concat())
    };
    let names = part(".strtab", elf::SHT_STRTAB, 0, b"\0a\0b\0".to_vec());
    let data = part(".data", elf::SHT_PROGBITS, 0x2000, vec![0; 16]);
    let file = LITTLE.file(elf::EM_X86_64, vec![code(), data, symbols, names]);
    let program = Program::read(&file).unwrap();
    let sizes = program
        .sizes()
        .iter()
        .map(|size| (size.0 - program.base(), size.1));
    assert_eq!(sizes.collect::<Vec<_>>(), [(0x2000, 8), (0x2008, 4)]);
    let names = program.names().map(|name| name.0 - program.base());
    assert_eq!(names.collect::<Vec<_>>(), [0x1000, 0x2000, 0x2008, 0x200c]);
}

#[test]
fn the_table_for_exceptions_is_told_in_its_order() {
    let shared = LITTLE.halves(&[12, 0, 0x7c01_0001, 8]);
    // How long an entry is, how far back the shared part is, a function, how
    // long that is, and an instruction that only this processor has.
    let entry = |back: u64, start: u64, spare: &[u64]| {
        let head = LITTLE.halves(&[24 + 4 * spare.len() as u64, back]);
        let instructions = LITTLE.halves(&[&[0x2d], spare].concat());
        [head, LITTLE.words(&[start, 8]), instructions].concat()
    };
    let first = [shared.clone(), entry(20, 0x1010, &[0])].concat();
    let second = [shared, entry(20, 0x1000, &[])].concat();
    let table = part(
        ".eh_frame",
        elf::SHT_PROGBITS,
        0x2000,
        [&first[..], &second].concat(),
    );
    let file = LITTLE.file(elf::EM_AARCH64, vec![code(), table]);
    let program = Program::read(&file).unwrap();
    let entry = |start, shared, last| Unwound {
        start: program.base() + start,
        shared,
        last,
    };
    assert_eq!(
        program.unwound(),
        [entry(0x1010, 0, true), entry(0x1000, first.len(), false)]
    );
}
