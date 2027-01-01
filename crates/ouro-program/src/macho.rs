//! What a Mach-O file says, the format of macOS and iOS, 32 or 64 bits wide:
//! how it is read, and its memory. The modules below read the rest.
//!
//! Such a file is a list of commands to the loader. Each maps a segment, which
//! has sections, or it says where a table is.

mod exports;
mod loader;
mod names;
mod starts;
#[cfg(test)]
mod tests;

use object::Endianness;
use object::macho::{self, CpuType, LoadCommandType};
use object::pod::Pod;
use object::read::StringTable;
use object::read::macho::{
    FatArch, LoadCommandData, MachHeader, MachOFatFile, Section as _, Segment as _, SymbolTable,
};

use crate::fill::{Unread, text};
use crate::{Format, Program, Segment, Unreadable};

/// One file, as it is read into a [`Program`].
struct Reader<'data, Mach: MachHeader> {
    data: &'data [u8],
    endian: Mach::Endian,
    commands: Vec<LoadCommandData<'data, Mach::Endian>>,
    segments: Vec<&'data Mach::Segment>,
    /// The sections of all segments, in the order of the file.
    sections: Vec<&'data Mach::Section>,
    symbols: SymbolTable<'data, Mach>,
    /// What the symbols are called.
    names: StringTable<'data>,
    unread: Unread,
    program: Program<'data>,
}

pub(crate) fn read<Mach: MachHeader<Endian = Endianness>>(
    data: &[u8],
) -> Result<Program<'_>, Unreadable> {
    let mut reader = Reader::<Mach>::new(data)?;
    reader.memory()?;
    reader.entry()?;
    reader.symbols()?;
    reader.exports()?;
    reader.slots()?;
    reader.listed()?;
    reader.rebases()?;
    reader.binds()?;
    reader.chains()?;
    reader.program.settle_pointers();
    reader.starters()?;
    Ok(reader.program)
}

/// The program to read in a file that has it for several processors.
pub(crate) fn one_of<Fat: FatArch>(data: &[u8]) -> Result<&[u8], Unreadable> {
    // The classes of Java begin with the same number, and are no programs.
    let programs = MachOFatFile::<Fat>::parse(data).map_or(&[][..], |file| file.arches());
    let known = [
        macho::CPU_TYPE_X86_64,
        macho::CPU_TYPE_ARM64,
        macho::CPU_TYPE_X86,
    ];
    let first = |cpu| programs.iter().find(|program| program.cputype() == cpu);
    let program = known.into_iter().find_map(first);
    Ok(program.ok_or(Unreadable::Format)?.data(data)?)
}

/// The name of the description that reads a processor's instructions.
fn language(cpu: CpuType) -> Option<&'static str> {
    match cpu {
        macho::CPU_TYPE_X86_64 => Some("x86:LE:64:default"),
        macho::CPU_TYPE_ARM64 => Some("AARCH64:LE:64:v8A"),
        macho::CPU_TYPE_X86 => Some("x86:LE:32:default"),
        _ => None,
    }
}

impl<'data, Mach: MachHeader<Endian = Endianness>> Reader<'data, Mach> {
    fn new(data: &'data [u8]) -> Result<Self, Unreadable> {
        let header = Mach::parse(data, 0)?;
        let endian = header.endian()?;
        let cpu = header.cputype(endian);
        let language = language(cpu).ok_or(Unreadable::Processor(cpu.0))?;
        let commands = header.load_commands(endian, data, 0)?;
        Ok(Self {
            data,
            endian,
            commands: commands.collect::<Result<_, _>>()?,
            segments: Vec::new(),
            sections: Vec::new(),
            symbols: SymbolTable::default(),
            names: StringTable::default(),
            unread: Unread::of(data),
            program: Program::new(Format::MachO, language),
        })
    }

    /// The first command of a kind, if the file has one.
    fn command<T: Pod>(&self, kind: LoadCommandType) -> Result<Option<&'data T>, Unreadable> {
        let mut commands = self.commands.iter();
        let command = commands.find(|command| command.cmd() == kind);
        Ok(command.map(LoadCommandData::data).transpose()?)
    }

    /// The memory of the program. Its base is where its headers and code are.
    fn memory(&mut self) -> Result<(), Unreadable> {
        let mut parts = Vec::new();
        for command in &self.commands {
            let Some((segment, rest)) = Mach::Segment::from_command(*command)? else {
                continue;
            };
            let sections = segment.sections(self.endian, rest)?;
            for section in sections.iter().filter(|s| s.size(self.endian).into() > 0) {
                parts.push(self.part(segment, section)?);
            }
            self.sections.extend(sections);
            self.segments.push(segment);
        }
        self.program.set_segments(parts, &mut self.unread)?;
        let mut segments = self.segments.iter();
        let code = segments.find(|segment| segment.name() == b"__TEXT");
        self.program.base = code.map_or(0, |segment| segment.vmaddr(self.endian).into());
        Ok(())
    }

    /// A section as a piece of memory. It has the rights of its segment.
    fn part(
        &self,
        segment: &Mach::Segment,
        section: &'data Mach::Section,
    ) -> Result<Segment<'data>, Unreadable> {
        let rights = segment.initprot(self.endian);
        let flags = segment.flags(self.endian);
        let offset = section.offset(self.endian).into();
        Ok(Segment {
            name: format!("{}.{}", text(segment.name()), text(section.name())).into(),
            start: section.addr(self.endian).into(),
            size: section.size(self.endian).into(),
            bytes: section.data(self.endian, self.data, offset)?,
            readable: rights.contains(macho::VM_PROT_READ),
            writable: rights.contains(macho::VM_PROT_WRITE),
            sealed: flags.contains(macho::SG_READ_ONLY),
            executable: rights.contains(macho::VM_PROT_EXECUTE),
        })
    }

    fn entry(&mut self) -> Result<(), Unreadable> {
        let main = self.command::<macho::EntryPointCommand<_>>(macho::LC_MAIN)?;
        if let Some(main) = main {
            let start = main.entryoff.get(self.endian);
            let entry = self.program.base.wrapping_add(start);
            self.program.set_entry(entry);
        }
        Ok(())
    }
}
