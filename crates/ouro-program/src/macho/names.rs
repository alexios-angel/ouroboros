//! The names in a Mach-O file, and which of them are functions.

use object::Endianness;
use object::macho;
use object::read::ReadRef;
use object::read::macho::{MachHeader, Nlist, Section as _};

use super::Reader;
use crate::fill::{names_of, text};
use crate::{Sources, Start, Unreadable};

/// A name as its program has it. The compiler puts a `_` before each.
pub(super) fn own_name(name: &[u8]) -> &str {
    let name = text(name);
    name.strip_prefix('_').unwrap_or(name)
}

impl<Mach: MachHeader<Endian = Endianness>> Reader<'_, Mach> {
    pub(super) fn symbols(&mut self) -> Result<(), Unreadable> {
        let table = self.command::<macho::SymtabCommand<_>>(macho::LC_SYMTAB)?;
        if let Some(table) = table {
            self.symbols = table.symbols(self.endian, self.data)?;
            let (start, size) = (table.stroff, table.strsize);
            let (start, size) = (start.get(self.endian), size.get(self.endian));
            let names = self.data.read_bytes_at(start.into(), size.into());
            self.names = names_of(names.unwrap_or_default());
        }
        for symbol in self.symbols.iter() {
            let name = symbol.name(self.endian, self.names);
            let name = own_name(self.unread.name(name.unwrap_or_default())?);
            let placed = !symbol.is_stab() && symbol.n_type().typ() == macho::N_SECT;
            if name.is_empty() || !placed {
                continue;
            }
            let address = symbol.n_value(self.endian).into();
            self.program.add_name(address, name);
            if !self.is_code(symbol.n_sect()) {
                continue;
            }
            let mut said_by = Sources::SYMBOL;
            if symbol.n_type().is_ext() && !symbol.n_type().is_pext() {
                said_by = said_by.with(Sources::EXPORT);
            }
            self.program.starts.push(Start::at(address, said_by));
        }
        Ok(())
    }

    /// Whether the section of a number has instructions. The first is number one.
    fn is_code(&self, number: u8) -> bool {
        let at = usize::from(number).checked_sub(1);
        let section = at.and_then(|at| self.sections.get(at));
        section.is_some_and(|section| self.has_code(section))
    }

    pub(super) fn has_code(&self, section: &Mach::Section) -> bool {
        let code = macho::S_ATTR_PURE_INSTRUCTIONS | macho::S_ATTR_SOME_INSTRUCTIONS;
        section.flags(self.endian).intersects(code)
    }
}
