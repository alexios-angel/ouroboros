//! The registers in which functions hand values to one another.

use ouro_ir::{Conventions, Place};
use ouro_sleigh::pcode::Varnode;

/// Some of these registers, one bit for each. Those for arguments come first,
/// in their order.
pub(crate) type Registers = u16;

/// The most registers for arguments that a calling convention here has.
pub(crate) const MOST_ARGUMENTS: usize = 8;

/// The registers in which functions hand values to one another. A register
/// counts by its lowest byte, as no value is without that.
pub(crate) struct Passing {
    /// The space the registers are in, and where the lowest byte of each is.
    space: Option<u32>,
    lowest: Vec<u64>,
    /// Those for arguments.
    pub arguments: Registers,
    /// The one a result comes in, and the one for the upper half of a wide
    /// one. Either can be one for arguments too.
    pub results: [Registers; 2],
}

impl Passing {
    pub fn of(conventions: &Conventions) -> Self {
        let mut passing = Self {
            space: conventions.register,
            lowest: Vec::new(),
            arguments: 0,
            results: [0; 2],
        };
        let is_reversed = conventions.bigendian;
        for place in conventions.integers.iter().take(MOST_ARGUMENTS) {
            passing.arguments |= passing.add(place, is_reversed);
        }
        // Between the two is the one for numbers with a fraction.
        for (which, index) in [0, 2].into_iter().enumerate() {
            let place = conventions.results.get(index);
            passing.results[which] = place.map_or(0, |place| passing.add(place, is_reversed));
        }
        passing
    }

    fn add(&mut self, place: &Place, is_reversed: bool) -> Registers {
        let last = u64::from(place.size.saturating_sub(1));
        let lowest = place.offset + if is_reversed { last } else { 0 };
        let known = self.lowest.iter().position(|one| *one == lowest);
        let index = known.unwrap_or_else(|| {
            self.lowest.push(lowest);
            self.lowest.len() - 1
        });
        1 << index
    }

    /// The register for the upper half of a result, if it is one for arguments
    /// too.
    pub const fn second(&self) -> u8 {
        (self.results[1] & self.arguments) as u8
    }

    /// All of them.
    pub fn all(&self) -> Registers {
        ((1_u32 << self.lowest.len()) - 1) as Registers
    }

    /// Those that a place holds, or a part with the lowest byte.
    pub fn held_in(&self, place: &Varnode) -> Registers {
        if Some(place.space) != self.space {
            return 0;
        }
        let is_in = |lowest: &u64| lowest.wrapping_sub(place.offset) < u64::from(place.size);
        let bits = self.lowest.iter().enumerate();
        bits.fold(0, |all, (index, lowest)| {
            all | Registers::from(is_in(lowest)) << index
        })
    }
}

#[cfg(test)]
impl Passing {
    /// These registers for arguments, and this one for the upper half of a
    /// result.
    pub const fn with(arguments: Registers, second: Registers) -> Self {
        Self {
            space: None,
            lowest: Vec::new(),
            arguments,
            results: [0, second],
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{ground, varnode};

    #[test]
    fn a_register_counts_by_its_lowest_byte() {
        let ground = ground(b"");
        let mut conventions = ground.target.conventions.clone();
        let passing = Passing::of(&conventions);
        assert_eq!((passing.arguments, passing.results), (3, [4, 8]));
        assert_eq!(passing.all(), 15);
        let held = |passing: &Passing, text| passing.held_in(&varnode(text));
        let places = ["r38:8", "r30:1", "r31:1", "r30:16", "u30:8", "r40:8"];
        assert_eq!(places.map(|text| held(&passing, text)), [1, 2, 0, 3, 0, 0]);

        // The upper half of a result comes in the second one for arguments.
        conventions.results[2] = conventions.integers[1];
        assert_eq!(Passing::of(&conventions).results, [4, 2]);
        conventions.bigendian = true;
        let passing = Passing::of(&conventions);
        assert_eq!(
            ["r38:8", "r38:4", "r3c:4"].map(|text| held(&passing, text)),
            [1, 0, 1]
        );
    }
}
