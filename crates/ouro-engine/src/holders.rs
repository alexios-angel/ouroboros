//! The registers that can hold an address.

use ouro_ir::{Conventions, Place};
use ouro_sleigh::pcode::{CONST_SPACE, Varnode};

use crate::passing::MOST_ARGUMENTS;

/// How many general registers lie next to one another at most.
const ROW: u64 = 32;

/// How many registers are followed: those, and the stack pointer, which can
/// lie elsewhere.
pub(crate) const HOLDERS: usize = ROW as usize + 1;

/// What a place is that an operation reads or writes.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Part {
    /// A number in the code.
    Number,
    Memory,
    /// What an instruction keeps for itself until it ends.
    Passing,
    /// The register with this number, or a part of it.
    Register(usize),
    /// One that holds no address.
    Other,
}

/// The registers that can hold an address, each with a number.
pub(crate) struct Holders {
    space: Option<u32>,
    memory: u32,
    passing: Option<u32>,
    /// Where the first of them is, and how many bytes an address has.
    first: u64,
    pub word: u32,
    pointer: Place,
    /// Where those for numbers with a fraction begin.
    reals: u64,
    /// The numbers of those for arguments, in their order.
    pub arguments: Vec<usize>,
    /// The number of the one that a result comes in.
    pub result: Option<usize>,
    /// Which of them a call leaves as they were.
    pub kept: [bool; HOLDERS],
}

impl Holders {
    /// Those of a processor whose memory is this space.
    pub fn of(conventions: &Conventions, memory: u32) -> Self {
        let word = conventions.pointer.size;
        let some = conventions.integers.first().map_or(0, |one| one.offset);
        let reals = conventions.reals.iter().map(|one| one.offset);
        let mut holders = Self {
            space: conventions.register,
            memory,
            passing: conventions.unique,
            first: some - some % (ROW * u64::from(word)),
            word,
            pointer: conventions.pointer,
            reals: reals.min().unwrap_or(u64::MAX),
            arguments: Vec::new(),
            result: None,
            kept: [false; HOLDERS],
        };
        let number = |place: &Place| holders.number(&as_varnode(place));
        let arguments = conventions.integers.iter().take(MOST_ARGUMENTS);
        let arguments = arguments.filter_map(number).collect();
        let result = conventions.integer_result.as_ref().and_then(number);
        let kept: Vec<usize> = conventions.unaffected.iter().filter_map(number).collect();
        (holders.arguments, holders.result) = (arguments, result);
        for one in kept {
            holders.kept[one] = true;
        }
        holders
    }

    /// The number of the stack pointer.
    pub fn pointer(&self) -> usize {
        let pointer = self.number(&as_varnode(&self.pointer));
        pointer.unwrap_or(HOLDERS - 1)
    }

    pub fn part(&self, place: &Varnode) -> Part {
        let space = Some(place.space);
        if space == self.space {
            self.number(place).map_or(Part::Other, Part::Register)
        } else if space == self.passing {
            Part::Passing
        } else if place.space == CONST_SPACE {
            Part::Number
        } else if place.space == self.memory {
            Part::Memory
        } else {
            Part::Other
        }
    }

    /// The number of the register that a place is, or is a part of.
    pub fn number(&self, place: &Varnode) -> Option<usize> {
        if Some(place.space) != self.space {
            return None;
        }
        let away = place.offset.wrapping_sub(self.first) >> self.word.trailing_zeros();
        if away < ROW {
            return Some(away as usize);
        }
        (place.offset == self.pointer.offset).then_some(HOLDERS - 1)
    }

    /// Whether a place has room for an address and begins where one may.
    pub fn is_whole(&self, place: &Varnode) -> bool {
        place.size == self.word && place.offset.trailing_zeros() >= self.word.trailing_zeros()
    }

    /// Whether a place is a register for numbers with a fraction.
    pub fn is_real(&self, place: &Varnode) -> bool {
        Some(place.space) == self.space && place.offset >= self.reals
    }
}

const fn as_varnode(place: &Place) -> Varnode {
    Varnode {
        space: place.space,
        size: place.size,
        offset: place.offset,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{ground, varnode};

    #[test]
    fn a_register_has_one_number_with_its_parts() {
        let ground = ground(b"");
        let mut conventions = ground.target.conventions.clone();
        let memory = ground.target.machine.ram;
        let holders = Holders::of(&conventions, memory);
        let part = |text| holders.part(&varnode(text));
        let parts = ["r38:8", "r38:4", "r39:1"].map(part);
        assert_eq!(parts, [Part::Register(7); 3]);
        let parts = ["u38:8", "r100:8", "#38:8", "@38:8"].map(part);
        let wanted = [Part::Passing, Part::Other, Part::Number, Part::Memory];
        assert_eq!(parts, wanted);
        assert_eq!((holders.arguments, holders.result), (vec![7, 6], Some(0)));
        let kept = (0..HOLDERS).filter(|one| holders.kept[*one]);
        assert_eq!(kept.collect::<Vec<_>>(), [3, 4]);

        // The registers of AArch64 begin elsewhere, and its stack pointer is
        // not among them.
        conventions.integers[0].offset = 0x4000;
        conventions.pointer.offset = 8;
        let holders = Holders::of(&conventions, memory);
        let number = |text| holders.number(&varnode(text));
        let numbers = ["r4000:8", "r40f8:8", "r8:8", "r10:8"].map(number);
        assert_eq!(numbers, [Some(0), Some(31), Some(HOLDERS - 1), None]);
        assert_eq!(holders.pointer(), HOLDERS - 1);
    }
}
