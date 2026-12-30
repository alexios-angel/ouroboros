//! What an ELF file says, 32 or 64 bits wide and in either byte order.

use gimli::BaseAddresses;
use object::elf::{self, Machine, RelocationType};
use object::read::elf::{
    Crel, FileHeader, ProgramHeader, SectionHeader, SectionTable, Sym, SymbolTable,
};
use object::{Endian, Endianness};

use crate::{Format, Pointer, Program, Segment, Sources, Unreadable, unwind};

#[cfg(test)]
mod tests;

/// Where a program that can run anywhere is put. Ghidra puts it there too, and
/// a function without a name is called by its address.
const ANYWHERE: u64 = 0x10_0000;

/// The sections of pointers to what runs before `main` and after it.
const STARTERS: [elf::SectionType; 3] = [
    elf::SHT_PREINIT_ARRAY,
    elf::SHT_INIT_ARRAY,
    elf::SHT_FINI_ARRAY,
];

/// One file, as it is read into a [`Program`].
struct Reader<'data, Elf: FileHeader<Endian = Endianness>> {
    data: &'data [u8],
    endian: Endianness,
    machine: Machine,
    /// How many bytes an address has.
    word: u8,
    sections: SectionTable<'data, Elf>,
    /// How many bytes of the file no table was read from yet.
    unread: usize,
    program: Program<'data>,
}

pub(crate) fn read<Elf>(data: &[u8]) -> Result<Program<'_>, Unreadable>
where
    Elf: FileHeader<Endian = Endianness>,
{
    let header = Elf::parse(data)?;
    let endian = header.endian()?;
    let machine = header.e_machine(endian);
    let wide = header.is_type_64();
    let language = language(machine, wide, header.is_big_endian())
        .ok_or(Unreadable::Processor(machine.0.into()))?;
    let headers = header.section_headers(endian, data)?;
    let names = header.section_strings(endian, data, headers);
    let mut reader = Reader {
        data,
        endian,
        machine,
        word: if wide { 8 } else { 4 },
        sections: SectionTable::new(headers, names.unwrap_or_default()),
        unread: data.len(),
        program: Program::new(Format::Elf, language),
    };
    reader.memory(header)?;
    let symbols = reader.symbols()?;
    reader.relocations(&symbols)?;
    reader.starters()?;
    reader.stubs()?;
    reader.unwind();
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

/// What the loader does for a relocation.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Action {
    /// It puts the address of a symbol there, with a number added.
    Sum,
    /// It puts the address of a symbol there.
    Address,
    /// It puts an address of this program there.
    Relative,
    /// It copies there what a library has under the symbol's name.
    Copy,
}

const fn action(machine: Machine, kind: RelocationType) -> Option<Action> {
    Some(match (machine, kind) {
        (elf::EM_X86_64, elf::R_X86_64_64)
        | (elf::EM_386, elf::R_386_32)
        | (elf::EM_AARCH64, elf::R_AARCH64_ABS64) => Action::Sum,
        (elf::EM_X86_64, elf::R_X86_64_GLOB_DAT | elf::R_X86_64_JUMP_SLOT)
        | (elf::EM_386, elf::R_386_GLOB_DAT | elf::R_386_JMP_SLOT)
        | (elf::EM_AARCH64, elf::R_AARCH64_GLOB_DAT | elf::R_AARCH64_JUMP_SLOT) => Action::Address,
        (elf::EM_X86_64, elf::R_X86_64_RELATIVE | elf::R_X86_64_IRELATIVE)
        | (elf::EM_386, elf::R_386_RELATIVE | elf::R_386_IRELATIVE)
        | (elf::EM_AARCH64, elf::R_AARCH64_RELATIVE | elf::R_AARCH64_IRELATIVE) => Action::Relative,
        (elf::EM_X86_64, elf::R_X86_64_COPY)
        | (elf::EM_386, elf::R_386_COPY)
        | (elf::EM_AARCH64, elf::R_AARCH64_COPY) => Action::Copy,
        _ => return None,
    })
}

/// Whether a symbol names the part of a function that its compiler moved away,
/// as gcc's `main.cold` and clang's `main.cold.1`.
fn is_cold(name: &[u8]) -> bool {
    let Some(at) = name.windows(5).rposition(|piece| piece == b".cold") else {
        return false;
    };
    let number = &name[at + 5..];
    number.iter().all(|c| *c == b'.' || c.is_ascii_digit())
}

impl<'data, Elf: FileHeader<Endian = Endianness>> Reader<'data, Elf> {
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
    ///
    /// No byte of a file is in two tables. One that says otherwise could have
    /// the same table read a thousand times, so it is refused.
    fn table(&mut self, section: &Elf::SectionHeader) -> Result<usize, Unreadable> {
        let held = section.data(self.endian, self.data)?.len();
        let overlap = || Unreadable::Damaged("its tables lie over one another".into());
        self.unread = self.unread.checked_sub(held).ok_or_else(overlap)?;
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
        let join = |number, byte: &u8| (number << 8) | u64::from(*byte);
        let bytes = bytes.unwrap_or_default().iter();
        if self.endian.is_big_endian() {
            bytes.fold(0, join)
        } else {
            bytes.rev().fold(0, join)
        }
    }

    /// Put the program at its address, with its memory and where it starts.
    fn memory(&mut self, header: &Elf) -> Result<(), Unreadable> {
        let mut segments = self.mapped_sections()?;
        if segments.is_empty() {
            // Whoever packs a program takes its table of sections out. What
            // the system maps is still in the program headers.
            segments = self.loads(header)?;
        }
        let lowest = segments.iter().map(|segment| segment.start).min();
        let lowest = lowest.ok_or_else(|| Unreadable::Damaged("it maps no memory".into()))?;
        if header.e_type(self.endian) == elf::ET_DYN && lowest < ANYWHERE {
            self.program.base = ANYWHERE;
        }
        for segment in &mut segments {
            segment.start = self.at(segment.start);
        }
        self.program.set_segments(segments);
        let entry = header.e_entry(self.endian).into();
        if entry != 0 {
            let entry = self.at(entry);
            self.program.entry = Some(entry);
            self.program.add_start(entry, None, Sources::ENTRY);
        }
        Ok(())
    }

    fn mapped_sections(&self) -> Result<Vec<Segment<'data>>, Unreadable> {
        let mut segments = Vec::new();
        for section in self.sections.iter() {
            let flags = section.sh_flags(self.endian);
            let size = section.sh_size(self.endian).into();
            // The zeros that each thread gets a copy of are no memory of the
            // program: they have the same addresses as the section after them.
            let copied =
                flags.contains(elf::SHF_TLS) && section.sh_type(self.endian) == elf::SHT_NOBITS;
            if !flags.contains(elf::SHF_ALLOC) || size == 0 || copied {
                continue;
            }
            segments.push(Segment {
                name: String::from_utf8_lossy(self.name_of(section)),
                start: section.sh_addr(self.endian).into(),
                size,
                bytes: section.data(self.endian, self.data)?,
                readable: true,
                writable: flags.contains(elf::SHF_WRITE),
                executable: flags.contains(elf::SHF_EXECINSTR),
            });
        }
        Ok(segments)
    }

    fn loads(&self, header: &Elf) -> Result<Vec<Segment<'data>>, Unreadable> {
        let mut segments = Vec::new();
        for part in header.program_headers(self.endian, self.data)? {
            let size = part.p_memsz(self.endian).into();
            if part.p_type(self.endian) != elf::PT_LOAD || size == 0 {
                continue;
            }
            let bytes = part.data(self.endian, self.data);
            let bytes = bytes.map_err(|()| Unreadable::Damaged("a segment is cut off".into()))?;
            let flags = part.p_flags(self.endian);
            segments.push(Segment {
                name: format!("load{}", segments.len()).into(),
                start: part.p_vaddr(self.endian).into(),
                size,
                bytes: &bytes[..bytes.len().min(size as usize)],
                readable: flags.contains(elf::PF_R),
                writable: flags.contains(elf::PF_W),
                executable: flags.contains(elf::PF_X),
            });
        }
        Ok(segments)
    }

    /// Read the names, and give the tables they stand in.
    fn symbols(&mut self) -> Result<Vec<SymbolTable<'data, Elf>>, Unreadable> {
        let mut tables = Vec::new();
        for (index, section) in self.sections.enumerate() {
            let table = section.symbols(self.endian, self.data, &self.sections, index)?;
            if table.is_some() {
                self.table(section)?;
            }
            tables.extend(table);
        }
        for table in &tables {
            for symbol in table.iter() {
                let name = table.symbol_name(self.endian, symbol);
                self.symbol(symbol, name.unwrap_or_default());
            }
        }
        Ok(tables)
    }

    fn symbol(&mut self, symbol: &Elf::Sym, name: &'data [u8]) {
        let kind = symbol.st_type();
        let placed = symbol.st_shndx(self.endian).index().is_some();
        // The value of a thread's own variable is no address.
        let other = [elf::STT_SECTION, elf::STT_FILE, elf::STT_TLS].contains(&kind);
        if name.is_empty() || !placed || other {
            return;
        }
        let address = self.at(symbol.st_value(self.endian).into());
        self.program.add_name(address, name);
        if kind != elf::STT_FUNC {
            return;
        }
        if is_cold(name) {
            self.program.parts.push(address);
        } else {
            let size: u64 = symbol.st_size(self.endian).into();
            let end = (size > 0).then(|| address.wrapping_add(size));
            self.program.add_start(address, end, Sources::SYMBOL);
        }
    }

    /// What the loader writes into the program before it starts.
    fn relocations(&mut self, tables: &[SymbolTable<'data, Elf>]) -> Result<(), Unreadable> {
        let (endian, data) = (self.endian, self.data);
        for section in self.sections.iter() {
            if ![elf::SHT_RELA, elf::SHT_REL, elf::SHT_RELR].contains(&section.sh_type(endian)) {
                continue;
            }
            self.table(section)?;
            let linked = tables.iter().find(|t| t.section() == section.link(endian));
            let symbols = linked.copied().unwrap_or_default();
            for entry in section
                .rela(endian, data)?
                .map_or(&[][..], |(list, _)| list)
            {
                let entry = Crel::from_rela(entry, endian, false);
                self.relocate(&entry, Some(entry.r_addend as u64), &symbols);
            }
            for entry in section.rel(endian, data)?.map_or(&[][..], |(list, _)| list) {
                self.relocate(&Crel::from_rel(entry, endian), None, &symbols);
            }
            for slot in section.relr(endian, data)?.into_iter().flatten() {
                let slot = self.at(slot.into());
                let target = self.at(self.number_at(slot));
                self.program.pointers.push((slot, target));
            }
        }
        self.program.settle_pointers();
        Ok(())
    }

    /// Note what one relocation does. The number it adds is in the program
    /// where the relocation has none.
    fn relocate(&mut self, entry: &Crel, added: Option<u64>, symbols: &SymbolTable<'data, Elf>) {
        let Some(action) = action(self.machine, entry.r_type) else {
            return;
        };
        let slot = self.at(entry.r_offset);
        let added = added.unwrap_or_else(|| self.number_at(slot));
        if action == Action::Relative {
            let target = self.at(added);
            self.program.pointers.push((slot, target));
            return;
        }
        let Some(symbol) = symbols.symbols().get(entry.r_sym as usize) else {
            return;
        };
        let name = symbols.symbol_name(self.endian, symbol).unwrap_or_default();
        if action == Action::Copy {
            self.program.add_name(slot, name);
        } else if symbol.is_undefined(self.endian) {
            self.program.add_import(slot, name);
        } else {
            let value = symbol.st_value(self.endian).into();
            let added = if action == Action::Sum { added } else { 0 };
            let target = self.at(value.wrapping_add(added));
            self.program.pointers.push((slot, target));
        }
    }

    /// The functions that run before `main` and after it.
    fn starters(&mut self) -> Result<(), Unreadable> {
        for section in self.sections.iter() {
            let flags = section.sh_flags(self.endian);
            let size = section.sh_size(self.endian).into();
            if !flags.contains(elf::SHF_ALLOC) || size == 0 {
                continue;
            }
            if STARTERS.contains(&section.sh_type(self.endian)) {
                let slots = self.entries(section, self.word.into())?;
                slots.for_each(|slot| self.starter(slot));
            }
            // The linker gathers the other code that runs then in sections of
            // these names. They are there still when all symbols are gone.
            let name: &[u8] = match self.name_of(section) {
                b".init" => b"_init",
                b".fini" => b"_fini",
                _ => continue,
            };
            if flags.contains(elf::SHF_EXECINSTR) {
                let address = self.address_of(section);
                self.program.add_start(address, None, Sources::STARTER);
                self.program.add_name(address, name);
            }
        }
        Ok(())
    }

    fn starter(&mut self, slot: u64) {
        let target = match self.program.pointer_at(slot) {
            Some(Pointer::Address(target)) => target,
            _ => self.number_at(slot),
        };
        // Zero or -1 can stand at the end of such a list.
        if self.program.segment_at(target).is_some() {
            self.program.add_start(target, None, Sources::STARTER);
        }
    }

    /// Each entry of a procedure linkage table is a stub of its own, and
    /// nothing in the file points at those that are bound when first called.
    fn stubs(&mut self) -> Result<(), Unreadable> {
        for section in self.sections.iter() {
            let flags = section.sh_flags(self.endian);
            let stub: u64 = section.sh_entsize(self.endian).into();
            let code = flags.contains(elf::SHF_ALLOC) && flags.contains(elf::SHF_EXECINSTR);
            if !code || stub == 0 || !self.name_of(section).starts_with(b".plt") {
                continue;
            }
            // A 32-bit x86 file says that a stub has 4 bytes. None has under
            // 8, and those have 16 as the others do.
            let stub = if stub < 8 { 16 } else { stub };
            for address in self.entries(section, stub as usize)? {
                let end = Some(address.wrapping_add(stub));
                self.program.add_start(address, end, Sources::STUB);
            }
        }
        Ok(())
    }

    fn unwind(&mut self) {
        let find = |name| self.sections.section_by_name(self.endian, name);
        let Some((_, table)) = find(b".eh_frame") else {
            return;
        };
        let address = |name| find(name).map_or(0, |(_, s)| s.sh_addr(self.endian).into());
        let bases = BaseAddresses::default()
            .set_eh_frame(table.sh_addr(self.endian).into())
            .set_text(address(b".text"))
            .set_got(address(b".got"));
        let bytes = table.data(self.endian, self.data).unwrap_or_default();
        for (start, end) in unwind::functions(bytes, self.endian, self.word, &bases) {
            let (start, end) = (self.at(start), self.at(end));
            self.program.add_start(start, Some(end), Sources::UNWIND);
        }
    }
}
