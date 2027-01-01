//! What the file of a program says of it: its memory, its names, what it
//! takes from other programs, and where its functions start.
//!
//! [`Program::read`] reads ELF, PE and Mach-O files. Nothing of the program is
//! run.
//! Every address is one the program has in memory: a program that can be put
//! anywhere is put at [`Program::base`].
//!
//! Where a file says a thing twice, what it says first counts.

mod elf;
mod facts;
mod fill;
mod macho;
mod pe;
mod unwind;

use std::borrow::Cow;

use object::{Endianness, FileKind};

pub use facts::{Import, Origin, Pointer, Segment, Sources, Start, Unwound};

/// What a program file says of the program in it.
///
/// It is read once and never changes, so any number of threads can ask it at
/// the same time. An answer takes a search in a sorted table and no memory.
#[derive(Debug)]
pub struct Program<'data> {
    format: Format,
    /// How many bytes its file has.
    size: usize,
    language: &'static str,
    base: u64,
    entry: Option<u64>,
    segments: Vec<Segment<'data>>,
    starts: Vec<Start>,
    parts: Vec<Start>,
    names: Vec<(u64, Cow<'data, str>)>,
    /// Where a piece of data starts, and how many bytes it has.
    sizes: Vec<(u64, u64)>,
    source_files: Vec<&'data str>,
    /// Where something starts of which the source file is known, and that.
    origins: Vec<(u64, Origin)>,
    /// Each address the loader fills with an address of the program, and that.
    pointers: Vec<(u64, u64)>,
    /// Each address the loader fills with what a function of the program
    /// chooses, and that function.
    chosen: Vec<(u64, u64)>,
    /// Each stub that leads to a function of the program itself, and that one.
    relays: Vec<(u64, u64)>,
    imports: Vec<Import<'data>>,
    /// Where the loader copies what a library has.
    copies: Vec<u64>,
    /// How to leave each function, where an ELF file tells.
    unwind: Option<unwind::Table<'data>>,
}

/// Why a file cannot be read.
#[derive(Clone, PartialEq, Eq, Debug, thiserror::Error)]
pub enum Unreadable {
    /// It is not a program of a format known here.
    #[error("the file is not an ELF, PE or Mach-O program")]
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
    /// Windows.
    Pe,
    /// macOS and iOS.
    MachO,
}

impl<'data> Program<'data> {
    /// Read a program out of the bytes of its file.
    ///
    /// # Errors
    ///
    /// [`Unreadable`], where the bytes are not a whole program of a known
    /// format and processor. A Mach-O file can have the program for several
    /// processors: the one for x86-64 is read, or else that for ARM64.
    pub fn read(data: &'data [u8]) -> Result<Self, Unreadable> {
        use object::elf::{FileHeader32, FileHeader64};
        use object::macho::{FatArch32, FatArch64, MachHeader32, MachHeader64};
        use object::pe::{ImageNtHeaders32, ImageNtHeaders64};
        let data = match FileKind::parse(data) {
            Ok(FileKind::MachOFat32) => macho::one_of::<FatArch32>(data)?,
            Ok(FileKind::MachOFat64) => macho::one_of::<FatArch64>(data)?,
            _ => data,
        };
        let mut program = match FileKind::parse(data) {
            Ok(FileKind::Elf32) => elf::read::<FileHeader32<Endianness>>(data),
            Ok(FileKind::Elf64) => elf::read::<FileHeader64<Endianness>>(data),
            Ok(FileKind::Pe32) => pe::read::<ImageNtHeaders32>(data),
            Ok(FileKind::Pe64) => pe::read::<ImageNtHeaders64>(data),
            Ok(FileKind::MachO32) => macho::read::<MachHeader32<Endianness>>(data),
            Ok(FileKind::MachO64) => macho::read::<MachHeader64<Endianness>>(data),
            _ => Err(Unreadable::Format),
        }?;
        program.size = data.len();
        program.settle();
        Ok(program)
    }

    /// The format of the file.
    #[must_use]
    pub const fn format(&self) -> Format {
        self.format
    }

    /// How many bytes the file has, or this program in it if it has several.
    #[must_use]
    pub const fn size(&self) -> usize {
        self.size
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
        if let Some(import) = self.import_at(address) {
            return Some(Pointer::Import(import));
        }
        if let Some(chooser) = self.chosen_by(address) {
            return Some(Pointer::Chosen(chooser));
        }
        let at = self.pointers.binary_search_by_key(&address, |p| p.0).ok()?;
        Some(Pointer::Address(self.pointers[at].1))
    }

    /// The function that chooses what the loader puts at an address, where one
    /// does.
    #[must_use]
    pub fn chosen_by(&self, slot: u64) -> Option<u64> {
        let at = self.chosen.binary_search_by_key(&slot, |c| c.0).ok()?;
        Some(self.chosen[at].1)
    }

    /// The function of the program itself that the stub at an address leads to,
    /// if that is one. A shared library calls by such stubs what others may
    /// have in its place. They are none of its functions.
    #[must_use]
    pub fn behind(&self, stub: u64) -> Option<u64> {
        let at = self.relays.binary_search_by_key(&stub, |r| r.0).ok()?;
        Some(self.relays[at].1)
    }

    /// Each address that the loader puts an address of the program at, and that
    /// one, from low to high.
    #[must_use]
    pub fn pointers(&self) -> &[(u64, u64)] {
        &self.pointers
    }

    fn import_at(&self, slot: u64) -> Option<&Import<'data>> {
        let at = self.imports.binary_search_by_key(&slot, |i| i.slot).ok()?;
        Some(&self.imports[at])
    }

    /// Whether the loader copies there what a library has: a variable that is
    /// the library's by its name, and in the memory of the program.
    #[must_use]
    pub fn is_copied(&self, address: u64) -> bool {
        self.copies.binary_search(&address).is_ok()
    }

    /// Where functions start, each address once and the lowest first.
    #[must_use]
    pub fn functions(&self) -> &[Start] {
        &self.starts
    }

    /// Where the parts start that a compiler moved away from their functions,
    /// each once and the lowest first. Whoever jumps there goes on in the same
    /// function.
    ///
    /// The file does not say whose they are. One that nobody jumps to can be a
    /// function after all, or only an exception leads there.
    #[must_use]
    pub fn parts(&self) -> &[Start] {
        &self.parts
    }

    /// The part that an address is in.
    #[must_use]
    pub fn part_at(&self, address: u64) -> Option<&Start> {
        let after = self.parts.partition_point(|part| part.address <= address);
        let part = &self.parts[after.checked_sub(1)?];
        let is_within = part.end.is_some_and(|end| address < end);
        (is_within || part.address == address).then_some(part)
    }

    /// The entries of the table that tells how to leave each function while it
    /// runs, in its order. Only an ELF file is asked for it.
    ///
    /// They are read anew each time, which takes longer than the other answers.
    #[must_use]
    pub fn unwound(&self) -> Vec<Unwound> {
        let table = self.unwind.as_ref();
        table.map_or_else(Vec::new, unwind::Table::unwound)
    }

    /// What the file calls an address. The place where the program starts has
    /// no name of its own.
    #[must_use]
    pub fn name_at(&self, address: u64) -> Option<&str> {
        let at = self.names.binary_search_by_key(&address, |n| n.0).ok()?;
        Some(&self.names[at].1)
    }

    /// What the file calls each address that has a name, the lowest first.
    #[must_use]
    pub fn names(&self) -> impl ExactSizeIterator<Item = (u64, &str)> {
        self.names.iter().map(|(address, name)| (*address, &**name))
    }

    /// Where the data starts that a symbol says the size of, the lowest first,
    /// and how many bytes it has. Only an ELF file is asked for it.
    #[must_use]
    pub fn sizes(&self) -> &[(u64, u64)] {
        &self.sizes
    }

    /// The names of the source files, in the order in which a linker took them.
    /// They come without their folders, so two files can have the same one. Only
    /// an ELF file is asked for them, and most have lost them.
    #[must_use]
    pub fn source_files(&self) -> &[&'data str] {
        &self.source_files
    }

    /// Where each function and each piece of data starts of which the source
    /// file is known, the lowest first, and which one that is.
    #[must_use]
    pub fn origins(&self) -> &[(u64, Origin)] {
        &self.origins
    }

    /// What the program takes from others, in the order of the addresses it is
    /// put at.
    #[must_use]
    pub fn imports(&self) -> &[Import<'data>] {
        &self.imports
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
            sealed: false,
            executable: false,
        }
    }

    #[test]
    fn an_address_is_found_in_its_segment_only() {
        let mut program = Program::new(Format::Elf, "x86:LE:64:default");
        let segments = vec![segment(32, 8, b"abcd"), segment(16, 8, b"12345678")];
        let mut unread = fill::Unread::of(&[0; 64]);
        program.set_segments(segments, &mut unread).unwrap();
        assert_eq!(program.segment_at(15), None);
        assert_eq!(program.bytes_at(23), b"8");
        assert_eq!(program.segment_at(24), None);
        assert_eq!(program.bytes_at(33), b"bcd");
        assert!(program.segment_at(39).is_some());
        assert_eq!(program.bytes_at(39), b"", "the file has nothing for it");
        assert_eq!(program.segment_at(40), None);
    }

    #[test]
    fn a_part_goes_to_its_end() {
        let mut program = Program::new(Format::Elf, "x86:LE:64:default");
        let part = |address, end| Start {
            end,
            ..Start::at(address, Sources::PART)
        };
        program.parts = vec![part(8, Some(16)), part(20, None)];
        let part_at = |address| program.part_at(address).map(|part| part.address);
        assert_eq!([7, 8, 15, 16].map(part_at), [None, Some(8), Some(8), None]);
        assert_eq!([20, 21].map(part_at), [Some(20), None]);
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
