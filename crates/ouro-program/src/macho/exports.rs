//! What a Mach-O program gives to others, as the loader looks it up.
//!
//! It is a tree of names, in which those that begin alike share their
//! beginning. A file that was stripped may have a name there and nowhere else.

use std::ops::Range;

use object::Endianness;
use object::macho::{self, LinkeditDataCommand};
use object::read::macho::{ExportData, ExportsTrieIterator, MachHeader, Section as _};

use super::Reader;
use super::names::own_name;
use crate::{Sources, Start, Unreadable};

/// Where the program has instructions, the lowest first.
struct Code(Vec<Range<u64>>);

impl Code {
    fn has(&self, address: u64) -> bool {
        let next = self.0.partition_point(|part| part.start <= address);
        let part = next.checked_sub(1).map(|at| &self.0[at]);
        part.is_some_and(|part| part.contains(&address))
    }
}

impl<'data, Mach: MachHeader<Endian = Endianness>> Reader<'data, Mach> {
    /// Read what the program gives to others. The loader does so only when they
    /// ask for it, so what is broken in it is left out.
    pub(super) fn exports(&mut self) -> Result<(), Unreadable> {
        let Some(mut list) = self.export_list()? else {
            return Ok(());
        };
        let code = self.code();
        while let Some(Ok(export)) = Iterator::next(&mut list) {
            // Many names can have one long beginning.
            if self.unread.take(export.name().len()).is_err() {
                break;
            }
            let is_place = export.flags().kind() != macho::EXPORT_SYMBOL_FLAGS_KIND_ABSOLUTE;
            let name = own_name(export.name()).to_owned();
            match export.data() {
                ExportData::Regular { address } if is_place => self.export(*address, name, &code),
                ExportData::StubAndResolver {
                    stub_address,
                    resolver_address,
                } => {
                    self.export(*stub_address, name, &code);
                    let chooser = self.program.base.wrapping_add(*resolver_address);
                    self.start(chooser, Sources::STARTER, &code);
                }
                _ => {}
            }
        }
        Ok(())
    }

    /// The list in the command that a newer file has for it alone, or in the
    /// one that an older file has for all lists.
    fn export_list(&self) -> Result<Option<ExportsTrieIterator<'data>>, Unreadable> {
        let own = self.command::<LinkeditDataCommand<_>>(macho::LC_DYLD_EXPORTS_TRIE)?;
        let list = match (own, self.lists()?) {
            (Some(own), _) => own.exports_trie(self.endian, self.data)?,
            (None, Some(lists)) => lists.exports_trie(self.endian, self.data)?,
            (None, None) => return Ok(None),
        };
        Ok(Some(list))
    }

    fn code(&self) -> Code {
        let parts = self.sections.iter().filter(|part| self.has_code(part));
        let parts = parts.map(|section| {
            let start: u64 = section.addr(self.endian).into();
            start..start.saturating_add(section.size(self.endian).into())
        });
        let mut parts: Vec<_> = parts.collect();
        parts.sort_by_key(|part| part.start);
        Code(parts)
    }

    /// Note that others may ask for what is so far from the base.
    fn export(&mut self, place: u64, name: String, code: &Code) {
        let address = self.program.base.wrapping_add(place);
        self.program.add_name(address, name);
        self.start(address, Sources::EXPORT, code);
    }

    fn start(&mut self, address: u64, said_by: Sources, code: &Code) {
        if code.has(address) {
            self.program.starts.push(Start::at(address, said_by));
        }
    }
}
