//! What the loader of a Mach-O program writes into it before it starts.
//!
//! One table names the symbols that code goes through. All of it is in two
//! lists in an older file, and in chains through the memory in a newer one.

use object::macho::{self, DyldInfoCommand, IndirectSymbol, LinkeditDataCommand};
use object::read::SymbolIndex;
use object::read::macho::{
    DyldChainedSegment, Fixup, MachHeader, Nlist, Section as _, Segment as _,
};
use object::{Endianness, U32};

use super::Reader;
use super::names::own_name;
use crate::fill::number;
use crate::{Import, Sources, Start, Unreadable};

impl<'data, Mach: MachHeader<Endian = Endianness>> Reader<'data, Mach> {
    /// The slots for what others have, and the stubs that jump through them. A
    /// table has the symbol of each.
    pub(super) fn slots(&mut self) -> Result<(), Unreadable> {
        let table = self.command::<macho::DysymtabCommand<_>>(macho::LC_DYSYMTAB)?;
        let Some(table) = table else {
            return Ok(());
        };
        let table = table.indirect_symbols(self.endian, self.data)?;
        for section in self.sections.clone() {
            let entries = section.indirect_symbols(self.endian, table)?;
            self.unread.take(size_of_val(entries))?;
            self.slots_of(section, entries)?;
        }
        Ok(())
    }

    /// The slots or the stubs of a section, with an entry of the table for each.
    fn slots_of(
        &mut self,
        section: &Mach::Section,
        entries: &[U32<Endianness, IndirectSymbol>],
    ) -> Result<(), Unreadable> {
        let start: u64 = section.addr(self.endian).into();
        let stub = section.symbol_stub_size(self.endian);
        let size = if stub == 0 {
            Mach::pointer_size().into()
        } else {
            stub
        };
        for (place, entry) in (0..).step_by(size as usize).zip(entries) {
            let Some((name, own)) = self.symbol_for(entry.get(self.endian)) else {
                continue;
            };
            let name = self.unread.name(name)?;
            let address = start.wrapping_add(place);
            if stub > 0 {
                self.stub(address, address.wrapping_add(size.into()), name);
            } else if !own {
                self.import(address, name, 0);
            }
        }
        Ok(())
    }

    /// The name of the symbol that an entry is for, and whether the program has
    /// it itself. Then the loader puts an address of the program there, as the
    /// lists below say.
    fn symbol_for(&self, entry: IndirectSymbol) -> Option<(&'data [u8], bool)> {
        let index = SymbolIndex(entry.index()? as usize);
        let symbol = self.symbols.symbol(index).ok()?;
        let name = symbol.name(self.endian, self.names).ok()?;
        Some((name, symbol.n_type().typ() == macho::N_SECT))
    }

    fn import(&mut self, slot: u64, name: &'data [u8], added: i64) {
        self.program.imports.push(Import {
            slot,
            name: own_name(name).into(),
            added,
            library: None,
        });
    }

    fn stub(&mut self, start: u64, end: u64, name: &'data [u8]) {
        self.program.add_name(start, own_name(name));
        self.program.starts.push(Start {
            end: Some(end),
            ..Start::at(start, Sources::STUB)
        });
    }

    pub(super) fn lists(&self) -> Result<Option<&'data DyldInfoCommand<Endianness>>, Unreadable> {
        let lists = self.command(macho::LC_DYLD_INFO_ONLY)?;
        Ok(lists.or(self.command(macho::LC_DYLD_INFO)?))
    }

    /// The older list of the slots with addresses of the program. In the file
    /// they are right for its base.
    pub(super) fn rebases(&mut self) -> Result<(), Unreadable> {
        let Some(lists) = self.lists()? else {
            return Ok(());
        };
        for rebase in lists.rebases(self.endian, self.data, Mach::pointer_size())? {
            let rebase = rebase?;
            let slot = self.slot(rebase.segment_index.into(), rebase.segment_offset)?;
            let held = self
                .program
                .bytes_at(slot)
                .get(..Mach::pointer_size().into());
            let target = number(held.unwrap_or_default(), self.endian);
            self.program.pointers.push((slot, target));
        }
        Ok(())
    }

    /// The older list of the slots for what others have. There is one more, of
    /// names that several programs can have. What this one has of them itself
    /// is in the list above, and the rest is in this one too.
    pub(super) fn binds(&mut self) -> Result<(), Unreadable> {
        let Some(lists) = self.lists()? else {
            return Ok(());
        };
        let (endian, data, size) = (self.endian, self.data, Mach::pointer_size());
        let first = lists.binds(endian, data, size)?;
        for bind in first.chain(lists.lazy_binds(endian, data, size)?) {
            let bind = bind?;
            let slot = self.slot(bind.segment_index.into(), bind.segment_offset)?;
            let name = self.unread.name(bind.symbol)?;
            self.import(slot, name, bind.addend);
        }
        Ok(())
    }

    /// The address of a slot that is so far into a segment.
    fn slot(&mut self, segment: usize, offset: u64) -> Result<u64, Unreadable> {
        self.unread.take(Mach::pointer_size().into())?;
        let segment = self.segments.get(segment);
        let segment = segment.filter(|segment| offset < segment.vmsize(self.endian).into());
        let outside = || Unreadable::Damaged("a pointer is outside of its segment".into());
        let start: u64 = segment.ok_or_else(outside)?.vmaddr(self.endian).into();
        Ok(start.wrapping_add(offset))
    }

    /// The newer form: a slot also says how far away the next one is.
    pub(super) fn chains(&mut self) -> Result<(), Unreadable> {
        let table = self.command::<LinkeditDataCommand<_>>(macho::LC_DYLD_CHAINED_FIXUPS)?;
        let Some(table) = table else {
            return Ok(());
        };
        let table = table.chained_fixups(self.endian, self.data)?;
        let mut names = Vec::new();
        for import in table.imports(self.endian)? {
            let import = import?;
            names.push((self.unread.name(import.name)?, import.addend));
        }
        for chains in table.segments(self.endian)? {
            self.chains_of(&chains?, &names)?;
        }
        Ok(())
    }

    /// The slots of one segment, given the names that they can ask for.
    fn chains_of(
        &mut self,
        chains: &DyldChainedSegment<'data, Endianness>,
        names: &[(&'data [u8], i64)],
    ) -> Result<(), Unreadable> {
        let (base, index) = (self.program.base, chains.index() as usize);
        let segment = self.segments.get(index);
        let bytes = segment.and_then(|segment| segment.data(self.endian, self.data).ok());
        for fixup in chains.fixups(self.endian, base, bytes.unwrap_or_default()) {
            let (offset, fixup) = fixup?;
            let slot = self.slot(index, offset)?;
            match fixup {
                Fixup::Rebase(to) => {
                    let to = base.wrapping_add(to.target_offset);
                    self.program.pointers.push((slot, to));
                }
                Fixup::Bind(to) => {
                    let (name, added) = numbered(names, to.ordinal)?;
                    let name = self.unread.name(name)?;
                    self.import(slot, name, added.wrapping_add(to.addend.into()));
                }
                _ => {}
            }
        }
        Ok(())
    }
}

/// The name with a number.
fn numbered<Name: Copy>(names: &[Name], number: u32) -> Result<Name, Unreadable> {
    let name = names.get(number as usize).copied();
    name.ok_or_else(|| Unreadable::Damaged("a slot is for a name that is not there".into()))
}
