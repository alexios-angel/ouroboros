//! What a PE file says, the format of Windows, 32 or 64 bits wide: how it is
//! read, and its memory. The modules below read the rest.
//!
//! Its tables call each place by how far it is from the base of the program.

mod loader;
mod names;
mod starts;
#[cfg(test)]
mod tests;

use object::pe::{self, ImageFileHeader, ImageSectionHeader, ImageSymbol, Machine};
use object::pod::{self, Pod};
use object::read::pe::{
    DataDirectories, ImageNtHeaders, ImageOptionalHeader, ImageThunkData, SectionTable,
};
use object::read::{ReadRef, StringTable};
use object::{LittleEndian as LE, U32};

use crate::fill::{Unread, name_in, names_of, text};
use crate::{Format, Program, Segment, Unreadable};

/// One file, as it is read into a [`Program`].
struct Reader<'data, Pe> {
    data: &'data [u8],
    header: &'data Pe,
    tables: DataDirectories<'data>,
    sections: SectionTable<'data>,
    /// What the symbols are called, and the sections with a long name.
    names: StringTable<'data>,
    unread: Unread,
    program: Program<'data>,
}

pub(crate) fn read<Pe: ImageNtHeaders>(data: &[u8]) -> Result<Program<'_>, Unreadable> {
    let mut reader = Reader::<Pe>::new(data)?;
    // Linkers for other systems leave their symbols in the file. Windows never
    // reads them, so a program runs with broken ones.
    let symbols = reader.header.symbols(data).unwrap_or_default();
    reader.memory()?;
    reader.imports()?;
    reader.relocations();
    reader.seal();
    reader.exports()?;
    reader.symbols(&symbols)?;
    reader.starters();
    reader.unwind();
    Ok(reader.program)
}

/// The name of the description that reads a processor's instructions.
fn language(machine: Machine, wide: bool) -> Option<&'static str> {
    match (machine, wide) {
        (pe::IMAGE_FILE_MACHINE_AMD64, true) => Some("x86:LE:64:default"),
        (pe::IMAGE_FILE_MACHINE_I386, false) => Some("x86:LE:32:default"),
        (pe::IMAGE_FILE_MACHINE_ARM64, true) => Some("AARCH64:LE:64:v8A"),
        _ => None,
    }
}

/// The names behind the symbols, if the file has any. They begin with how many
/// bytes they take.
fn names_in<'data>(header: &ImageFileHeader, data: &'data [u8]) -> Option<&'data [u8]> {
    let symbols = u64::from(header.pointer_to_symbol_table.get(LE));
    let count = u64::from(header.number_of_symbols.get(LE));
    let start = symbols + count * size_of::<ImageSymbol>() as u64;
    let size = data.read_at::<U32<LE>>(start).ok()?.get(LE);
    let names = data.read_bytes_at(start, size.into());
    names.ok().filter(|_| symbols > 0)
}

/// How many bytes of memory a section has. An old linker leaves that out, and
/// then it is as many as in the file.
fn memory_of(section: &ImageSectionHeader) -> u32 {
    match section.virtual_size.get(LE) {
        0 => section.size_of_raw_data.get(LE),
        size => size,
    }
}

impl<'data, Pe: ImageNtHeaders> Reader<'data, Pe> {
    fn new(data: &'data [u8]) -> Result<Self, Unreadable> {
        let mut at = pe::ImageDosHeader::parse(data)?.nt_headers_offset().into();
        let (header, tables) = Pe::parse(data, &mut at)?;
        let machine = header.file_header().machine.get(LE);
        let language = language(machine, header.is_type_64())
            .ok_or(Unreadable::Processor(machine.0.into()))?;
        let mut program = Program::new(Format::Pe, language);
        program.base = header.optional_header().image_base();
        Ok(Self {
            data,
            header,
            tables,
            sections: header.sections(data, at)?,
            names: names_of(names_in(header.file_header(), data).unwrap_or_default()),
            unread: Unread::of(data),
            program,
        })
    }

    /// The address of a place.
    fn at(&self, place: u32) -> u64 {
        self.program.base.wrapping_add(place.into())
    }

    /// All that stands in a row from an address on, up to the end of its
    /// segment or of what the file has of it.
    fn row<T: Pod>(&self, address: u64) -> &'data [T] {
        let bytes = self.program.bytes_at(address);
        let count = bytes.len() / size_of::<T>();
        pod::slice_from_bytes(bytes, count).map_or(&[], |(row, _)| row)
    }

    /// A number as wide as an address. What the file does not have is zero.
    fn number_at(&self, address: u64) -> u64 {
        let number = self.row::<Pe::ImageThunkData>(address).first();
        number.map_or(0, |number| number.raw())
    }

    fn name_at(&mut self, place: u32) -> Result<&'data str, Unreadable> {
        let name = name_in(self.program.bytes_at(self.at(place)));
        Ok(text(self.unread.name(name)?))
    }

    /// The memory of the program, and where it starts.
    fn memory(&mut self) -> Result<(), Unreadable> {
        let sections = self
            .sections
            .iter()
            .filter(|section| memory_of(section) > 0);
        let segments: Result<_, _> = sections.map(|section| self.segment(section)).collect();
        self.program.set_segments(segments?, &mut self.unread)?;
        let entry = self.header.optional_header().address_of_entry_point();
        if entry != 0 {
            self.program.set_entry(self.at(entry));
        }
        Ok(())
    }

    fn segment(&self, section: &'data ImageSectionHeader) -> Result<Segment<'data>, Unreadable> {
        let size = memory_of(section);
        let held = size.min(section.size_of_raw_data.get(LE));
        let start = section.pointer_to_raw_data.get(LE);
        let bytes = self.data.read_bytes_at(start.into(), held.into());
        let bytes = bytes.map_err(|()| Unreadable::Damaged("a section is cut off".into()))?;
        let name = section.name(self.names);
        let flags = section.characteristics.get(LE);
        Ok(Segment {
            name: text(name_in(name.unwrap_or(section.raw_name()))).into(),
            start: self.at(section.virtual_address.get(LE)),
            size: size.into(),
            bytes,
            readable: flags.contains(pe::IMAGE_SCN_MEM_READ),
            writable: flags.contains(pe::IMAGE_SCN_MEM_WRITE),
            sealed: false,
            executable: flags.contains(pe::IMAGE_SCN_MEM_EXECUTE),
        })
    }
}
