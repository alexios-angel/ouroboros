//! Which addresses the data of a program may hold.

use std::ops::Range;

/// The addresses found in some bytes, at every offset.
///
/// Only the lowest 32 bits of an address are looked for, as a program may
/// keep no more of it. So a number can be taken for an address by chance, but
/// no address is missed.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Pointers {
    /// The lowest 32 bits of each, sorted, each once.
    held: Vec<u32>,
}

impl Pointers {
    /// Those in any of `data` that lie in `within`.
    #[must_use]
    pub fn found<'a>(data: impl IntoIterator<Item = &'a [u8]>, within: &Range<u64>) -> Self {
        let first = low(within.start);
        let last = within.end.saturating_sub(within.start).saturating_sub(1);
        let last = u32::try_from(last).unwrap_or(u32::MAX);
        let mut held = Vec::new();
        for bytes in data {
            let numbers = bytes.array_windows().map(|four| u32::from_le_bytes(*four));
            held.extend(numbers.filter(|number| number.wrapping_sub(first) <= last));
        }
        held.sort_unstable();
        held.dedup();
        Self { held }
    }

    /// Whether the data may hold this address, which is one of those that
    /// were looked for.
    #[must_use]
    pub fn hold(&self, address: u64) -> bool {
        self.held.binary_search(&low(address)).is_ok()
    }
}

#[expect(
    clippy::cast_possible_truncation,
    reason = "the lowest bits are asked for"
)]
fn low(address: u64) -> u32 {
    address as u32
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    #[test]
    fn an_address_is_found_at_any_offset_and_across_no_two_pieces() {
        let data = [0, 0x10, 0x20, 0x40, 0, 0, 0, 0x30, 0x20];
        let pointers = Pointers::found([&data[..], &[0x40, 0, 0, 0]], &(0x40_0000..0x41_0000));
        assert!(pointers.hold(0x40_2010));
        assert!(!pointers.hold(0x40_2011));
        // The second piece doesn't go on where the first ends.
        assert!(!pointers.hold(0x40_2030));
    }

    #[test]
    fn the_upper_half_of_an_address_is_not_looked_at() {
        let data = 0x1_8000_1234_u64.to_le_bytes();
        let pointers = Pointers::found([&data[..]], &(0x1_8000_0000..0x1_8001_0000));
        assert!(pointers.hold(0x1_8000_1234));
        // Memory that goes on past what 32 bits hold.
        let data = 0x12_u32.to_le_bytes();
        let pointers = Pointers::found([&data[..]], &(0xFFFF_FFF0..0x1_0000_0100));
        assert!(pointers.hold(0x1_0000_0012));
    }

    proptest! {
        #[test]
        fn it_finds_what_a_search_finds(
            data in prop::collection::vec(0_u8..3, 0..60),
            start in 0_u64..0x0300_0000,
            size in 1_u64..0x0200_0000,
        ) {
            let pointers = Pointers::found([&data[..]], &(start..start + size));
            for four in data.windows(4).map(|four| u32::from_le_bytes(four.try_into().unwrap())) {
                let inside = (start..start + size).contains(&u64::from(four));
                prop_assert_eq!(pointers.hold(four.into()), inside);
            }
        }
    }
}
