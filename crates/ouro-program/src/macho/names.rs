//! The names in a Mach-O file, and which of them are functions.

use object::Endianness;
use object::macho;
use object::read::macho::{MachHeader, Nlist, Section as _};

use super::Reader;
use crate::fill::text;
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
        }
        for symbol in self.symbols.iter() {
            let name = self.symbols.symbol_name(self.endian, symbol);
            let name = own_name(name.unwrap_or_default());
            let placed = !symbol.is_stab() && symbol.n_type().typ() == macho::N_SECT;
            if name.is_empty() || !placed {
                continue;
            }
            let address = symbol.n_value(self.endian).into();
            self.program.add_name(address, name);
            if self.is_code(symbol.n_sect()) {
                let start = Start::at(address, Sources::SYMBOL);
                self.program.starts.push(start);
            }
        }
        Ok(())
    }

    /// Whether a section has instructions. Its number counts from one.
    fn is_code(&self, section: u8) -> bool {
        let at = usize::from(section).checked_sub(1);
        let section = at.and_then(|at| self.sections.get(at));
        let code = macho::S_ATTR_PURE_INSTRUCTIONS | macho::S_ATTR_SOME_INSTRUCTIONS;
        section.is_some_and(|section| section.flags(self.endian).intersects(code))
    }
}
