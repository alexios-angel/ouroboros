//! Where functions start and end, by the table that tells how to leave each of
//! them while it runs. A program keeps it even when every name is taken out,
//! because exceptions need it.

use std::collections::{BTreeMap, HashMap};

use gimli::{BaseAddresses, CallFrameInstruction, CfaRule, CieOrFde, EhFrame, EhFrameHdr};
use gimli::{EndianSlice, FrameDescriptionEntry, RunTimeEndian, UnwindContext, UnwindSection};
use gimli::{Register, Vendor};
use object::{Endian, Endianness};

use crate::fill::Unread;
use crate::{Sources, Start, Unreadable, Unwound};

type Slice<'data> = EndianSlice<'data, RunTimeEndian>;

/// Where the frame of a function is.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Frame {
    /// So many bytes from what a register holds.
    At(Register, i64),
    /// It takes more than that to tell.
    WorkedOut,
}

/// Where most of these frames are. Of two places that are as frequent it is the
/// nearer one, as a function that was just called has put nothing there yet.
fn usual(frames: impl Iterator<Item = Frame>) -> Frame {
    let mut counts = BTreeMap::new();
    for frame in frames {
        if let Frame::At(register, away) = frame {
            *counts.entry((away, register)).or_insert(0) += 1;
        }
    }
    let most = counts.into_iter().rev().max_by_key(|(_, count)| *count);
    most.map_or(Frame::WorkedOut, |((away, register), _)| {
        Frame::At(register, away)
    })
}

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
        // Many of them share a part, and that can be long.
        let mut shared = HashMap::new();
        entries.filter_map(move |entry| {
            let CieOrFde::Fde(part) = entry else {
                return None;
            };
            let function = part.parse(|frame, bases, at| {
                let read = || frame.cie_from_offset(bases, at);
                shared.entry(at).or_insert_with(read).clone()
            });
            let function = function.ok()?;
            (function.len() > early(&function)).then_some(function)
        })
    }

    /// Where the function of an entry starts.
    fn start(&self, entry: &FrameDescriptionEntry<Slice<'data>>) -> u64 {
        self.at(entry.initial_address().wrapping_add(early(entry)))
    }

    /// The start and the end of what each entry is for.
    ///
    /// A compiler moves code that hardly ever runs away from its function, and
    /// gives it an entry of its own. Whoever jumps there has a frame already,
    /// and the entry says so of its first byte. A function that is called finds
    /// the stack as every other one does, and most entries are for functions.
    pub fn starts(&self, unread: &mut Unread) -> Result<Vec<Start>, Unreadable> {
        let mut context = UnwindContext::new();
        let mut entries = Vec::new();
        for entry in self.entries() {
            // What it shares with others is done again for each of them.
            unread.share(entry.cie().entry_len())?;
            let start = Start {
                end: Some(self.at(entry.end_address())),
                ..Start::at(self.start(&entry), Sources::UNWIND)
            };
            entries.push((start, self.frame_at_start(&entry, &mut context)));
        }
        let usual = usual(entries.iter().filter_map(|entry| entry.1));
        for (start, frame) in &mut entries {
            if frame.is_some_and(|frame| frame != usual) {
                start.said_by = start.said_by.with(Sources::PART);
            }
        }
        Ok(entries.into_iter().map(|entry| entry.0).collect())
    }

    /// Where the frame is when the first byte runs that an entry is for. None
    /// where nobody can read it.
    fn frame_at_start(
        &self,
        entry: &FrameDescriptionEntry<Slice<'data>>,
        context: &mut UnwindContext<usize>,
    ) -> Option<Frame> {
        let frame = self.frame();
        let mut rows = entry.rows(&frame, &self.bases, context).ok()?;
        Some(match rows.next_row().ok()??.cfa() {
            CfaRule::RegisterAndOffset { register, offset } => Frame::At(*register, *offset),
            CfaRule::Expression(_) => Frame::WorkedOut,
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
        assert_eq!(starts(&table), [(0, 0x10, Sources::UNWIND)]);
    }

    fn read(table: &Table<'_>) -> Result<Vec<Start>, Unreadable> {
        table.starts(&mut Unread::of(table.bytes))
    }

    /// The start and the end of what each entry is for, and who says so.
    fn starts(table: &Table<'_>) -> Vec<(u64, u64, Sources)> {
        let starts = read(table).unwrap().into_iter();
        starts
            .map(|start| (start.address, start.end.unwrap(), start.said_by))
            .collect()
    }

    #[test]
    fn a_long_part_that_many_entries_share_is_refused() {
        // It says again and again that the frame is where register 7 points.
        let long = [
            &[0x7c, 0x17, 0, 0][..],
            &SHARED[4..],
            &[0x0c, 7, 0].repeat(2000),
        ];
        let table_of = |entries| {
            let mut bytes = long.concat();
            (1..=entries).for_each(|start| add(&mut bytes, (start * 16, 16), &[]));
            bytes
        };
        assert_eq!(read(&table(&table_of(8))).unwrap().len(), 8);
        let again = "it says the same again and again";
        assert_eq!(
            read(&table(&table_of(400))).unwrap_err(),
            Unreadable::Damaged(again.into())
        );
    }

    /// For entries with these instructions, whether only a part of a function
    /// starts there.
    fn parts(entries: &[&[u8]]) -> Vec<bool> {
        // Every function finds the frame four bytes from what register 7 holds.
        let mut bytes = b"\x10\0\0\0\0\0\0\0\x01\0\x01\x7c\x08\x0c\x07\x04\0\0\0\0".to_vec();
        for (start, instructions) in (1..).zip(entries) {
            add(&mut bytes, (start * 0x1000, 0x10), instructions);
        }
        let starts = read(&table(&bytes)).unwrap().into_iter();
        starts.map(|start| start.is_part()).collect()
    }

    #[test]
    fn a_part_of_a_function_starts_with_a_frame() {
        // Register 6 and a number, before and after the first byte.
        let elsewhere = [0x0c, 6, 16];
        let later = [&[0x41][..], &elsewhere].concat();
        let further = [0x0e, 32, 0x41, 0x0e, 4];
        let entries = [&elsewhere[..], &later, &further, &[], &[0x0c, 7, 4]];
        assert_eq!(parts(&entries), [true, false, true, false, false]);
    }

    #[test]
    fn a_frame_that_nobody_can_read_makes_no_part() {
        // One that is worked out, and an instruction that nobody knows.
        let entries = [&[0x0f, 1, 0x50][..], &[0x3f], &[], &[]];
        assert_eq!(parts(&entries), [true, false, false, false]);
        assert_eq!(parts(&entries[..2]), [false; 2], "nobody is called");
    }

    #[test]
    fn a_function_has_the_nearer_one_of_two_frames() {
        let further = &[0x0e, 16][..];
        assert_eq!(parts(&[further, &[]]), [true, false]);
        assert_eq!(parts(&[further, &[], further]), [false, true, false]);
    }

    #[test]
    fn the_entry_of_what_a_signal_returns_to_begins_one_byte_early() {
        let mut bytes = b"\x0c\0\0\0\0\0\0\0\x01S\0\x01\x7c\x08\0\0".to_vec();
        add(&mut bytes, (0x1fff, 0x11), &[]);
        add(&mut bytes, (0x2fff, 1), &[]);
        let table = table(&bytes);
        assert_eq!(starts(&table), [(0x1000, 0x1010, Sources::UNWIND)]);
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
