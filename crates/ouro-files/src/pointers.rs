//! The addresses that stand in the data of a program.

use std::borrow::Cow;

use crate::Facts;

pub(crate) struct Pointers<'a> {
    /// How many bytes an address has.
    pub word: usize,
    /// Where each stands, and what it is, from low to high.
    pub list: Cow<'a, [(u64, u64)]>,
}

impl<'a> Pointers<'a> {
    pub fn of(facts: &Facts<'a>) -> Self {
        let is_narrow = facts.program.language().split(':').nth(2) == Some("32");
        let word = if is_narrow { 4 } else { 8 };
        let pointers = facts.program.pointers();
        // A program that always has the same place in memory needs no help of
        // the loader: its pointers are plain numbers.
        let list = if pointers.len() * 100 < facts.starts.len() {
            Cow::Owned(numbers(facts, word).collect())
        } else {
            Cow::Borrowed(pointers)
        };
        Self { word, list }
    }
}

/// All numbers in the data that can be an address, and where they are.
fn numbers(facts: &Facts<'_>, word: usize) -> impl Iterator<Item = (u64, u64)> {
    let segments = facts.program.segments().iter();
    let data = segments.filter(|segment| !segment.executable);
    let numbers = data.flat_map(move |segment| {
        let odd = segment.start.wrapping_neg() as usize % word;
        let words = segment.bytes.get(odd..).unwrap_or_default();
        let words = words.chunks_exact(word).enumerate();
        words.map(move |(at, bytes)| {
            let slot = segment.start.wrapping_add((odd + at * word) as u64);
            (slot, number(bytes))
        })
    });
    numbers.filter(|(_, number)| facts.program.segment_at(*number).is_some())
}

/// The number that these bytes are, the lowest one first.
pub(crate) fn number(bytes: &[u8]) -> u64 {
    let from_high = bytes.iter().rev();
    from_high.fold(0, |number, byte| number << 8 | u64::from(*byte))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::{CODE, CONSTANTS, CORPUS, made};
    use ouro_program::Program;

    fn word(program: &Program<'_>) -> usize {
        let facts = Facts {
            program,
            starts: &[],
            calls: &[],
            refers: &[],
        };
        Pointers::of(&facts).word
    }

    #[test]
    fn an_address_has_four_bytes_or_eight() {
        for (program, wanted) in [("elf-i386/stubs.O1", 4), ("elf-x86_64/data.O2", 8)] {
            let bytes = std::fs::read(format!("{CORPUS}/{program}")).unwrap();
            assert_eq!(word(&Program::read(&bytes).unwrap()), wanted);
        }
    }

    #[test]
    fn numbers_are_read_where_an_address_can_be() {
        let place = CODE as u32;
        let bytes = [place, 0, 7, place, 0].map(u32::to_le_bytes).concat();
        let mut bytes = made(1, &bytes[..19]);
        // An address in the code says nothing.
        let code = bytes.iter().position(|byte| *byte == 0x90).unwrap();
        bytes[code..code + 8].copy_from_slice(&CODE.to_le_bytes());
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &[],
            calls: &[],
            refers: &[],
        };
        let read = |word| numbers(&facts, word).collect::<Vec<_>>();
        assert_eq!(read(4), [(CONSTANTS, CODE), (CONSTANTS + 12, CODE)]);
        assert_eq!(read(8), [(CONSTANTS, CODE)]);
    }
}
