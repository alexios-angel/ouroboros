//! Where functions start in a Mach-O program that nothing gives a name: the
//! list that the linker makes of all of them, and what the system calls.

use object::Endianness;
use object::macho;
use object::read::macho::{MachHeader, Section as _};

use super::Reader;
use crate::fill::number;
use crate::{Pointer, Sources, Start, Unreadable};

impl<Mach: MachHeader<Endian = Endianness>> Reader<'_, Mach> {
    pub(super) fn listed(&mut self) -> Result<(), Unreadable> {
        let list = self.command::<macho::LinkeditDataCommand<_>>(macho::LC_FUNCTION_STARTS)?;
        let Some(list) = list else {
            return Ok(());
        };
        for address in list.function_starts(self.endian, self.data, self.program.base)? {
            let start = Start::at(address?, Sources::LIST);
            self.program.starts.push(start);
        }
        Ok(())
    }

    /// The functions that run before the program starts and when it ends. A
    /// section of some kinds is a list of them.
    pub(super) fn starters(&mut self) -> Result<(), Unreadable> {
        for section in self.sections.clone() {
            let start = section.addr(self.endian).into();
            let list = self.program.bytes_at(start);
            let functions = match section.section_type(self.endian) {
                macho::S_MOD_INIT_FUNC_POINTERS | macho::S_MOD_TERM_FUNC_POINTERS => {
                    self.by_pointers(start, list)
                }
                macho::S_INIT_FUNC_OFFSETS => self.by_offsets(list),
                _ => continue,
            };
            self.unread.take(list.len())?;
            let functions = functions.into_iter();
            let starts = functions.map(|at| Start::at(at, Sources::STARTER));
            self.program.starts.extend(starts);
        }
        Ok(())
    }

    /// The functions of a list of pointers.
    fn by_pointers(&self, start: u64, list: &[u8]) -> Vec<u64> {
        let places = (0..list.len()).step_by(Mach::pointer_size().into());
        let slots = places.map(|place| start.wrapping_add(place as u64));
        let functions = slots.filter_map(|slot| match self.program.pointer_at(slot) {
            Some(Pointer::Address(function)) => Some(function),
            _ => None,
        });
        functions.collect()
    }

    /// The functions of a newer list. It says how far each is from the base.
    fn by_offsets(&self, list: &[u8]) -> Vec<u64> {
        let (ways, _) = list.as_chunks::<4>();
        let ways = ways.iter().map(|way| number(way, self.endian));
        ways.map(|way| self.program.base.wrapping_add(way))
            .collect()
    }
}
