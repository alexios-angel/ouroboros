//! Where functions start in an ELF program that no symbol and no stub names:
//! what the system calls, and what the table for exceptions says.

use gimli::{BaseAddresses, Vendor};
use object::Endianness;
use object::elf;
use object::read::elf::{FileHeader, SectionHeader};

use super::Reader;
use crate::unwind::Table;
use crate::{Pointer, Sources, Start, Unreadable};

/// The sections of pointers to what runs before `main` and after it.
const STARTERS: [elf::SectionType; 3] = [
    elf::SHT_PREINIT_ARRAY,
    elf::SHT_INIT_ARRAY,
    elf::SHT_FINI_ARRAY,
];

/// Whose instructions the table for exceptions has.
fn vendor(machine: elf::Machine) -> Vendor {
    if machine == elf::EM_AARCH64 {
        Vendor::AArch64
    } else {
        Vendor::Default
    }
}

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
        if let Some((_, section)) = found {
            let address = self.address_of(section);
            let start = Start::at(address, Sources::STARTER);
            self.program.starts.push(start);
            self.program.add_name(address, name);
        }
    }

    /// The functions that the table for exceptions names.
    pub(super) fn unwind(&mut self) {
        let find = |name| self.sections.section_by_name(self.endian, name);
        let Some((_, section)) = find(b".eh_frame") else {
            return;
        };
        let address = |name| find(name).map_or(0, |(_, s)| s.sh_addr(self.endian).into());
        let bases = BaseAddresses::default()
            .set_eh_frame(section.sh_addr(self.endian).into())
            .set_text(address(b".text"))
            .set_got(address(b".got"));
        let table = Table {
            bytes: section.data(self.endian, self.data).unwrap_or_default(),
            endian: self.endian,
            word: self.word,
            vendor: vendor(self.machine),
            bases,
            base: self.program.base,
        };
        let starts = table.functions().map(|(start, end)| Start {
            end: Some(end),
            ..Start::at(start, Sources::UNWIND)
        });
        self.program.starts.extend(starts);
        self.program.unwind = Some(table);
    }
}
