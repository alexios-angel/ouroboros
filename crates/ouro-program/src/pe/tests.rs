//! Changed copies of programs, for what no program of the test corpus has.

use object::LittleEndian as LE;
use object::pe::{self, ImageNtHeaders32, ImageNtHeaders64};
use object::read::pe::{ImageNtHeaders, PeFile};

use crate::{Pointer, Program, Sources, Unreadable};

const WIDE: &str = "pe-x86_64/basic.O1.exe";
const NARROW: &str = "emu-pe-i386/win32.O1.exe";

fn bytes_of(name: &str) -> Vec<u8> {
    let corpus = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/corpus/");
    std::fs::read(corpus.to_owned() + name).unwrap()
}

/// Where a file has the list of what it takes from each library, and where it
/// has the first slot of the first library.
fn lists<Pe: ImageNtHeaders>(data: &[u8]) -> (usize, usize) {
    let file = PeFile::<Pe>::parse(data).unwrap();
    let at = |place| file.section_table().pe_file_range_at(place).unwrap().0 as usize;
    let table = file.data_directory(pe::IMAGE_DIRECTORY_ENTRY_IMPORT);
    let table = at(table.unwrap().virtual_address.get(LE));
    let slots = data[table + 16..].first_chunk().unwrap();
    (table, at(u32::from_le_bytes(*slots)))
}

/// A program that asks for the first thing of its first library in this way.
/// There is no second list for that library: the names are in the slots.
fn asking<Pe: ImageNtHeaders>(name: &str, first: &[u8]) -> Program<'static> {
    let mut data = bytes_of(name);
    let (table, slot) = lists::<Pe>(&data);
    data[table..table + 4].fill(0);
    data[slot..slot + first.len()].copy_from_slice(first);
    Program::read(data.leak()).unwrap()
}

#[test]
fn what_is_asked_for_by_number_is_called_by_it() {
    let wide = (1_u64 << 63 | 7).to_le_bytes();
    let narrow = (1_u32 << 31 | 7).to_le_bytes();
    for (name, program) in [
        (WIDE, asking::<ImageNtHeaders64>(WIDE, &wide)),
        (NARROW, asking::<ImageNtHeaders32>(NARROW, &narrow)),
    ] {
        let whole = bytes_of(name);
        let before = Program::read(&whole).unwrap();
        assert_eq!(program.imports()[0].name, "KERNEL32.dll_Ordinal_7");
        assert_eq!(program.imports()[1..], before.imports()[1..]);
    }
}

#[test]
fn lists_that_lie_over_one_another_are_refused() {
    let mut data = bytes_of(WIDE);
    let (table, _) = lists::<ImageNtHeaders64>(&data);
    // Every library is now said to have its list where the code is.
    let (libraries, _) = data[table..].as_chunks_mut::<20>();
    let whole = |library: &&mut [u8; 20]| library[12..16] != [0; 4];
    for library in libraries.iter_mut().take_while(whole) {
        library[..4].copy_from_slice(&0x1000_u32.to_le_bytes());
    }
    assert_eq!(
        Program::read(&data).unwrap_err(),
        Unreadable::Damaged("its tables lie over one another".into())
    );
}

#[test]
fn a_section_that_leaves_out_its_size_has_that_of_the_file() {
    let mut data = bytes_of(WIDE);
    let name = b".text\0\0\0";
    let heading = data.windows(8).position(|bytes| bytes == name).unwrap();
    data[heading + 8..heading + 12].fill(0);
    let held = u32::from_le_bytes(*data[heading + 16..].first_chunk().unwrap());
    let program = Program::read(&data).unwrap();
    let text = &program.segments()[0];
    assert_eq!((&*text.name, text.size), (".text", held.into()));
}

/// Where the library below is put.
const BASE: u64 = 0x2_81c3_0000;

/// A small library that has every table, with some of its numbers changed. Each
/// is said by its place in memory, where the header of the file is as well.
fn changed(numbers: &[(u32, u32)]) -> Program<'static> {
    let mut data = bytes_of("emu-pe-x86_64/ordwin.O1.dll");
    let whole = data.clone();
    let file = PeFile::<ImageNtHeaders64>::parse(&*whole).unwrap();
    for (place, number) in numbers {
        let held = file.section_table().pe_file_range_at(*place);
        let at = held.map_or(*place, |(at, _)| at) as usize;
        data[at..at + 4].copy_from_slice(&number.to_le_bytes());
    }
    Program::read(data.leak()).unwrap()
}

/// Where the small library has 36 kB for a debugger, in the file and in memory.
/// Below they are a list and a name of 5,000 letters, with how long all names
/// are before it, as behind a list of 900 symbols.
const HELD: usize = 0x3600;
const LIST: u32 = 0xd000;
const NAME: u32 = 900 * 18 + 4;

/// The small library with so many entries in that list, and with some numbers
/// of the file changed.
fn listing(entry: &[u8], count: usize, numbers: &[(usize, u32)]) -> Vec<u8> {
    let mut data = bytes_of("emu-pe-x86_64/ordwin.O1.dll");
    let held = &mut data[HELD..HELD + 0x8c00];
    held.fill(0);
    held[..count * entry.len()].copy_from_slice(&entry.repeat(count));
    let name = NAME as usize;
    held[name - 4..name].copy_from_slice(&0x4000_u32.to_le_bytes());
    held[name..name + 5000].fill(b'a');
    for (at, number) in numbers {
        data[*at..at + 4].copy_from_slice(&number.to_le_bytes());
    }
    data
}

fn bytes(numbers: &[u32]) -> Vec<u8> {
    numbers.iter().flat_map(|n| n.to_le_bytes()).collect()
}

#[test]
fn a_long_name_that_is_said_again_and_again_is_refused() {
    let name = LIST + NAME;
    let given = [(0x2618, 0xffff), (0x2620, LIST), (0x2624, LIST)];
    let symbol = [bytes(&[0, 4, 0, 0]), vec![0; 2]].concat();
    // An entry of each list, and where the file says where the list is.
    for (entry, numbers) in [
        // What is taken from a library, and libraries that have nothing.
        (bytes(&[name - 2, 0]), &[(0x2800, LIST)][..]),
        (bytes(&[name + 5000, 0, 0, name, 1]), &[(0x110, LIST)]),
        // What is given to others, and symbols.
        (bytes(&[name]), &given),
        (symbol, &[(0x8c, HELD as u32), (0x90, 900)]),
    ] {
        assert!(Program::read(&listing(&entry, 20, numbers)).is_ok());
        let error = Program::read(&listing(&entry, 800, numbers)).unwrap_err();
        let again = "it says the same again and again";
        assert_eq!(error, Unreadable::Damaged(again.into()), "{numbers:x?}");
    }
}

/// How many functions are said to start by one of the sources.
fn said_by(program: &Program<'_>, source: Sources) -> usize {
    let starts = program.functions().iter();
    starts.filter(|start| start.said_by.has(source)).count()
}

#[test]
fn the_libraries_end_at_the_first_without_a_name_or_slots() {
    assert_eq!(changed(&[]).imports().len(), 23);
    for part_of_the_second in [0x9020, 0x9024] {
        let program = changed(&[(part_of_the_second, 0)]);
        assert_eq!(program.imports().len(), 9);
    }
}

#[test]
fn only_whole_addresses_up_to_the_end_of_the_table_are_corrected() {
    let addresses = |program: Program<'static>| {
        [0x3010, 0x3050, 0x4000].map(|place| program.pointer_at(BASE + place).is_some())
    };
    assert_eq!(addresses(changed(&[])), [true, true, true]);
    let filler = (0xb008, 0x0050_a010);
    assert_eq!(addresses(changed(&[filler])), [true, false, true]);
    let size = (0x134, 12);
    assert_eq!(addresses(changed(&[size])), [true, true, false]);
}

#[test]
fn a_number_that_nothing_has_is_no_name() {
    let (given, others_name) = (0x8028, 0x802c);
    assert_eq!(changed(&[]).name_at(BASE + 0x1330), Some("ordinal_3"));
    assert_eq!(changed(&[(given, 0)]).name_at(BASE), None);
    let elsewhere = changed(&[(given, others_name)]);
    assert_eq!(elsewhere.name_at(BASE + u64::from(others_name)), None);
}

#[test]
fn as_much_is_given_to_others_as_the_table_says() {
    let (functions, names_of) = (0x8014, 0x8024);
    let none = changed(&[(functions, 0)]);
    assert_eq!(none.name_at(BASE + 0x1330), Some("counted"));
    // The first name would be for the first function, but there are no names.
    let unnamed = changed(&[(names_of, 0x8018)]);
    assert_eq!(unnamed.name_at(BASE + 0x1330), Some("ordinal_3"));
}

#[test]
fn what_is_given_to_others_is_a_function_if_it_is_code() {
    let program = changed(&[(0x8028, 0x3004)]);
    assert_eq!(program.name_at(BASE + 0x3004), Some("ordinal_3"));
    let starts = program.functions();
    assert!(starts.iter().all(|start| start.address != BASE + 0x3004));
    let given = |program| said_by(&program, Sources::EXPORT);
    assert_eq!([given(changed(&[])), given(program)], [1, 0]);
}

#[test]
fn the_system_starts_what_is_in_memory_up_to_the_end_of_the_list() {
    assert_eq!(said_by(&changed(&[]), Sources::STARTER), 2);
    let outside = changed(&[(0x45b0, 0x9000_0000)]);
    assert_eq!(said_by(&outside, Sources::STARTER), 1);
    let ended = changed(&[(0x45b0, 0), (0x45b4, 0)]);
    assert_eq!(said_by(&ended, Sources::STARTER), 0);
}

#[test]
fn the_table_for_exceptions_is_read_as_far_as_it_is_known() {
    assert_eq!(said_by(&changed(&[]), Sources::UNWIND), 35);
    let size = (0x124, 24);
    assert_eq!(said_by(&changed(&[size]), Sources::UNWIND), 2);
    let machine = (0x84, 0x13_aa64);
    let other = changed(&[machine]);
    assert_eq!(other.language(), "AARCH64:LE:64:v8A");
    assert_eq!(said_by(&other, Sources::UNWIND), 0);
    assert_eq!(
        other.pointer_at(BASE + 0x3010),
        Some(Pointer::Address(BASE + 0x4580))
    );
}

#[test]
fn a_part_that_goes_on_from_a_function_is_none() {
    let how_to_leave_the_first = 0x6000;
    let goes_on = changed(&[(how_to_leave_the_first, 0x21)]);
    assert_eq!(said_by(&goes_on, Sources::UNWIND), 34);
}
