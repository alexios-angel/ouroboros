//! What the loader of a PE program writes into it before it starts.

use object::LittleEndian as LE;
use object::pe::{self, ImageImportDescriptor};
use object::read::pe::{ImageNtHeaders, ImageThunkData, RelocationBlockIterator};

use super::Reader;
use crate::{Import, Program, Unreadable};

impl<Pe: ImageNtHeaders> Reader<'_, Pe> {
    /// What the program takes from others. The loader reads this list up to an
    /// empty entry, whatever length the file gives it.
    pub(super) fn imports(&mut self) -> Result<(), Unreadable> {
        let Some(table) = self.tables.get(pe::IMAGE_DIRECTORY_ENTRY_IMPORT) else {
            return Ok(());
        };
        let lists: &[ImageImportDescriptor] = self.row(self.at(table.virtual_address.get(LE)));
        let whole =
            |list: &&ImageImportDescriptor| list.name.get(LE) != 0 && list.first_thunk.get(LE) != 0;
        for list in lists.iter().take_while(whole) {
            self.imports_of(list)?;
        }
        self.program.settle_pointers();
        Ok(())
    }

    /// What the program takes from one library.
    fn imports_of(&mut self, list: &ImageImportDescriptor) -> Result<(), Unreadable> {
        let library = self.name_at(list.name.get(LE))?;
        let slots = self.at(list.first_thunk.get(LE));
        // An old linker gives only the slots. They say the names as well, until
        // the loader fills them.
        let entries = match list.original_first_thunk.get(LE) {
            0 => slots,
            entries => self.at(entries),
        };
        let entries: &[Pe::ImageThunkData] = self.row(entries);
        let size = size_of::<Pe::ImageThunkData>();
        let entries = entries.iter().take_while(|entry| entry.raw() != 0);
        for (place, entry) in (0..).step_by(size).zip(entries) {
            self.unread.take(size)?;
            let name = if entry.is_ordinal() {
                // The path of a file has at most 260 letters.
                format!("{library:.260}_Ordinal_{}", entry.ordinal()).into()
            } else {
                // Before the name is a guess where the library has it.
                self.name_at(entry.address() + 2)?.into()
            };
            let library = Some(library.into());
            self.program.imports.push(Import {
                slot: slots.wrapping_add(place),
                name,
                added: 0,
                library,
            });
        }
        Ok(())
    }

    /// Where the program has its own addresses. The loader corrects them when
    /// it puts the program anywhere but at its base, so in the file they are
    /// right for the base.
    pub(super) fn relocations(&mut self) {
        let Some(table) = self.tables.get(pe::IMAGE_DIRECTORY_ENTRY_BASERELOC) else {
            return;
        };
        let (start, size) = table.address_range();
        let bytes: &[u8] = self.row(self.at(start));
        let blocks = RelocationBlockIterator::new(&bytes[..bytes.len().min(size as usize)]);
        let whole = if self.header.is_type_64() {
            pe::IMAGE_REL_BASED_DIR64
        } else {
            pe::IMAGE_REL_BASED_HIGHLOW
        };
        for entry in blocks
            .flatten()
            .flatten()
            .filter(|entry| entry.typ == whole)
        {
            let slot = self.at(entry.virtual_address);
            self.program.pointers.push((slot, self.number_at(slot)));
        }
        self.program.settle_pointers();
    }

    /// Mark the memory that only the loader writes to.
    pub(super) fn seal(&mut self) {
        let Program {
            segments,
            pointers,
            imports,
            ..
        } = &mut self.program;
        let next = |from: u64| {
            let pointer = pointers.get(pointers.partition_point(|p| p.0 < from));
            let import = imports.get(imports.partition_point(|i| i.slot < from));
            pointer
                .map(|p| p.0)
                .into_iter()
                .chain(import.map(|i| i.slot))
                .min()
        };
        for segment in segments {
            let filled =
                next(segment.start).is_some_and(|slot| slot - segment.start < segment.size);
            segment.sealed = filled && !segment.writable;
        }
    }
}
