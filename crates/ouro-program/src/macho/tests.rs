//! Small files made by hand, for what no program of the test corpus has.

use object::macho::{self, CpuType, LoadCommandType, SectionFlags};

use crate::{Pointer, Program, Sources, Start, Unreadable};

/// How a file has its addresses: from where on, and each as how many numbers
/// of 32 bits.
#[derive(Clone, Copy)]
struct Form {
    base: u64,
    words: usize,
}

const WIDE: Form = Form {
    base: 0x1_0000_0000,
    words: 2,
};
const NARROW: Form = Form {
    base: 0x1_0000,
    words: 1,
};

/// A segment that is one section. The file has it as far from its start as the
/// memory has it from the base.
#[derive(Clone, Copy)]
struct Part {
    names: [&'static str; 2],
    place: u32,
    size: u32,
    kind: SectionFlags,
    /// How long each stub is, in a section of them.
    stub: u32,
}

const CODE: Part = Part {
    names: ["__TEXT", "__text"],
    place: 0,
    size: 0x20,
    kind: SectionFlags(0),
    stub: 0,
};
/// Where the slots are in most of the files.
const DATA: Part = Part {
    names: ["__DATA_CONST", "__const"],
    place: 0x400,
    ..CODE
};

fn bytes(numbers: &[u32]) -> Vec<u8> {
    numbers.iter().flat_map(|n| n.to_le_bytes()).collect()
}

fn command(kind: LoadCommandType, numbers: &[u32]) -> Vec<u32> {
    let size = 4 * (numbers.len() as u32 + 2);
    [&[kind.0, size], numbers].concat()
}

/// The 16 bytes of a name.
fn name(name: &str) -> [u32; 4] {
    let mut bytes = [0; 16];
    bytes[..name.len()].copy_from_slice(name.as_bytes());
    let name = u128::from_le_bytes(bytes);
    [0, 32, 64, 96].map(|at| (name >> at) as u32)
}

impl Form {
    fn number(self, value: u64) -> Vec<u32> {
        [value as u32, (value >> 32) as u32][..self.words].to_vec()
    }

    fn segment(self, part: Part) -> Vec<u32> {
        let [segment, section] = part.names.map(name);
        let start = self.number(self.base + u64::from(part.place));
        let offset = self.number(part.place.into());
        let size = self.number(part.size.into());
        let rights = [7, 7, 1, macho::SG_READ_ONLY.0];
        let rest = [part.place, 0, 0, 0, part.kind.0, 0, part.stub, 0];
        let numbers = [
            [&segment[..], &start, &size, &offset, &size, &rights].concat(),
            [&section[..], &segment, &start, &size].concat(),
            rest[..6 + self.words].to_vec(),
        ];
        let kinds = [macho::LC_SEGMENT, macho::LC_SEGMENT_64];
        command(kinds[self.words - 1], &numbers.concat())
    }

    /// A file that begins with those commands, and has those bytes where each
    /// of them says.
    fn file(self, commands: &[Vec<u32>], held: &[(usize, &[u8])]) -> Vec<u8> {
        let head = match self.words {
            1 => [macho::MH_MAGIC, macho::CPU_TYPE_X86.0],
            _ => [macho::MH_MAGIC_64, macho::CPU_TYPE_X86_64.0],
        };
        let all = commands.concat();
        let counts = [0, 2, commands.len() as u32, 4 * all.len() as u32, 0, 0];
        let mut file = bytes(&[&head, &counts[..4 + self.words], &all].concat());
        for (place, bytes) in held {
            file.resize(file.len().max(place + bytes.len()), 0);
            file[*place..place + bytes.len()].copy_from_slice(bytes);
        }
        file
    }
}

/// A program with slots in one chain. `kind` is the form of a slot. They can
/// ask for a name, and the file says it so many times.
fn chained(kind: u32, slots: &[u64], name: &str, times: u32) -> Vec<u8> {
    let table = [
        // Where the other parts are, and how many names there are.
        &[0, 28, 64, 64 + 4 * times, times, 1, 0][..],
        // Of two segments the second one has a chain, in its first page.
        &[2, 0, 12, 24, kind << 16 | 0x1000, 0x400, 0, 0, 1],
        &vec![1 << 9 | 1; times as usize],
    ];
    let name = format!("\0{name}\0").into_bytes();
    let table = [bytes(&table.concat()), name].concat();
    let size = 8 * slots.len() as u32;
    let commands = [
        WIDE.segment(CODE),
        WIDE.segment(Part { size, ..DATA }),
        command(macho::LC_DYLD_CHAINED_FIXUPS, &[0x2000, table.len() as u32]),
    ];
    let slots: Vec<u8> = slots.iter().flat_map(|slot| slot.to_le_bytes()).collect();
    WIDE.file(&commands, &[(0x400, &slots), (0x2000, &table)])
}

#[test]
fn a_chain_is_followed_from_slot_to_slot() {
    let next = |bytes: u64| (bytes / 4) << 51;
    let base = WIDE.base;
    // One form counts from the base, and the other has whole addresses.
    for (kind, from) in [(6, 0), (2, base)] {
        // The slot for the name wants an address that is 24 bytes further.
        let slots = [
            from | 8 | next(8),
            1 << 63 | 24 << 24 | next(16),
            7,
            from | 16,
        ];
        let data = chained(kind, &slots, "_puts", 1);
        let program = Program::read(&data).unwrap();
        let import = &program.imports()[0];
        assert_eq!((&*import.name, import.added), ("puts", 24));
        let found = [0, 8, 16, 24].map(|slot| program.pointer_at(base + 0x400 + slot));
        let address = |place| Some(Pointer::Address(base + place));
        assert_eq!(
            found,
            [address(8), Some(Pointer::Import(import)), None, address(16)]
        );
        assert!(program.segments()[1].sealed);
    }
}

#[test]
fn a_chain_that_asks_for_no_name_of_the_file_is_refused() {
    let data = chained(6, &[1 << 63 | 1, 0, 0, 0], "_puts", 1);
    let error = Program::read(&data).unwrap_err();
    assert_eq!(
        error,
        Unreadable::Damaged("a slot is for a name that is not there".into())
    );
}

/// A program that has lists of its slots, which are in a section of a kind: two
/// with addresses, and one for a name. The list for the addresses is this one.
/// A 64-bit program has the name in the list of those that are asked for late.
fn listed(form: Form, kind: SectionFlags, addresses: &[u8]) -> Vec<u8> {
    let third = 8 * form.words as u8;
    // It wants an address that is 24 bytes past that of the name.
    let names = [b"\x11\x40_puts\0\x51\x71", &[third, 0x60, 24, 0x90][..]].concat();
    let mut lists = [0; 10];
    lists[..2].copy_from_slice(&[0x500, addresses.len() as u32]);
    lists[4 * form.words - 2..][..2].copy_from_slice(&[0x600, names.len() as u32]);
    let commands = [
        form.segment(CODE),
        form.segment(Part { kind, ..DATA }),
        command(macho::LC_DYLD_INFO, &lists),
    ];
    let slots = [form.base + 8, form.base + 16, 0].map(|slot| form.number(slot));
    let slots = bytes(&slots.concat());
    let held = [(0x400, &*slots), (0x500, addresses), (0x600, &names)];
    form.file(&commands, &held)
}

/// The list that says that the first two slots have addresses.
const FIRST_TWO: &[u8] = b"\x11\x21\x00\x52";

#[test]
fn a_slot_is_as_wide_as_an_address() {
    for (form, language) in [(NARROW, "x86:LE:32:default"), (WIDE, "x86:LE:64:default")] {
        let data = listed(form, DATA.kind, FIRST_TWO);
        let program = Program::read(&data).unwrap();
        assert_eq!((program.language(), program.base()), (language, form.base));
        let slot = |index: u64| form.base + 0x400 + index * 4 * form.words as u64;
        let found = [0, 1, 2].map(|index| program.pointer_at(slot(index)));
        let address = |place| Some(Pointer::Address(form.base + place));
        let import = &program.imports()[0];
        assert_eq!((&*import.name, import.added), ("puts", 24));
        assert_eq!(
            found,
            [address(8), address(16), Some(Pointer::Import(import))]
        );
    }
}

#[test]
fn the_system_calls_what_its_lists_have() {
    let offsets = Part {
        kind: macho::S_INIT_FUNC_OFFSETS.into(),
        ..DATA
    };
    let segments = [WIDE.segment(CODE), WIDE.segment(offsets)];
    let ways = bytes(&[8, 16].repeat(4));
    for data in [
        listed(WIDE, macho::S_MOD_INIT_FUNC_POINTERS.into(), FIRST_TWO),
        listed(WIDE, macho::S_MOD_TERM_FUNC_POINTERS.into(), FIRST_TWO),
        WIDE.file(&segments, &[(0x400, &ways)]),
    ] {
        let program = Program::read(&data).unwrap();
        let start = |place| Start::at(WIDE.base + place, Sources::STARTER);
        assert_eq!(program.functions(), [start(8), start(16)]);
    }
}

/// The command for a table that has so many entries at a place, each for a
/// slot or a stub.
fn indirect(place: u32, count: u32) -> Vec<u32> {
    let mut numbers = [0; 18];
    numbers[12..14].copy_from_slice(&[place, count]);
    command(macho::LC_DYSYMTAB, &numbers)
}

#[test]
fn a_slot_for_a_name_that_the_program_has_itself_is_no_import() {
    let kind = macho::S_NON_LAZY_SYMBOL_POINTERS.into();
    let commands = [
        WIDE.segment(CODE),
        WIDE.segment(Part { kind, ..DATA }),
        command(macho::LC_SYMTAB, &[0x500, 2, 0x520, 11]),
        indirect(0x600, 4),
        command(macho::LC_DYLD_INFO, &[&[0x700, 4][..], &[0; 8]].concat()),
    ];
    // The first one is in a section of the program, and the second in none.
    let symbols = bytes(&[1, 0x010f, 8, 1, 6, 0x0001, 0, 0]);
    let entries = bytes(&[0, 1, macho::INDIRECT_SYMBOL_LOCAL.0, 7]);
    let held: [(usize, &[u8]); 5] = [
        (0x400, &(WIDE.base + 8).to_le_bytes()),
        (0x500, &symbols),
        (0x520, b"\0_own\0_get\0"),
        (0x600, &entries),
        (0x700, b"\x11\x21\x00\x51"),
    ];
    let data = WIDE.file(&commands, &held);
    let program = Program::read(&data).unwrap();
    let [import] = program.imports() else {
        panic!("one import: {:?}", program.imports());
    };
    assert_eq!((&*import.name, import.slot), ("get", WIDE.base + 0x408));
    let first = program.pointer_at(WIDE.base + 0x400);
    assert_eq!(first, Some(Pointer::Address(WIDE.base + 8)));
}

#[test]
fn a_table_that_many_sections_have_is_refused() {
    for kind in [macho::S_SYMBOL_STUBS, macho::S_INIT_FUNC_OFFSETS] {
        let part = Part {
            size: 0x100,
            kind: kind.into(),
            stub: 1,
            ..CODE
        };
        let commands = [vec![WIDE.segment(part); 12], vec![indirect(0, 0x100)]].concat();
        let error = Program::read(&WIDE.file(&commands, &[])).unwrap_err();
        let overlap = "its tables lie over one another";
        assert_eq!(error, Unreadable::Damaged(overlap.into()));
    }
}

/// A program that says one long name so many times: for its symbols, for the
/// slots that a table has, and for those that a list has.
fn repeating([symbols, slots, listed]: [usize; 3]) -> Vec<u8> {
    let name = &[b'a'; 5000][..];
    let names = [b"\0", name, b"\0"].concat();
    let list = [b"\x11\x40", name, b"\0\x51\x72\0", &vec![0x90; listed]].concat();
    let size = |count: usize| 8 * count as u32;
    let in_table = Part {
        kind: macho::S_NON_LAZY_SYMBOL_POINTERS.into(),
        size: size(slots),
        ..DATA
    };
    let in_list = Part {
        place: 0x2000,
        size: size(listed),
        ..DATA
    };
    let place = [0, 0, 0x6400, list.len() as u32];
    let commands = [
        WIDE.segment(CODE),
        WIDE.segment(in_table),
        WIDE.segment(in_list),
        command(macho::LC_SYMTAB, &[0x4400, symbols as u32, 0x3000, 5002]),
        indirect(0x5d00, slots as u32),
        command(macho::LC_DYLD_INFO, &[&place[..], &[0; 6]].concat()),
    ];
    // Another program has what each of the symbols names.
    let symbols = bytes(&[1, 1, 0, 0].repeat(symbols));
    let held = [(0x3000, &names[..]), (0x4400, &symbols), (0x6400, &list)];
    WIDE.file(&commands, &held)
}

#[test]
fn a_long_name_that_is_said_again_and_again_is_refused() {
    let name = "a".repeat(5000);
    let slots = |count| [vec![1 << 63 | 2 << 51; count], vec![1 << 63]].concat();
    let files = |count| {
        [
            repeating([count, 1, 1]),
            repeating([1, count, 1]),
            repeating([1, 1, count]),
            chained(6, &slots(count), &name, 1),
            chained(6, &slots(1), &name, count as u32),
        ]
    };
    for file in files(8) {
        let program = Program::read(&file).unwrap();
        assert_eq!(program.imports()[0].name.len(), 5000);
    }
    for (what, file) in files(400).iter().enumerate() {
        let again = "it says the same again and again";
        let error = Program::read(file).unwrap_err();
        assert_eq!(error, Unreadable::Damaged(again.into()), "{what}");
    }
}

#[test]
fn a_list_that_leaves_its_segment_or_never_ends_is_refused() {
    let outside = b"\x11\x21\x20\x51".to_vec();
    // It goes back to the same slot 2^64 - 1 times.
    let endless = [
        &b"\x11\x21\x00\x80"[..],
        &[0xff; 9],
        b"\x01\xfc",
        &[0xff; 8],
        b"\x01",
    ];
    for (list, error) in [
        (outside, "a pointer is outside of its segment"),
        (endless.concat(), "its tables lie over one another"),
    ] {
        let error = Unreadable::Damaged(error.into());
        assert_eq!(
            Program::read(&listed(NARROW, DATA.kind, &list)).unwrap_err(),
            error
        );
    }
}

/// A program with one symbol of a kind, which is in a section of a kind.
fn named(symbol: u32, kind: SectionFlags) -> Vec<u8> {
    let empty = Part {
        place: 0x9000,
        size: 0,
        ..DATA
    };
    let commands = [
        WIDE.segment(Part { kind, ..CODE }),
        WIDE.segment(empty),
        command(macho::LC_SYMTAB, &[0x500, 1, 0x510, 9]),
    ];
    let symbol = bytes(&[1, symbol, 4, 1]);
    WIDE.file(&commands, &[(0x500, &symbol), (0x510, b"\0__table\0")])
}

#[test]
fn a_name_is_that_of_a_function_where_instructions_are() {
    let code = macho::S_ATTR_SOME_INSTRUCTIONS;
    for (symbol, kind, name, functions) in [
        (0x010f, CODE.kind, Some("_table"), 0),
        (0x010f, code, Some("_table"), 1),
        // One for a debugger, one that another program has, and a mere number.
        (0x012e, code, None, 0),
        (0x0101, code, None, 0),
        (0x0103, code, None, 0),
    ] {
        let data = named(symbol, kind);
        let program = Program::read(&data).unwrap();
        assert_eq!(program.name_at(WIDE.base + 4), name);
        assert_eq!(program.functions().len(), functions);
        assert_eq!(program.segments().len(), 1, "one has no memory");
    }
}

#[test]
fn others_may_ask_for_a_name_that_is_outside_and_not_private() {
    for (symbol, is_given) in [(0x010f, true), (0x011f, false), (0x010e, false)] {
        let data = named(symbol, macho::S_ATTR_PURE_INSTRUCTIONS);
        let start = Program::read(&data).unwrap().functions()[0];
        assert_eq!(start.said_by.has(Sources::EXPORT), is_given);
        assert!(start.said_by.has(Sources::SYMBOL));
    }
}

/// The list of what a program gives to others: the beginning that all names
/// share, and then the rest of each name with what is said of it.
fn given(beginning: &str, exports: &[(&str, &[u8])]) -> Vec<u8> {
    let number = |value: usize| [value as u8 | 0x80, (value >> 7) as u8];
    let first = beginning.len() + 5;
    let mut list = [&[0, 1], beginning.as_bytes(), &[0], &number(first)].concat();
    list.extend([0, exports.len() as u8]);
    let ways = exports.iter().map(|(name, _)| name.len() + 3);
    let (mut place, mut ends) = (list.len() + ways.sum::<usize>(), Vec::new());
    for (name, said) in exports {
        list.extend([name.as_bytes(), &[0], &number(place)].concat());
        let end = [&[said.len() as u8], *said, &[0]].concat();
        place += end.len();
        ends.extend(end);
    }
    [list, ends].concat()
}

/// A program whose loader finds that list in the older or the newer way.
fn giving(list: &[u8], is_older: bool) -> Program<'static> {
    let place = [0x500, list.len() as u32];
    let command = if is_older {
        command(macho::LC_DYLD_INFO_ONLY, &[&[0; 8], &place[..]].concat())
    } else {
        command(macho::LC_DYLD_EXPORTS_TRIE, &place)
    };
    let kind = macho::S_ATTR_PURE_INSTRUCTIONS;
    let commands = [
        WIDE.segment(Part { kind, ..CODE }),
        WIDE.segment(DATA),
        command,
    ];
    let data = WIDE.file(&commands, &[(0x500, list)]);
    Program::read(data.leak()).unwrap()
}

#[test]
fn others_may_ask_for_what_is_in_the_list_of_the_loader() {
    let exports: [(&str, &[u8]); 5] = [
        ("run", &[0, 4]),
        ("table", &[0, 0x80, 8]),
        // A mere number, and what yet another program has.
        ("none", &[2, 5]),
        ("other", &[8, 1, b'x', 0]),
        // A stub, and the function that chooses where it goes.
        ("best", &[0x10, 8, 12]),
    ];
    let start = |place, said_by| Start::at(WIDE.base + place, said_by);
    let wanted = [
        start(4, Sources::EXPORT),
        start(8, Sources::EXPORT),
        start(12, Sources::STARTER),
    ];
    for is_older in [false, true] {
        let program = giving(&given("_", &exports), is_older);
        assert_eq!(program.functions(), wanted);
        let names = program.names().map(|(at, name)| (at - WIDE.base, name));
        let names: Vec<_> = names.collect();
        assert_eq!(names, [(4, "run"), (8, "best"), (0x400, "table")]);
    }
}

#[test]
fn a_list_for_others_that_is_broken_is_read_as_far_as_it_goes() {
    let exports: [(&str, &[u8]); 2] = [("a", &[0, 4]), ("b", &[0, 5])];
    let mut list = given("_", &exports);
    *list.iter_mut().rev().nth(2).unwrap() = 0x40;
    assert_eq!(giving(&list, false).functions().len(), 1);
    // Names that share a beginning which is nearly as long as the file.
    let places: Vec<[u8; 2]> = (0..30).map(|place| [0, place]).collect();
    let exports: Vec<_> = places.iter().map(|said| ("a", &said[..])).collect();
    let functions = |long| {
        let list = given(&"a".repeat(long), &exports);
        giving(&list, false).functions().len()
    };
    assert_eq!([8, 8000].map(functions), [30, 1]);
}

#[test]
fn a_name_that_no_zero_ends_is_none() {
    let mut data = named(0x010f, macho::S_ATTR_SOME_INSTRUCTIONS);
    *data.last_mut().unwrap() = b'!';
    let program = Program::read(&data).unwrap();
    assert_eq!(program.name_at(WIDE.base + 4), None);
    assert_eq!(program.functions(), []);
}

#[test]
fn the_list_of_functions_has_the_way_from_each_to_the_next() {
    let list = b"\x04\x80\x01\x00\x02";
    let commands = [
        WIDE.segment(CODE),
        command(macho::LC_FUNCTION_STARTS, &[0x500, list.len() as u32]),
    ];
    let data = WIDE.file(&commands, &[(0x500, list)]);
    let program = Program::read(&data).unwrap();
    let start = |place| Start::at(WIDE.base + place, Sources::LIST);
    assert_eq!(program.functions(), [start(4), start(0x84)]);
}

fn of_corpus(name: &str) -> Vec<u8> {
    let corpus = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/corpus/");
    std::fs::read(corpus.to_owned() + name).unwrap()
}

/// A file with a program for each of some processors. In the wide form each
/// number of a place has 64 bits.
fn universal(wide: bool, programs: &[(CpuType, &[u8])]) -> Vec<u8> {
    let number = |value: usize| [&[0][..usize::from(wide)], &[value as u32]].concat();
    let magic = if wide {
        macho::FAT_MAGIC_64
    } else {
        macho::FAT_MAGIC
    };
    let (mut head, mut body) = (vec![magic, programs.len() as u32], Vec::new());
    for (cpu, program) in programs {
        let place = number(0x1000 + body.len());
        head.extend([vec![cpu.0, 0], place, number(program.len()), number(0)].concat());
        body.extend_from_slice(program);
    }
    let mut file: Vec<u8> = head.iter().flat_map(|n| n.to_be_bytes()).collect();
    file.resize(0x1000, 0);
    [file, body].concat()
}

/// Whether a file with those programs is read as the one of them.
fn is_read_as(programs: &[(CpuType, &[u8])], one: &[u8]) -> bool {
    let one = Program::read(one).unwrap();
    [false, true].into_iter().all(|wide| {
        let data = universal(wide, programs);
        let program = Program::read(&data).unwrap();
        program.language() == one.language()
            && program.functions() == one.functions()
            && program.segments() == one.segments()
    })
}

#[test]
fn of_several_programs_in_a_file_the_one_for_x86_64_is_read() {
    let first = of_corpus("macho-arm64/basic.O1");
    let second = of_corpus("macho-x86_64/basic.O1");
    let arm = (macho::CPU_TYPE_ARM64, &*first);
    let intel = (macho::CPU_TYPE_X86_64, &*second);
    let other = (macho::CPU_TYPE_POWERPC, &*second);
    assert!(is_read_as(&[arm, intel], &second));
    assert!(is_read_as(&[other, arm], &first));
    let unknown = Program::read(&universal(false, &[other])).unwrap_err();
    assert_eq!(unknown, Unreadable::Format);
}

#[test]
fn a_class_of_java_is_no_program() {
    let class = [0xcafe_babe_u32, 52].map(u32::to_be_bytes).concat();
    let class = [class, vec![0; 64]].concat();
    assert_eq!(Program::read(&class).unwrap_err(), Unreadable::Format);
}

#[test]
fn the_processor_of_an_old_mac_is_not_known() {
    let mut data = vec![0; 28];
    data[..8].copy_from_slice(&[0xfeed_face_u32, 18].map(u32::to_be_bytes).concat());
    assert_eq!(Program::read(&data).unwrap_err(), Unreadable::Processor(18));
}
