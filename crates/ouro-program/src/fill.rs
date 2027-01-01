//! How the reader of a format fills a program, and how that is put in order.

use std::borrow::Cow;
use std::hash::{DefaultHasher, Hash, Hasher};

use object::read::StringTable;
use object::{Endian, Endianness};

use crate::{Format, Program, Segment, Sources, Start, Unreadable};

/// How much of a name is read at most. One that goes on for longer is damage.
const LONGEST: usize = 0x1_0000;

/// A name as text, as far as it is text.
pub(crate) fn text(name: &[u8]) -> &str {
    name.utf8_chunks().next().map_or("", |chunk| chunk.valid())
}

/// The name at the front of some bytes. A zero ends it.
pub(crate) fn name_in(bytes: &[u8]) -> &[u8] {
    let bytes = &bytes[..bytes.len().min(LONGEST)];
    bytes.split(|byte| *byte == 0).next().unwrap_or_default()
}

/// How many bytes a name has at most. Of the 1,588,000 in Chromium, LLVM and
/// the compiler of Rust the longest has 2,914.
const LONGEST_NAME: usize = 4096;

/// Cut a name that is longer than those of real programs. The C has a name at
/// each place where somebody uses what has it, so a small file with a long one
/// could ask for more C than anybody has room for. A number at the end stands
/// for the whole name: two that only differ behind the cut stay two.
fn cut(name: &mut Cow<'_, str>) {
    if name.len() > LONGEST_NAME {
        let mut sum = DefaultHasher::new();
        name.hash(&mut sum);
        let sum = format!("_{:016x}", sum.finish());
        let kept = name.floor_char_boundary(LONGEST_NAME - sum.len());
        *name = (name[..kept].to_owned() + &sum).into();
    }
}

/// The number that some bytes are. None of them are zero.
pub(crate) fn number(bytes: &[u8], endian: Endianness) -> u64 {
    let join = |number, byte: &u8| (number << 8) | u64::from(*byte);
    if endian.is_big_endian() {
        bytes.iter().fold(0, join)
    } else {
        bytes.iter().rev().fold(0, join)
    }
}

/// The names that stand in a row, without the last one if it has no end: each
/// who asked for that would look for its end up to the end of the row.
pub(crate) fn names_of(row: &[u8]) -> StringTable<'_> {
    StringTable::new(ended(row))
}

fn ended(row: &[u8]) -> &[u8] {
    let last = row.iter().rposition(|byte| *byte == 0);
    &row[..last.map_or(0, |last| last + 1)]
}

/// How much of a file may still be read.
pub(crate) struct Unread {
    /// No byte of a file is in two tables. One that says otherwise could have
    /// the same table read a thousand times, so it is refused.
    in_tables: usize,
    /// Two symbols can have one name, and two slots can wait for the same
    /// function. But a small file that says one long name for all it has would
    /// be as much work as a very large one, so this has an end as well.
    shared: usize,
}

/// How many times each byte of a file may be read where several can ask for
/// it. Of 3,000 programs none needed more than two.
const AGAIN: usize = 16;

impl Unread {
    pub(crate) const fn of(file: &[u8]) -> Self {
        Self {
            in_tables: file.len(),
            shared: file.len().saturating_mul(AGAIN),
        }
    }

    /// Read a table.
    pub(crate) fn take(&mut self, bytes: usize) -> Result<(), Unreadable> {
        let overlap = || Unreadable::Damaged("its tables lie over one another".into());
        self.in_tables = self.in_tables.checked_sub(bytes).ok_or_else(overlap)?;
        Ok(())
    }

    /// Read what others may ask for as well, such as a name.
    pub(crate) fn share(&mut self, bytes: usize) -> Result<(), Unreadable> {
        let again = || Unreadable::Damaged("it says the same again and again".into());
        self.shared = self.shared.checked_sub(bytes).ok_or_else(again)?;
        Ok(())
    }

    /// Read a name.
    pub(crate) fn name<'data>(&mut self, name: &'data [u8]) -> Result<&'data [u8], Unreadable> {
        self.share(name.len())?;
        Ok(name)
    }
}

/// Put a list in the order of its keys, and keep the last one of each key.
fn keep_last<T>(list: &mut Vec<T>, key: impl Fn(&T) -> u64) {
    list.sort_by_key(&key);
    list.dedup_by(|later, first| {
        let same = key(later) == key(first);
        if same {
            std::mem::swap(later, first);
        }
        same
    });
}

impl<'data> Program<'data> {
    pub(crate) const fn new(format: Format, language: &'static str) -> Self {
        Self {
            format,
            size: 0,
            language,
            base: 0,
            entry: None,
            segments: Vec::new(),
            starts: Vec::new(),
            parts: Vec::new(),
            names: Vec::new(),
            sizes: Vec::new(),
            source_files: Vec::new(),
            origins: Vec::new(),
            pointers: Vec::new(),
            chosen: Vec::new(),
            relays: Vec::new(),
            imports: Vec::new(),
            copies: Vec::new(),
            unwind: None,
        }
    }

    /// Give the program its memory. Two segments can have the same bytes.
    pub(crate) fn set_segments(
        &mut self,
        mut segments: Vec<Segment<'data>>,
        unread: &mut Unread,
    ) -> Result<(), Unreadable> {
        for segment in &mut segments {
            unread.share(segment.bytes.len() + segment.name.len())?;
            // No address is past the last one.
            segment.size = segment.size.min(u64::MAX - segment.start);
        }
        segments.sort_by_key(|segment| segment.start);
        self.segments = segments;
        Ok(())
    }

    pub(crate) fn set_entry(&mut self, entry: u64) {
        self.entry = Some(entry);
        self.starts.push(Start::at(entry, Sources::ENTRY));
    }

    /// Call an address by a name, if it has none yet.
    pub(crate) fn add_name(&mut self, address: u64, name: impl Into<Cow<'data, str>>) {
        let name = name.into();
        if !name.is_empty() {
            self.names.push((address, name));
        }
    }

    /// Put the pointers and the imports in order. The loader goes through the
    /// file from front to back, so of two for one address the last one stays.
    pub(crate) fn settle_pointers(&mut self) {
        keep_last(&mut self.pointers, |pointer| pointer.0);
        keep_last(&mut self.chosen, |chosen| chosen.0);
        keep_last(&mut self.imports, |import| import.slot);
    }

    /// Put the names and the starts in order.
    pub(crate) fn settle(&mut self) {
        let names = self.names.iter_mut().map(|name| &mut name.1);
        let imports = self.imports.iter_mut().map(|import| &mut import.name);
        names.chain(imports).for_each(cut);
        self.names.sort_by_key(|name| name.0);
        self.names.dedup_by_key(|name| name.0);
        self.copies.sort_unstable();
        self.relays.sort_unstable();
        // Of two for one address the longer one counts.
        keep_last(&mut self.sizes, |size| size.0);
        self.settle_starts();
        // The table that tells how to leave functions says of the first stub that
        // it is one, for all of them.
        let is_relay = |start: &Start| {
            start.said_by == Sources::UNWIND && self.behind(start.address).is_some()
        };
        let starts = self.starts.iter().filter(|start| !is_relay(start));
        (self.parts, self.starts) = starts.copied().partition(Start::is_part);
        for start in &mut self.starts {
            start.said_by = start.said_by.without(Sources::PART);
        }
    }

    fn settle_starts(&mut self) {
        for start in &mut self.starts {
            // What ends before it begins does not say where it ends.
            start.end = start.end.filter(|end| *end > start.address);
        }
        self.starts.sort_by_key(|start| start.address);
        self.starts.dedup_by(|later, first| {
            let same = later.address == first.address;
            if same {
                first.said_by = first.said_by.with(later.said_by);
                // The table that tells how to leave functions has one entry
                // for all stubs together, so the nearer end is the right one.
                first.end = [first.end, later.end].into_iter().flatten().min();
            }
            same
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Import, Pointer};

    fn program() -> Program<'static> {
        Program::new(Format::Elf, "x86:LE:64:default")
    }

    #[test]
    fn a_name_that_no_zero_ends_is_not_in_the_row() {
        assert_eq!(ended(b"\0one\0two"), b"\0one\0");
        assert_eq!(ended(b"one"), b"");
        let found = [1, 2, 5].map(|at| names_of(b"\0one\0two").get(at));
        assert_eq!(found, [Ok(&b"one"[..]), Ok(&b"ne"[..]), Err(())]);
    }

    #[test]
    fn the_first_name_and_the_last_pointer_of_an_address_count() {
        let mut program = program();
        for name in ["", "first", "second"] {
            program.add_name(8, name);
        }
        program.pointers = vec![(9, 1), (8, 1), (8, 2)];
        program.imports = ["old", "new"]
            .map(|name| Import {
                slot: 4,
                name: name.into(),
                added: 0,
                library: None,
            })
            .into();
        program.settle_pointers();
        program.settle();
        assert_eq!(program.name_at(8), Some("first"));
        assert_eq!(program.pointers(), [(8, 2), (9, 1)]);
        assert_eq!(program.pointer_at(8), Some(Pointer::Address(2)));
        assert_eq!(program.pointer_at(7), None);
        let import = &program.imports()[0];
        assert_eq!((program.imports().len(), &*import.name), (1, "new"));
        assert_eq!(program.pointer_at(4), Some(Pointer::Import(import)));
    }

    #[test]
    fn no_name_is_longer_than_real_ones() {
        let mut program = program();
        let long = |end: char| Cow::Owned("\u{e9}".repeat(LONGEST_NAME) + &end.to_string());
        program.names = vec![(8, long('1')), (16, long('2')), (24, long('1'))];
        program.add_name(32, "a".repeat(LONGEST_NAME));
        program.imports.push(Import {
            slot: 4,
            name: long('1'),
            added: 0,
            library: None,
        });
        program.settle();
        let names = [8, 16, 24, 32].map(|at| program.name_at(at).unwrap());
        assert_eq!(names.map(str::len), [4095, 4095, 4095, LONGEST_NAME]);
        assert_eq!((names[2], &*program.imports[0].name), (names[0], names[0]));
        assert_ne!(names[1], names[0]);
        assert!(names[0].starts_with("\u{e9}\u{e9}") && names[3].ends_with("aa"));
    }

    #[test]
    fn a_start_has_all_who_say_so_and_the_nearest_end() {
        let mut program = program();
        let until = |end, said_by| Start {
            end,
            ..Start::at(8, said_by)
        };
        program.starts = vec![
            until(Some(64), Sources::UNWIND),
            until(None, Sources::ENTRY),
            until(Some(16), Sources::STUB),
        ];
        program.settle();
        let said_by = Sources::UNWIND.with(Sources::ENTRY).with(Sources::STUB);
        assert_eq!(program.functions(), [until(Some(16), said_by)]);
        assert!(!said_by.has(Sources::SYMBOL));
    }

    #[test]
    fn a_stub_for_a_function_of_the_program_is_none_unless_another_says_so() {
        let mut program = program();
        program.relays = vec![(16, 32), (8, 32)];
        program.starts = [8, 16, 24].map(|at| Start::at(at, Sources::UNWIND)).into();
        program.starts.push(Start::at(16, Sources::SYMBOL));
        program.settle();
        let starts = program.functions().iter().map(|start| start.address);
        assert_eq!(starts.collect::<Vec<_>>(), [16, 24]);
        let behind = [8, 16, 24].map(|stub| program.behind(stub));
        assert_eq!(behind, [Some(32), Some(32), None]);
    }

    #[test]
    fn nothing_ends_before_it_begins() {
        let mut program = program();
        let until = |end| Start {
            end: Some(end),
            ..Start::at(8, Sources::SYMBOL)
        };
        program.starts = vec![until(16), until(4), until(8)];
        program.settle();
        assert_eq!(program.functions(), [until(16)]);
        let segment = Segment {
            name: ".bss".into(),
            start: u64::MAX - 7,
            size: 16,
            bytes: &[],
            readable: true,
            writable: true,
            sealed: false,
            executable: false,
        };
        let mut unread = Unread::of(&[0; 4]);
        program.set_segments(vec![segment], &mut unread).unwrap();
        assert_eq!(program.segments()[0].size, 7);
    }

    #[test]
    fn a_part_of_a_function_is_none_unless_another_says_so() {
        let mut program = program();
        program.starts = [8, 16, 24].map(|at| Start::at(at, Sources::UNWIND)).into();
        let named = [16, 8, 32].map(|at| Start::at(at, Sources::PART));
        program.starts.extend(named);
        program.starts.push(Start::at(16, Sources::SYMBOL));
        program.settle();
        let all = [program.functions(), program.parts()];
        let all = all.map(|starts| starts.iter().map(|s| s.address).collect::<Vec<_>>());
        assert_eq!(all, [[16, 24], [8, 32]]);
    }
}
