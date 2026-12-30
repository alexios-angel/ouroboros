//! Where functions start in an ELF program, by all that says so but symbols.

use gimli::BaseAddresses;
use object::Endianness;
use object::elf;
use object::read::elf::{FileHeader, SectionHeader};

use super::Reader;
use crate::{Pointer, Sources, Start, Unreadable, unwind};

/// The sections of pointers to what runs before `main` and after it.
const STARTERS: [elf::SectionType; 3] = [
    elf::SHT_PREINIT_ARRAY,
    elf::SHT_INIT_ARRAY,
    elf::SHT_FINI_ARRAY,
];

impl<Elf: FileHeader<Endian = Endianness>> Reader<'_, Elf> {
    /// The functions that run before `main` and after it.
    pub(super) fn starters(&mut self) -> Result<(), Unreadable> {
        for section in self.sections.iter() {
            if self.is_memory(section) && STARTERS.contains(&section.sh_type(self.endian)) {
                let slots = self.entries(section, self.word.into())?;
                slots.for_each(|slot| self.starter(slot));
            }
        }
        // The linker gathers the other code that runs then in sections of
        // these names. They are there still when all symbols are gone.
        self.gathered(b".init", "_init");
        self.gathered(b".fini", "_fini");
        Ok(())
    }

    fn starter(&mut self, slot: u64) {
        let target = match self.program.pointer_at(slot) {
            Some(Pointer::Address(target)) => target,
            _ => self.number_at(slot),
        };
        // Zero or -1 can stand at the end of such a list.
        if self.program.segment_at(target).is_some() {
            let start = Start::at(target, Sources::STARTER);
            self.program.starts.push(start);
        }
    }

    fn gathered(&mut self, section: &[u8], name: &'static str) {
        let found = self.sections.section_by_name(self.endian, section);
        if let Some((_, section)) = found.filter(|(_, section)| self.is_code(section)) {
            let address = self.address_of(section);
            let start = Start::at(address, Sources::STARTER);
            self.program.starts.push(start);
            self.program.add_name(address, name);
        }
    }

    /// Each entry of a procedure linkage table is a stub of its own, and
    /// nothing in the file points at those that are bound when first called.
    pub(super) fn stubs(&mut self) -> Result<(), Unreadable> {
        for section in self.sections.iter() {
            let stub: u64 = section.sh_entsize(self.endian).into();
            let stubs = self.is_code(section) && self.name_of(section).starts_with(b".plt");
            if !stubs || stub == 0 {
                continue;
            }
            // A 32-bit x86 file says that a stub has 4 bytes. None has under
            // 8, and those have 16 as the others do.
            let stub = if stub < 8 { 16 } else { stub };
            let starts = self.entries(section, stub as usize)?.map(|at| Start {
                end: Some(at.wrapping_add(stub)),
                ..Start::at(at, Sources::STUB)
            });
            self.program.starts.extend(starts);
        }
        Ok(())
    }

    /// The functions that the table for exceptions names.
    pub(super) fn unwind(&mut self) {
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
            self.program.starts.push(Start {
                end: Some(end),
                ..Start::at(start, Sources::UNWIND)
            });
        }
    }
}
