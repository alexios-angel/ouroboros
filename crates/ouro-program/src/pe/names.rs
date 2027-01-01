//! The names in a PE file, and which of them are functions.

use std::borrow::Cow;
use std::collections::HashMap;

use object::LittleEndian as LE;
use object::pe::{self, ImageExportDirectory, ImageSymbol};
use object::read::coff::Symbol;
use object::read::pe::{ImageNtHeaders, SymbolTable};
use object::{U16, U32};

use super::Reader;
use crate::fill::text;
use crate::{Sources, Start, Unreadable};

fn is_function(symbol: &ImageSymbol) -> bool {
    symbol.derived_type() == pe::IMAGE_SYM_DTYPE_FUNCTION
}

impl<'data, Pe: ImageNtHeaders> Reader<'data, Pe> {
    /// What the program gives to others. The loader reads this only when they
    /// ask for it, so what is broken in it is left out.
    pub(super) fn exports(&mut self) -> Result<(), Unreadable> {
        let Some(table) = self.tables.get(pe::IMAGE_DIRECTORY_ENTRY_EXPORT) else {
            return Ok(());
        };
        let (start, size) = table.address_range();
        let Some(head) = self.row::<ImageExportDirectory>(self.at(start)).first() else {
            return Ok(());
        };
        let names = self.export_names(head)?;
        let places: &[U32<LE>] = self.row(self.at(head.address_of_functions.get(LE)));
        for (index, place) in (0..head.number_of_functions.get(LE)).zip(places) {
            let place = place.get(LE);
            // A place in the table itself is the name of what another has.
            if place == 0 || place.wrapping_sub(start) < size {
                continue;
            }
            // Others ask for one that has no name by its number.
            let number = head.base.get(LE).wrapping_add(index);
            let name = names.get(&index).copied().map(Cow::Borrowed);
            let name = name.unwrap_or_else(|| format!("ordinal_{number}").into());
            self.export(self.at(place), name);
        }
        Ok(())
    }

    /// The name of each place that has one, by its index in the list of places.
    fn export_names(
        &mut self,
        head: &ImageExportDirectory,
    ) -> Result<HashMap<u32, &'data str>, Unreadable> {
        let count = head.number_of_names.get(LE) as usize;
        let names: &[U32<LE>] = self.row(self.at(head.address_of_names.get(LE)));
        let places: &[U16<LE>] = self.row(self.at(head.address_of_name_ordinals.get(LE)));
        let named = places.iter().zip(names).take(count);
        named
            .map(|(place, name)| Ok((place.get(LE).into(), self.name_at(name.get(LE))?)))
            .collect()
    }

    fn export(&mut self, address: u64, name: Cow<'data, str>) {
        self.program.add_name(address, name);
        // Nothing says whether it is a function, but only code is where the
        // program may run.
        let segment = self.program.segment_at(address);
        if segment.is_some_and(|segment| segment.executable) {
            let start = Start::at(address, Sources::SYMBOL.with(Sources::EXPORT));
            self.program.starts.push(start);
        }
    }

    /// The names that a linker for other systems leaves in the file.
    pub(super) fn symbols(&mut self, table: &SymbolTable<'data>) -> Result<(), Unreadable> {
        for (_, symbol) in table.iter() {
            let named = match symbol.storage_class() {
                pe::IMAGE_SYM_CLASS_EXTERNAL => true,
                pe::IMAGE_SYM_CLASS_STATIC => is_function(symbol),
                _ => false,
            };
            let name = symbol.name(self.names).unwrap_or_default();
            let name = text(self.unread.name(name)?);
            // A name with a dot in front is that of a section.
            if named && !name.is_empty() && !name.starts_with('.') {
                self.symbol(symbol, name);
            }
        }
        Ok(())
    }

    fn symbol(&mut self, symbol: &ImageSymbol, name: &'data str) {
        let address = symbol.address(self.program.base, &self.sections);
        let Some(address) = address.ok().flatten() else {
            return;
        };
        self.program.add_name(address, name);
        if is_function(symbol) {
            let start = Start::at(address, Sources::SYMBOL);
            self.program.starts.push(start);
        }
    }
}
