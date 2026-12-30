//! What the file of a program says of it: its memory, its names, what it
//! takes from other programs, and where its functions start.
//!
//! [`Program::read`] reads an ELF file. Nothing of the program is run. Every
//! address is one the program has in memory: a program that can be put
//! anywhere is put at [`Program::base`].
//!
//! Where a file says a thing twice, what it says first counts.

mod elf;
mod unwind;

use std::borrow::Cow;
use std::fmt;

use object::{Endianness, FileKind};

/// What a program file says of the program in it.
///
/// It is read once and never changes, so any number of threads can ask it at
/// the same time. An answer takes a search in a sorted table and no memory.
#[derive(Debug)]
pub struct Program<'data> {
    format: Format,
    language: &'static str,
    base: u64,
    entry: Option<u64>,
    segments: Vec<Segment<'data>>,
    starts: Vec<Start>,
    /// Where a function goes on that began somewhere else: no function starts
    /// there, whoever says so.
    parts: Vec<u64>,
    names: Vec<(u64, Cow<'data, str>)>,
    /// Each address the loader fills with an address of the program, and that.
    pointers: Vec<(u64, u64)>,
    imports: Vec<Import<'data>>,
}

/// Why a file cannot be read.
#[derive(Clone, PartialEq, Eq, Debug, thiserror::Error)]
pub enum Unreadable {
    /// It is not a program of a format known here.
    #[error("the file is not an ELF program")]
    Format,
    /// It is for a processor not known here, with this number in its format.
    #[error("the file is for a processor that is not known: number {0:#x} of its format")]
    Processor(u32),
    /// It says something that cannot be so.
    #[error("the file is damaged: {0}")]
    Damaged(String),
}

impl From<object::read::Error> for Unreadable {
    fn from(error: object::read::Error) -> Self {
        Self::Damaged(error.to_string())
    }
}

/// The format of a program file.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Format {
    /// Linux and most other systems like Unix.
    Elf,
}

/// A piece of memory that the file describes.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Segment<'data> {
    /// What the file calls it.
    pub name: Cow<'data, str>,
    /// Its first address.
    pub start: u64,
    /// How many bytes it has.
    pub size: u64,
    /// Its first bytes, as far as the file has them. The rest starts as zero.
    pub bytes: &'data [u8],
    /// Whether the program may read it.
    pub readable: bool,
    /// Whether the program may write to it.
    pub writable: bool,
    /// Whether the program may run it.
    pub executable: bool,
}

/// Where a function starts.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Start {
    /// Its first address.
    pub address: u64,
    /// The address after its last one, where the file tells.
    pub end: Option<u64>,
    /// Who says that a function starts there.
    pub said_by: Sources,
}

/// The parts of a file that say where a function starts. Several can say it of
/// the same function.
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Sources(u8);

impl Sources {
    /// The program starts there.
    pub const ENTRY: Self = Self(1);
    /// A symbol calls it a function.
    pub const SYMBOL: Self = Self(1 << 1);
    /// The table that tells how to leave each function while it runs.
    pub const UNWIND: Self = Self(1 << 2);
    /// It stands among the stubs that go on to other programs.
    pub const STUB: Self = Self(1 << 3);
    /// The system calls it when the program starts or ends.
    pub const STARTER: Self = Self(1 << 4);

    /// Whether any of the `others` is among them.
    #[must_use]
    pub const fn has(self, others: Self) -> bool {
        self.0 & others.0 != 0
    }

    /// These and the `others`.
    #[must_use]
    pub const fn with(self, others: Self) -> Self {
        Self(self.0 | others.0)
    }
}

impl fmt::Debug for Sources {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let names = [
            (Self::ENTRY, "ENTRY"),
            (Self::SYMBOL, "SYMBOL"),
            (Self::UNWIND, "UNWIND"),
            (Self::STUB, "STUB"),
            (Self::STARTER, "STARTER"),
        ];
        let said = names.iter().filter(|(source, _)| self.has(*source));
        let said: Vec<&str> = said.map(|(_, name)| *name).collect();
        f.write_str(&said.join(" | "))
    }
}

/// Something another program has, and where the loader puts its address.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Import<'data> {
    /// Where its address is put.
    pub slot: u64,
    /// Its name in the other program.
    pub name: Cow<'data, str>,
    /// The other program, where the file tells.
    pub library: Option<Cow<'data, str>>,
}

/// What the loader puts at an address.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Pointer<'a> {
    /// An address of the program.
    Address(u64),
    /// The address of something another program has.
    Import(&'a Import<'a>),
}

impl<'data> Program<'data> {
    /// Read a program out of the bytes of its file.
    ///
    /// # Errors
    ///
    /// [`Unreadable`], where the bytes are not a whole program of a known
    /// format and processor.
    pub fn read(data: &'data [u8]) -> Result<Self, Unreadable> {
        use object::elf::{FileHeader32, FileHeader64};
        let mut program = match FileKind::parse(data) {
            Ok(FileKind::Elf32) => elf::read::<FileHeader32<Endianness>>(data)?,
            Ok(FileKind::Elf64) => elf::read::<FileHeader64<Endianness>>(data)?,
            _ => return Err(Unreadable::Format),
        };
        program.settle();
        Ok(program)
    }

    /// The format of the file.
    #[must_use]
    pub const fn format(&self) -> Format {
        self.format
    }

    /// The processor's language, by the name its description has.
    #[must_use]
    pub const fn language(&self) -> &'static str {
        self.language
    }

    /// Where the program is put. The addresses of a file that names its own
    /// place are its own, and this is where that begins, or zero.
    #[must_use]
    pub const fn base(&self) -> u64 {
        self.base
    }

    /// Where the program starts.
    #[must_use]
    pub const fn entry(&self) -> Option<u64> {
        self.entry
    }

    /// The memory the file describes, the lowest first.
    #[must_use]
    pub fn segments(&self) -> &[Segment<'data>] {
        &self.segments
    }

    /// The segment an address is in.
    #[must_use]
    pub fn segment_at(&self, address: u64) -> Option<&Segment<'data>> {
        let after = self.segments.partition_point(|s| s.start <= address);
        let segment = &self.segments[after.checked_sub(1)?];
        (address - segment.start < segment.size).then_some(segment)
    }

    /// The bytes of the file from an address to the end of its segment. None
    /// where the file has nothing for it: what starts as zero is not in it.
    #[must_use]
    pub fn bytes_at(&self, address: u64) -> &'data [u8] {
        let Some(segment) = self.segment_at(address) else {
            return &[];
        };
        let within = (address - segment.start) as usize;
        segment.bytes.get(within..).unwrap_or_default()
    }

    /// What the loader puts at an address.
    #[must_use]
    pub fn pointer_at(&self, address: u64) -> Option<Pointer<'_>> {
        if let Ok(at) = self.imports.binary_search_by_key(&address, |i| i.slot) {
            return Some(Pointer::Import(&self.imports[at]));
        }
        let at = self.pointers.binary_search_by_key(&address, |p| p.0).ok()?;
        Some(Pointer::Address(self.pointers[at].1))
    }

    /// Where functions start, each address once and the lowest first.
    #[must_use]
    pub fn functions(&self) -> &[Start] {
        &self.starts
    }

    /// What the file calls an address. The place where the program starts has
    /// no name of its own.
    #[must_use]
    pub fn name_at(&self, address: u64) -> Option<&str> {
        let at = self.names.binary_search_by_key(&address, |n| n.0).ok()?;
        Some(&self.names[at].1)
    }

    /// What the program takes from others, in the order of the addresses it is
    /// put at.
    #[must_use]
    pub fn imports(&self) -> &[Import<'data>] {
        &self.imports
    }
}

/// How the readers of the formats fill a program.
impl<'data> Program<'data> {
    const fn new(format: Format, language: &'static str) -> Self {
        Self {
            format,
            language,
            base: 0,
            entry: None,
            segments: Vec::new(),
            starts: Vec::new(),
            parts: Vec::new(),
            names: Vec::new(),
            pointers: Vec::new(),
            imports: Vec::new(),
        }
    }

    fn set_segments(&mut self, mut segments: Vec<Segment<'data>>) {
        segments.sort_by_key(|segment| segment.start);
        self.segments = segments;
    }

    fn add_name(&mut self, address: u64, name: &'data [u8]) {
        // A name that begins with `$` is a mark the assembler left. It tells
        // what kind of bytes follow.
        if !name.is_empty() && name[0] != b'$' {
            self.names.push((address, String::from_utf8_lossy(name)));
        }
    }

    fn add_start(&mut self, address: u64, end: Option<u64>, said_by: Sources) {
        self.starts.push(Start {
            address,
            end,
            said_by,
        });
    }

    fn add_import(&mut self, slot: u64, name: &'data [u8]) {
        self.imports.push(Import {
            slot,
            name: String::from_utf8_lossy(name),
            library: None,
        });
    }

    /// Put the pointers and the imports in order. The loader goes through the
    /// file from front to back, so of two for one address the last one stays.
    fn settle_pointers(&mut self) {
        self.pointers.sort_by_key(|pointer| pointer.0);
        self.pointers.dedup_by(|later, first| {
            let same = later.0 == first.0;
            if same {
                first.1 = later.1;
            }
            same
        });
        self.imports.sort_by_key(|import| import.slot);
        self.imports.dedup_by(|later, first| {
            let same = later.slot == first.slot;
            if same {
                std::mem::swap(later, first);
            }
            same
        });
    }

    /// Put the names and the starts in order.
    fn settle(&mut self) {
        self.names.sort_by_key(|name| name.0);
        self.names.dedup_by_key(|name| name.0);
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
        self.parts.sort_unstable();
        let parts = &self.parts;
        self.starts.retain(|start| {
            start.said_by != Sources::UNWIND || parts.binary_search(&start.address).is_err()
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn segment(start: u64, size: u64, bytes: &[u8]) -> Segment<'_> {
        Segment {
            name: "s".into(),
            start,
            size,
            bytes,
            readable: true,
            writable: false,
            executable: false,
        }
    }

    #[test]
    fn an_address_is_found_in_its_segment_only() {
        let mut program = Program::new(Format::Elf, "x86:LE:64:default");
        program.set_segments(vec![segment(32, 8, b"abcd"), segment(16, 8, b"12345678")]);
        assert_eq!(program.segment_at(15), None);
        assert_eq!(program.bytes_at(23), b"8");
        assert_eq!(program.segment_at(24), None);
        assert_eq!(program.bytes_at(33), b"bcd");
        assert!(program.segment_at(39).is_some());
        assert_eq!(program.bytes_at(39), b"", "the file has nothing for it");
        assert_eq!(program.segment_at(40), None);
    }

    #[test]
    fn the_first_name_and_the_last_pointer_of_an_address_count() {
        let mut program = Program::new(Format::Elf, "x86:LE:64:default");
        program.add_name(8, b"$x");
        program.add_name(8, b"first");
        program.add_name(8, b"second");
        program.pointers = vec![(9, 1), (8, 1), (8, 2)];
        program.add_import(4, b"old");
        program.add_import(4, b"new");
        program.settle_pointers();
        program.settle();
        assert_eq!(program.name_at(8), Some("first"));
        assert_eq!(program.pointer_at(8), Some(Pointer::Address(2)));
        assert_eq!(program.pointer_at(7), None);
        let import = &program.imports()[0];
        assert_eq!((program.imports().len(), &*import.name), (1, "new"));
        assert_eq!(program.pointer_at(4), Some(Pointer::Import(import)));
    }

    #[test]
    fn a_start_has_all_who_say_so_and_the_nearest_end() {
        let mut program = Program::new(Format::Elf, "x86:LE:64:default");
        program.add_start(8, Some(64), Sources::UNWIND);
        program.add_start(8, None, Sources::ENTRY);
        program.add_start(8, Some(16), Sources::STUB);
        program.settle();
        let [start] = program.functions() else {
            panic!("one function")
        };
        assert_eq!(start.end, Some(16));
        assert!(start.said_by.has(Sources::ENTRY) && start.said_by.has(Sources::STUB));
        assert!(!start.said_by.has(Sources::SYMBOL));
    }

    #[test]
    fn a_part_of_a_function_is_none_unless_another_says_so() {
        let mut program = Program::new(Format::Elf, "x86:LE:64:default");
        program.parts = vec![16, 8];
        for address in [8, 16, 24] {
            program.add_start(address, None, Sources::UNWIND);
        }
        program.add_start(16, None, Sources::SYMBOL);
        program.settle();
        let starts: Vec<u64> = program.functions().iter().map(|s| s.address).collect();
        assert_eq!(starts, [16, 24]);
    }

    #[test]
    fn threads_can_share_a_program() {
        fn shared<T: Send + Sync>() {}
        shared::<Program<'_>>();
    }

    #[test]
    fn what_is_no_program_is_refused() {
        assert_eq!(Program::read(b"").unwrap_err(), Unreadable::Format);
        assert_eq!(Program::read(&[0; 64]).unwrap_err(), Unreadable::Format);
    }
}
