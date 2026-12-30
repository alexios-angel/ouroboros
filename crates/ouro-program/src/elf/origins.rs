//! Which source files an ELF file names, and what came from each.
//!
//! A linker puts the symbols that no other program may see behind the name of
//! the source file that they are from.

use object::Endianness;
use object::elf;
use object::read::elf::{FileHeader, Sym, SymbolTable};

use super::Reader;
use super::names::is_mark;
use crate::Origin;
use crate::fill::text;

/// What a symbol says: an address, the source file of what is there, and
/// whether nobody else can name it.
type Told = (u64, Option<u32>, bool);

impl<'data, Elf: FileHeader<Endian = Endianness>> Reader<'data, Elf> {
    pub(super) fn origins(&mut self, tables: &[SymbolTable<'data, Elf>]) {
        let mut told = Vec::new();
        let mut file = None;
        let symbols = tables.iter().flat_map(|t| t.iter().map(move |s| (t, s)));
        for (table, symbol) in symbols {
            // The other names can be long, and nothing here asks for them.
            let is_asked = [elf::STT_FILE, elf::STT_NOTYPE].contains(&symbol.st_type());
            let name = is_asked.then(|| table.symbol_name(self.endian, symbol));
            let name = name.and_then(Result::ok).unwrap_or_default();
            if symbol.st_type() == elf::STT_FILE {
                // What stands behind an empty name is of many files.
                let files = &mut self.program.source_files;
                file = (!name.is_empty()).then_some(files.len() as u32);
                files.extend(file.map(|_| text(name)));
            } else if self.is_place(symbol) && !is_mark(name) {
                told.push(self.told(symbol, file));
            }
        }
        told.sort_unstable();
        let places = told.chunk_by(|one, other| one.0 == other.0);
        self.program.origins.extend(places.filter_map(origin));
    }

    fn told(&self, symbol: &Elf::Sym, file: Option<u32>) -> Told {
        let is_local = symbol.st_bind() == elf::STB_LOCAL;
        // What other files could name before they were linked is hidden.
        let is_own = is_local && symbol.st_visibility() == elf::STV_DEFAULT;
        let address = self.at(symbol.st_value(self.endian).into());
        (address, file.filter(|_| is_local), is_own)
    }
}

/// Where something came from, by all symbols that lead to it. None where they
/// do not agree: a linker may put functions with the same code at one place.
fn origin(told: &[Told]) -> Option<(u64, Origin)> {
    let (address, file, _) = *told.last()?;
    let file = file?;
    let origin = Origin {
        file,
        is_own: told.iter().all(|(.., is_own)| *is_own),
    };
    let is_agreed = told
        .iter()
        .all(|(_, other, _)| other.is_none_or(|other| other == file));
    is_agreed.then_some((address, origin))
}
