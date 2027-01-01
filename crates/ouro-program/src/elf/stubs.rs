//! The stubs through which an ELF program calls what others have. The linker
//! writes them: a few instructions each, which jump to the address in a slot.
//! The loader fills the slot, so a stub goes by the name of what comes there.
//! That can be a function of the program itself, if others may have one in its
//! place. Such a stub is no function: who calls it calls that one.

use std::borrow::Cow;

use object::Endianness;
use object::elf;
use object::read::elf::{FileHeader, SectionHeader};

use super::Reader;
use crate::{Pointer, Sources, Start, Unreadable};

/// The four bytes after an instruction that begins so, as a number.
fn number_of(code: &[u8], instruction: [u8; 2]) -> Option<i32> {
    let number = code.strip_prefix(&instruction)?.first_chunk()?;
    Some(i32::from_le_bytes(*number))
}

/// The code of a stub for x86 from its jump on.
fn jump(stub: &[u8]) -> &[u8] {
    // Before it can stand a mark that jumps may lead here, for 64 or 32 bits,
    // the number of the slot, and a prefix that keeps the bounds of arrays.
    let marks = [
        (&b"\xf3\x0f\x1e\xfa"[..], 0),
        (b"\xf3\x0f\x1e\xfb", 0),
        (b"\x41\xbb", 4),
        (b"\xf2", 0),
    ];
    marks.iter().fold(stub, |code, (mark, number)| {
        let rest = code.strip_prefix(*mark);
        rest.and_then(|rest| rest.get(*number..)).unwrap_or(code)
    })
}

/// The slot of a stub for `AArch64` at an address. The first instruction loads
/// the address of its page, and the second one what is in it.
fn slot_by_page(stub: &[u8], address: u64) -> Option<u64> {
    let marked = stub.starts_with(&0xd503_245f_u32.to_le_bytes());
    let from = if marked { 4 } else { 0 };
    let word = |at: usize| Some(u32::from_le_bytes(*stub.get(at..)?.first_chunk()?));
    let (page, load) = (word(from)?, word(from + 4)?);
    if page & 0x9f00_001f != 0x9000_0010 || load & 0xffc0_03ff != 0xf940_0211 {
        return None;
    }
    let pages = (page >> 3 & 0x1f_fffc | page >> 29 & 3) << 11;
    let pages = i64::from(pages.cast_signed()) << 1;
    let here = address.wrapping_add(from as u64) & !0xfff;
    let within = u64::from(load >> 10 & 0xfff) * 8;
    Some(here.wrapping_add_signed(pages).wrapping_add(within))
}

impl<'data, Elf: FileHeader<Endian = Endianness>> Reader<'data, Elf> {
    /// Each entry of a procedure linkage table is a stub of its own, and
    /// nothing in the file points at those that are bound when first called.
    pub(super) fn stubs(&mut self) -> Result<(), Unreadable> {
        let find = |name| self.sections.section_by_name(self.endian, name);
        let table = find(b".got.plt").or_else(|| find(b".got"));
        self.slots = table.map(|(_, table)| table.sh_addr(self.endian).into());
        for section in self.sections.iter() {
            if self.name_of(section).starts_with(b".plt") {
                self.stubs_of(section)?;
            }
        }
        Ok(())
    }

    /// Note the stubs of a section. Each goes on to where the next one begins.
    fn stubs_of(&mut self, section: &Elf::SectionHeader) -> Result<(), Unreadable> {
        let stubs = self.places(section)?;
        let size: u64 = section.sh_size(self.endian).into();
        let last = self.address_of(section).wrapping_add(size);
        let ends = stubs.iter().skip(1).copied().chain([last]);
        for (stub, end) in stubs.iter().copied().zip(ends) {
            let slot = self.slot(stub);
            if let Some(own) = slot.and_then(|slot| self.own_behind(slot)) {
                self.program.relays.push((stub, own));
                continue;
            }
            self.program.starts.push(Start {
                end: Some(end),
                ..Start::at(stub, Sources::STUB)
            });
            if let Some(name) = slot.and_then(|slot| self.name_behind(slot)) {
                self.unread.share(name.len())?;
                self.program.add_name(stub, name);
            }
        }
        Ok(())
    }

    /// The function of the program whose address the loader puts into a slot.
    fn own_behind(&self, slot: u64) -> Option<u64> {
        let Pointer::Address(own) = self.program.pointer_at(slot)? else {
            return None;
        };
        let segment = self.program.segment_at(own)?;
        segment.executable.then_some(own)
    }

    /// The name of what the loader puts into a slot, if not of this program.
    fn name_behind(&self, slot: u64) -> Option<Cow<'data, str>> {
        if let Some(import) = self.program.import_at(slot) {
            return Some(import.name.clone());
        }
        let chooser = self.program.chosen_by(slot)?;
        let choices = &self.choices;
        let at = choices.binary_search_by_key(&chooser, |choice| choice.chooser);
        Some(choices[at.ok()?].name.into())
    }

    /// Where the stubs of a section begin.
    fn places(&mut self, section: &Elf::SectionHeader) -> Result<Vec<u64>, Unreadable> {
        let size: u64 = section.sh_entsize(self.endian).into();
        let step = match size {
            0 => 8,
            // A 32-bit x86 file says that a stub has 4 bytes. None has under
            // 8, and those have 16 as the others do.
            1..8 => 16,
            _ => size,
        };
        let mut places: Vec<u64> = self.entries(section, step as usize)?.collect();
        if size == 0 {
            // Not every linker says how long a stub is, but each begins at a
            // multiple of 8 and jumps through a slot that the loader fills.
            // The first place has the code that all stubs share, or is one.
            let first = self.address_of(section);
            places.retain(|place| *place == first || self.is_stub(*place));
        }
        Ok(places)
    }

    fn is_stub(&self, place: u64) -> bool {
        let slot = self.slot(place);
        slot.is_some_and(|slot| self.program.pointer_at(slot).is_some())
    }

    /// The slot that a stub jumps through.
    fn slot(&self, stub: u64) -> Option<u64> {
        let code = self.program.bytes_at(stub);
        let from_jump = jump(code);
        match self.machine {
            elf::EM_X86_64 => {
                let distance = number_of(from_jump, [0xff, 0x25])?;
                let after = stub.wrapping_add((code.len() - from_jump.len() + 6) as u64);
                Some(after.wrapping_add_signed(distance.into()))
            }
            elf::EM_386 => self.slot_by_table(from_jump),
            _ => slot_by_page(code, stub),
        }
    }

    /// The slot of a jump in 32-bit x86. It says the address of the slot, or
    /// how far into the table of slots it is.
    fn slot_by_table(&self, jump: &[u8]) -> Option<u64> {
        let address = |number: i32| u64::from(number.cast_unsigned());
        if let Some(slot) = number_of(jump, [0xff, 0x25]) {
            return Some(self.at(address(slot)));
        }
        let within = number_of(jump, [0xff, 0xa3])?;
        Some(self.at(self.slots?.wrapping_add(address(within))))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_jump_is_found_behind_all_that_can_stand_before_it() {
        for before in [
            &b""[..],
            b"\xf2",
            b"\xf3\x0f\x1e\xfa",
            b"\xf3\x0f\x1e\xfa\xf2",
            b"\x41\xbb\x01\0\0\0",
        ] {
            let stub = [before, b"\xff\x25\x10\0\0\0"].concat();
            assert_eq!(number_of(jump(&stub), [0xff, 0x25]), Some(16));
        }
        assert_eq!(number_of(jump(b"\xff\x35\x10\0\0\0"), [0xff, 0x25]), None);
        assert_eq!(number_of(b"\xff\x25\x10\0\0", [0xff, 0x25]), None);
    }

    #[test]
    fn a_page_is_counted_from_the_instruction_that_loads_it() {
        // bti c; adrp x16, -0x1000; ldr x17, [x16, #8]
        let stub = [0xd503_245f_u32, 0xf0ff_fff0, 0xf940_0611];
        let stub = stub.map(u32::to_le_bytes).concat();
        assert_eq!(slot_by_page(&stub, 0x5ffc), Some(0x5008));
        assert_eq!(slot_by_page(&stub[4..], 0x5ffc), Some(0x4008));
        let page_only = [&stub[4..8], &stub[..4]].concat();
        assert_eq!(slot_by_page(&page_only, 0x5ffc), None);
        assert_eq!(slot_by_page(&stub[8..], 0x5ffc), None);
    }
}
