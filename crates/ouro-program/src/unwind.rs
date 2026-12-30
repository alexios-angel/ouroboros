//! Where functions start and end, by the table that tells how to leave each of
//! them while it runs. A program keeps it even when every name is taken out,
//! because exceptions need it.

use gimli::{BaseAddresses, CallFrameInstruction, CieOrFde, EhFrame, EhFrameHdr, EndianSlice};
use gimli::{FrameDescriptionEntry, RunTimeEndian, UnwindSection, Vendor};
use object::{Endian, Endianness};

use crate::Unwound;

type Slice<'data> = EndianSlice<'data, RunTimeEndian>;

/// How many bytes an entry begins before its function.
///
/// Whoever looks for a caller looks one byte before the address that a call
/// returns to. A signal has no such call, so the entry of what it returns to
/// begins one byte early.
fn early(entry: &FrameDescriptionEntry<Slice<'_>>) -> u64 {
    u64::from(entry.cie().is_signal_trampoline())
}

fn order(endian: Endianness) -> RunTimeEndian {
    if endian.is_big_endian() {
        RunTimeEndian::Big
    } else {
        RunTimeEndian::Little
    }
}

/// Where the table is, by the header of the form of `.eh_frame_hdr` that is at
/// an address of the file.
pub(crate) fn place(header: &[u8], address: u64, endian: Endianness, word: u8) -> Option<u64> {
    let bases = BaseAddresses::default().set_eh_frame_hdr(address);
    let header = EhFrameHdr::new(header, order(endian)).parse(&bases, word);
    header.ok()?.eh_frame_ptr().direct().ok()
}

/// A table of the form of `.eh_frame`.
#[derive(Debug)]
pub(crate) struct Table<'data> {
    pub bytes: &'data [u8],
    pub endian: Endianness,
    /// How many bytes an address has.
    pub word: u8,
    /// Whose processor it is: some have instructions of their own.
    pub vendor: Vendor,
    /// Where the file has the parts that the entries count from.
    pub bases: BaseAddresses,
    /// What the program adds to an address of the file.
    pub base: u64,
}

impl<'data> Table<'data> {
    fn frame(&self) -> EhFrame<Slice<'data>> {
        let mut frame = EhFrame::new(self.bytes, order(self.endian));
        frame.set_address_size(self.word);
        frame.set_vendor(self.vendor);
        frame
    }

    /// The address of the program for one of the table.
    fn at(&self, address: u64) -> u64 {
        let address = self.base.wrapping_add(address);
        if self.word == 4 {
            address & u64::from(u32::MAX)
        } else {
            address
        }
    }

    /// The entries of functions, in the order of the table.
    ///
    /// Nothing is loaded by this table, so a program runs with a broken one:
    /// what comes after the break is left out.
    fn entries(&self) -> impl Iterator<Item = FrameDescriptionEntry<Slice<'data>>> {
        let mut entries = self.frame().entries(&self.bases);
        let entries = std::iter::from_fn(move || entries.next().ok().flatten());
        entries.filter_map(|entry| {
            let CieOrFde::Fde(part) = entry else {
                return None;
            };
            let function = part.parse(EhFrame::cie_from_offset).ok()?;
            (function.len() > early(&function)).then_some(function)
        })
    }

    /// Where the function of an entry starts.
    fn start(&self, entry: &FrameDescriptionEntry<Slice<'data>>) -> u64 {
        self.at(entry.initial_address().wrapping_add(early(entry)))
    }

    /// The start and the end of each function.
    pub fn functions(&self) -> impl Iterator<Item = (u64, u64)> {
        self.entries().map(|entry| {
            let end = self.at(entry.end_address());
            (self.start(&entry), end)
        })
    }

    /// The entries, and which of them are the last of their object files.
    ///
    /// An assembler fills up the last entry of an object file to eight bytes
    /// and all others to four. One with four bytes to spare is a last one, but
    /// not where the linker filled up the whole table.
    pub fn unwound(&self) -> Vec<Unwound> {
        let mut to_four = 0;
        let entries = self.entries().map(|entry| {
            // The four bytes that say how long it is do not count themselves.
            to_four += usize::from(entry.entry_len() % 8 == 0);
            Unwound {
                start: self.start(&entry),
                shared: entry.cie().offset(),
                last: self.filling(&entry) >= 4,
            }
        });
        let mut entries: Vec<Unwound> = entries.collect();
        if to_four * 8 < entries.len() {
            for entry in &mut entries {
                entry.last = false;
            }
        }
        entries
    }

    /// How many bytes at the end of an entry say nothing.
    fn filling(&self, entry: &FrameDescriptionEntry<Slice<'data>>) -> usize {
        let frame = self.frame();
        let mut instructions = entry.instructions(&frame, &self.bases);
        let mut filling = 0;
        loop {
            match instructions.next() {
                Ok(Some(CallFrameInstruction::Nop)) => filling += 1,
                Ok(Some(_)) => filling = 0,
                Ok(None) => return filling,
                Err(_) => return 0,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What the entries share: how long it is, that it is no entry, and how an
    /// entry is written. It says nothing of how wide an address is.
    const SHARED: &[u8] = b"\x0c\0\0\0\0\0\0\0\x01\0\x01\x7c\x08\0\0\0";
    /// An instruction with an operand of one byte.
    const MOVE: [u8; 2] = [0x0e, 16];

    /// Add an entry: how long it is, how far back the shared part is, where a
    /// function starts and how long that is, and what to do.
    fn add(table: &mut Vec<u8>, (start, length): (u32, u32), instructions: &[u8]) {
        let size = 12 + instructions.len() as u32;
        let back = table.len() as u32 + 4;
        table.extend([size, back, start, length].map(u32::to_le_bytes).concat());
        table.extend(instructions);
    }

    fn table(bytes: &[u8]) -> Table<'_> {
        Table {
            bytes,
            endian: Endianness::Little,
            word: 4,
            vendor: Vendor::Default,
            bases: BaseAddresses::default(),
            base: 0xffff_f000,
        }
    }

    /// Which entries with these instructions are the last of their files.
    fn last(entries: &[&[u8]]) -> Vec<bool> {
        let mut bytes = SHARED.to_vec();
        for (start, instructions) in (1..).zip(entries) {
            add(&mut bytes, (start * 0x1000, 0x10), instructions);
        }
        let table = table(&bytes);
        table.unwound().iter().map(|entry| entry.last).collect()
    }

    #[test]
    fn a_table_is_read_as_far_as_it_goes() {
        let mut bytes = SHARED.to_vec();
        add(&mut bytes, (0x1000, 0x10), &[]);
        add(&mut bytes, (0x2000, 0), &[]);
        add(&mut bytes, (0x3000, 0x10), &[]);
        let table = table(&bytes[..bytes.len() - 1]);
        assert_eq!(table.functions().collect::<Vec<_>>(), [(0, 0x10)]);
    }

    #[test]
    fn the_entry_of_what_a_signal_returns_to_begins_one_byte_early() {
        let mut bytes = b"\x0c\0\0\0\0\0\0\0\x01S\0\x01\x7c\x08\0\0".to_vec();
        add(&mut bytes, (0x1fff, 0x11), &[]);
        add(&mut bytes, (0x2fff, 1), &[]);
        let table = table(&bytes);
        assert_eq!(table.functions().collect::<Vec<_>>(), [(0x1000, 0x1010)]);
        assert_eq!(table.unwound()[0].start, 0x1000);
    }

    #[test]
    fn the_last_entry_of_an_object_file_has_four_bytes_to_spare() {
        let to_four = [&MOVE[..], &[0; 2]].concat();
        let to_eight = [&MOVE[..], &[0; 6]].concat();
        let between = [&[0; 6][..], &MOVE].concat();
        // An expression of six bytes that are all zero.
        let operand = [0x0f, 6, 0, 0, 0, 0, 0, 0];
        let unknown = [0x3f, 0, 0, 0, 0, 0, 0, 0];
        let entries = [&to_four[..], &to_eight, &[], &[0; 4]];
        assert_eq!(last(&entries), [false, true, false, true]);
        let entries = [&to_four[..], &between, &operand, &unknown];
        assert_eq!(last(&entries), [false; 4]);
    }

    #[test]
    fn a_table_that_the_linker_filled_up_says_nothing_of_files() {
        let to_eight = [&MOVE[..], &[0; 6]].concat();
        let mut entries = vec![&to_eight[..]; 8];
        assert_eq!(last(&entries), [false; 8]);
        entries[0] = &[0; 4];
        assert_eq!(last(&entries), [true; 8]);
        entries.push(&to_eight);
        assert_eq!(last(&entries), [false; 9]);
    }
}
