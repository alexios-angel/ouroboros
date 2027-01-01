//! What an ELF file says, 32 or 64 bits wide and in either byte order: how it
//! is read, and its memory. The modules below read the rest.

mod loader;
mod names;
mod origins;
mod starts;
mod stubs;
#[cfg(test)]
mod tests;

use object::Endianness;
use object::elf::{self, Machine, ProgramType};
use object::read::elf::{FileHeader, ProgramHeader, SectionHeader, SectionTable};

use crate::fill::{Unread, names_of, number, text};
use crate::{Format, Program, Segment, Unreadable};
use names::Choice;

/// Where a program that can run anywhere is put. Ghidra puts it there too, and
/// a function without a name is called by its address.
const ANYWHERE: u64 = 0x10_0000;

/// One file, as it is read into a [`Program`].
struct Reader<'data, Elf: FileHeader<Endian = Endianness>> {
    data: &'data [u8],
    header: &'data Elf,
    endian: Endianness,
    machine: Machine,
    /// How many bytes an address has.
    word: u8,
    sections: SectionTable<'data, Elf>,
    unread: Unread,
    /// The names of what functions choose, by the addresses of those.
    choices: Vec<Choice<'data>>,
    /// Where the table of slots is that a stub in 32-bit x86 counts from.
    slots: Option<u64>,
    program: Program<'data>,
}

pub(crate) fn read<Elf>(data: &[u8]) -> Result<Program<'_>, Unreadable>
where
    Elf: FileHeader<Endian = Endianness>,
{
    let mut reader = Reader::<Elf>::new(data)?;
    reader.memory()?;
    let tables = reader.symbols()?;
    reader.relocations(&tables)?;
    reader.starters()?;
    reader.stubs()?;
    reader.unwind()?;
    Ok(reader.program)
}

/// The name of the description that reads a processor's instructions.
fn language(machine: Machine, wide: bool, big: bool) -> Option<&'static str> {
    match (machine, wide, big) {
        (elf::EM_X86_64, true, false) => Some("x86:LE:64:default"),
        (elf::EM_386, false, false) => Some("x86:LE:32:default"),
        (elf::EM_AARCH64, true, false) => Some("AARCH64:LE:64:v8A"),
        (elf::EM_AARCH64, true, true) => Some("AARCH64:BE:64:v8A"),
        _ => None,
    }
}

/// The sections of a file, which have their names in one of them.
fn sections<'data, Elf: FileHeader>(
    header: &Elf,
    data: &'data [u8],
    unread: &mut Unread,
) -> Result<SectionTable<'data, Elf>, Unreadable> {
    let endian = header.endian()?;
    let headers = header.section_headers(endian, data)?;
    let names = header.shstrndx(endian, data).ok();
    let names = names.and_then(|index| headers.get(index as usize));
    let names = names.and_then(|names| names.data(endian, data).ok());
    let sections = SectionTable::new(headers, names_of(names.unwrap_or_default()));
    for section in headers {
        let name = sections.section_name(endian, section);
        unread.name(name.unwrap_or_default())?;
    }
    Ok(sections)
}

impl<'data, Elf: FileHeader<Endian = Endianness>> Reader<'data, Elf> {
    fn new(data: &'data [u8]) -> Result<Self, Unreadable> {
        let header = Elf::parse(data)?;
        let endian = header.endian()?;
        let machine = header.e_machine(endian);
        let wide = header.is_type_64();
        let language = language(machine, wide, header.is_big_endian())
            .ok_or(Unreadable::Processor(machine.0.into()))?;
        let mut unread = Unread::of(data);
        Ok(Self {
            data,
            header,
            endian,
            machine,
            word: if wide { 8 } else { 4 },
            sections: sections(header, data, &mut unread)?,
            unread,
            choices: Vec::new(),
            slots: None,
            program: Program::new(Format::Elf, language),
        })
    }

    /// Where the program has what the file puts at an address.
    fn at(&self, address: u64) -> u64 {
        let address = self.program.base.wrapping_add(address);
        if self.word == 4 {
            address & u64::from(u32::MAX)
        } else {
            address
        }
    }

    fn address_of(&self, section: &Elf::SectionHeader) -> u64 {
        self.at(section.sh_addr(self.endian).into())
    }

    fn name_of(&self, section: &Elf::SectionHeader) -> &'data [u8] {
        let name = self.sections.section_name(self.endian, section);
        name.unwrap_or_default()
    }

    /// How many bytes of a table the file has. To ask is to read it.
    fn table(&mut self, section: &Elf::SectionHeader) -> Result<usize, Unreadable> {
        let held = section.data(self.endian, self.data)?.len();
        self.unread.take(held)?;
        Ok(held)
    }

    /// The addresses of a table's entries of a `size`.
    fn entries(
        &mut self,
        section: &Elf::SectionHeader,
        size: usize,
    ) -> Result<impl Iterator<Item = u64> + use<'data, Elf>, Unreadable> {
        let count = self.table(section)? / size;
        let start = self.address_of(section);
        Ok((0..count).map(move |at| start.wrapping_add((at * size) as u64)))
    }

    /// The number the file has at an address of the program, as wide as an
    /// address. What the file does not have is zero.
    fn number_at(&self, address: u64) -> u64 {
        let bytes = self.program.bytes_at(address).get(..self.word.into());
        number(bytes.unwrap_or_default(), self.endian)
    }

    /// Put the program at its address, with its memory and where it starts.
    fn memory(&mut self) -> Result<(), Unreadable> {
        let mut segments = self.mapped_sections()?;
        if segments.is_empty() {
            // Whoever packs a program takes its table of sections out. What
            // the system maps is still in the program headers.
            segments = self.loads()?;
        }
        self.seal(&mut segments)?;
        self.program.base = self.base(&segments)?;
        for segment in &mut segments {
            segment.start = self.at(segment.start);
        }
        self.program.set_segments(segments, &mut self.unread)?;
        self.entry();
        Ok(())
    }

    /// Mark what the loader fills and then forbids to write to.
    fn seal(&self, segments: &mut [Segment<'_>]) -> Result<(), Unreadable> {
        let Some(sealed) = self.part(elf::PT_GNU_RELRO)? else {
            return Ok(());
        };
        let start: u64 = sealed.p_vaddr(self.endian).into();
        let end = start.saturating_add(sealed.p_memsz(self.endian).into());
        for segment in segments {
            let last = segment.start.saturating_add(segment.size);
            segment.sealed = segment.start >= start && last <= end;
        }
        Ok(())
    }

    /// The first part of a kind that the program headers tell of.
    fn part(&self, kind: ProgramType) -> Result<Option<&'data Elf::ProgramHeader>, Unreadable> {
        let mut parts = self.header.program_headers(self.endian, self.data)?.iter();
        Ok(parts.find(|part| part.p_type(self.endian) == kind))
    }

    /// Where the program is put that has those segments.
    fn base(&self, segments: &[Segment<'_>]) -> Result<u64, Unreadable> {
        let lowest = segments.iter().map(|segment| segment.start).min();
        let lowest = lowest.ok_or_else(|| Unreadable::Damaged("it maps no memory".into()))?;
        let movable = self.header.e_type(self.endian) == elf::ET_DYN && lowest < ANYWHERE;
        Ok(if movable { ANYWHERE } else { 0 })
    }

    fn entry(&mut self) {
        let entry = self.header.e_entry(self.endian).into();
        if entry != 0 {
            self.program.set_entry(self.at(entry));
        }
    }

    fn mapped_sections(&self) -> Result<Vec<Segment<'data>>, Unreadable> {
        let mapped = self.sections.iter().filter(|s| self.is_memory(s));
        mapped.map(|section| self.segment(section)).collect()
    }

    /// Whether the program has a section in its memory.
    fn is_memory(&self, section: &Elf::SectionHeader) -> bool {
        let flags = section.sh_flags(self.endian);
        // The zeros that each thread gets a copy of are no memory of the
        // program: they have the same addresses as the section after them.
        let copied =
            flags.contains(elf::SHF_TLS) && section.sh_type(self.endian) == elf::SHT_NOBITS;
        flags.contains(elf::SHF_ALLOC) && !copied && section.sh_size(self.endian).into() > 0
    }

    fn segment(&self, section: &Elf::SectionHeader) -> Result<Segment<'data>, Unreadable> {
        let flags = section.sh_flags(self.endian);
        Ok(Segment {
            name: text(self.name_of(section)).into(),
            start: section.sh_addr(self.endian).into(),
            size: section.sh_size(self.endian).into(),
            bytes: section.data(self.endian, self.data)?,
            readable: true,
            writable: flags.contains(elf::SHF_WRITE),
            sealed: false,
            executable: flags.contains(elf::SHF_EXECINSTR),
        })
    }

    /// The memory that the system maps, by the program headers.
    fn loads(&self) -> Result<Vec<Segment<'data>>, Unreadable> {
        let parts = self.header.program_headers(self.endian, self.data)?.iter();
        let mapped = parts.filter(|part| {
            part.p_type(self.endian) == elf::PT_LOAD && part.p_memsz(self.endian).into() > 0
        });
        let loads = mapped.enumerate();
        loads.map(|(at, part)| self.load(at, part)).collect()
    }

    fn load(&self, at: usize, part: &Elf::ProgramHeader) -> Result<Segment<'data>, Unreadable> {
        let size = part.p_memsz(self.endian).into();
        let flags = part.p_flags(self.endian);
        let bytes = part.data(self.endian, self.data);
        let bytes = bytes.map_err(|()| Unreadable::Damaged("a segment is cut off".into()))?;
        Ok(Segment {
            name: format!("load{at}").into(),
            start: part.p_vaddr(self.endian).into(),
            size,
            bytes: &bytes[..bytes.len().min(size as usize)],
            readable: flags.contains(elf::PF_R),
            writable: flags.contains(elf::PF_W),
            sealed: false,
            executable: flags.contains(elf::PF_X),
        })
    }
}
