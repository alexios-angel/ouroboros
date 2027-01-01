//! What the loader of an ELF program writes into it before it starts.

use object::Endianness;
use object::elf::{self, Machine, RelocationType};
use object::read::elf::{Crel, FileHeader, SectionHeader, Sym, SymbolTable};

use super::Reader;
use crate::fill::text;
use crate::{Import, Sources, Start, Unreadable};

/// What the loader does for a relocation.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Action {
    /// It puts the address of a symbol there, with a number added.
    Sum,
    /// It puts the address of a symbol there.
    Address,
    /// It puts an address of this program there.
    Relative,
    /// It calls a function of this program, and puts there what that chooses.
    Chosen,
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
        (elf::EM_X86_64, elf::R_X86_64_RELATIVE)
        | (elf::EM_386, elf::R_386_RELATIVE)
        | (elf::EM_AARCH64, elf::R_AARCH64_RELATIVE) => Action::Relative,
        (elf::EM_X86_64, elf::R_X86_64_IRELATIVE)
        | (elf::EM_386, elf::R_386_IRELATIVE)
        | (elf::EM_AARCH64, elf::R_AARCH64_IRELATIVE) => Action::Chosen,
        (elf::EM_X86_64, elf::R_X86_64_COPY)
        | (elf::EM_386, elf::R_386_COPY)
        | (elf::EM_AARCH64, elf::R_AARCH64_COPY) => Action::Copy,
        _ => return None,
    })
}

impl<'data, Elf: FileHeader<Endian = Endianness>> Reader<'data, Elf> {
    /// Read all relocations. `tables` has the symbols they name.
    pub(super) fn relocations(
        &mut self,
        tables: &[SymbolTable<'data, Elf>],
    ) -> Result<(), Unreadable> {
        for section in self.sections.iter() {
            let linked = tables
                .iter()
                .find(|t| t.section() == section.link(self.endian));
            let symbols = linked.copied().unwrap_or_default();
            match section.sh_type(self.endian) {
                elf::SHT_RELA => self.with_numbers(section, &symbols)?,
                elf::SHT_REL => self.without_numbers(section, &symbols)?,
                elf::SHT_RELR => self.packed(section)?,
                _ => {}
            }
        }
        self.program.settle_pointers();
        Ok(())
    }

    /// Relocations that say which number to add.
    fn with_numbers(
        &mut self,
        section: &Elf::SectionHeader,
        symbols: &SymbolTable<'data, Elf>,
    ) -> Result<(), Unreadable> {
        self.table(section)?;
        let list = section.rela(self.endian, self.data)?;
        for entry in list.map_or(&[][..], |(list, _)| list) {
            self.relocate(&Crel::from_rela(entry, self.endian, false), symbols);
        }
        Ok(())
    }

    /// Relocations that add the number which is there already.
    fn without_numbers(
        &mut self,
        section: &Elf::SectionHeader,
        symbols: &SymbolTable<'data, Elf>,
    ) -> Result<(), Unreadable> {
        self.table(section)?;
        let list = section.rel(self.endian, self.data)?;
        for entry in list.map_or(&[][..], |(list, _)| list) {
            let mut entry = Crel::from_rel(entry, self.endian);
            entry.r_addend = self.number_at(self.at(entry.r_offset)).cast_signed();
            self.relocate(&entry, symbols);
        }
        Ok(())
    }

    /// Relocations that say only where an address of this program is.
    fn packed(&mut self, section: &Elf::SectionHeader) -> Result<(), Unreadable> {
        self.table(section)?;
        let slots = section.relr(self.endian, self.data)?;
        for slot in slots.into_iter().flatten() {
            let slot = self.at(slot.into());
            self.point(slot, self.number_at(slot));
        }
        Ok(())
    }

    /// Note what one relocation does.
    fn relocate(&mut self, entry: &Crel, symbols: &SymbolTable<'data, Elf>) {
        let slot = self.at(entry.r_offset);
        let own = entry.r_addend.cast_unsigned();
        let symbol = symbols.symbols().get(entry.r_sym as usize);
        match (action(self.machine, entry.r_type), symbol) {
            (Some(Action::Relative), _) => self.point(slot, own),
            (Some(Action::Chosen), _) => self.choose(slot, own),
            (Some(action), Some(symbol)) => {
                let name = symbols.symbol_name(self.endian, symbol);
                let name = text(name.unwrap_or_default());
                let value: u64 = symbol.st_value(self.endian).into();
                let added = if action == Action::Sum {
                    entry.r_addend
                } else {
                    0
                };
                if action == Action::Copy {
                    self.program.copies.push(slot);
                    self.program.add_name(slot, name);
                } else if symbol.is_undefined(self.endian) {
                    self.program.imports.push(Import {
                        slot,
                        name: name.into(),
                        added,
                        library: None,
                    });
                } else if symbol.st_type() == elf::STT_GNU_IFUNC {
                    self.choose(slot, value);
                } else {
                    self.point(slot, value.wrapping_add_signed(added));
                }
            }
            _ => {}
        }
    }

    /// Note that the loader puts an address of the file into a slot.
    fn point(&mut self, slot: u64, address: u64) {
        let target = self.at(address);
        self.program.pointers.push((slot, target));
    }

    /// Note that the loader puts into a slot what a function of the file gives
    /// back.
    fn choose(&mut self, slot: u64, chooser: u64) {
        let chooser = self.at(chooser);
        let segment = self.program.segment_at(chooser);
        if segment.is_some_and(|segment| segment.executable) {
            self.program.chosen.push((slot, chooser));
            let start = Start::at(chooser, Sources::STARTER);
            self.program.starts.push(start);
        }
    }
}
