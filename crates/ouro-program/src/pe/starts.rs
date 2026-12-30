//! Where functions start in a PE program that nothing gives a name: what the
//! system calls, and what the table for exceptions says.

use object::LittleEndian as LE;
use object::pe::{self, ImageRuntimeFunctionEntry};
use object::read::pe::{ImageNtHeaders, ImageThunkData};

use super::Reader;
use crate::{Sources, Start};

/// Set for a part of a function that goes on from another one.
const CHAINED: u8 = 4 << 3;

impl<Pe: ImageNtHeaders> Reader<'_, Pe> {
    /// The functions that the system calls before the program starts, and for
    /// each of its threads.
    pub(super) fn starters(&mut self) {
        let Some(table) = self.tables.get(pe::IMAGE_DIRECTORY_ENTRY_TLS) else {
            return;
        };
        // It has the two ends of a piece of memory, an index, and then where the
        // list of the functions is.
        let table: &[Pe::ImageThunkData] = self.row(self.at(table.virtual_address.get(LE)));
        let Some(list) = table.get(3) else {
            return;
        };
        let list: &[Pe::ImageThunkData] = self.row(list.raw());
        let functions = list.iter().map(|function| function.raw());
        for function in functions.take_while(|function| *function != 0) {
            if self.program.segment_at(function).is_some() {
                let start = Start::at(function, Sources::STARTER);
                self.program.starts.push(start);
            }
        }
    }

    /// The functions that the table for exceptions names. Only a program for
    /// x86-64 has it in this form.
    pub(super) fn unwind(&mut self) {
        let table = self.tables.get(pe::IMAGE_DIRECTORY_ENTRY_EXCEPTION);
        let machine = self.header.file_header().machine.get(LE);
        let Some(table) = table.filter(|_| machine == pe::IMAGE_FILE_MACHINE_AMD64) else {
            return;
        };
        let (start, size) = table.address_range();
        let entries: &[ImageRuntimeFunctionEntry] = self.row(self.at(start));
        for entry in entries
            .iter()
            .take(size as usize / size_of::<ImageRuntimeFunctionEntry>())
        {
            let start = entry.begin_address.get(LE);
            let info = self.at(entry.unwind_info_address_or_data.get(LE));
            let info = self.row::<u8>(info).first();
            if info.is_some_and(|info| info & CHAINED == 0) {
                self.program.starts.push(Start {
                    end: Some(self.at(entry.end_address.get(LE))),
                    ..Start::at(self.at(start), Sources::UNWIND)
                });
            }
        }
    }
}
