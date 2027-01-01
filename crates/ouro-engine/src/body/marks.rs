//! What is known of the addresses that the walk over a function comes to.

use std::ops::Range;

use rustc_hash::FxHashMap;

/// The mark of an address where an instruction starts that was taken.
pub(super) const TAKEN: u8 = 1;

/// That of an address where a block starts although the instruction before it may go on to
/// it and does not jump.
pub(super) const LED_TO: u8 = 2;

/// How many bytes from the start of a function on there is a table for at most.
const NEAR: u64 = 1 << 16;

/// Marks on addresses.
///
/// They are asked for with every instruction of a program. Nearly all of these stand
/// between the start of their function and the next one, where a table is far quicker
/// than any search.
#[derive(Default)]
pub(super) struct Marks {
    start: u64,
    near: Vec<u8>,
    far: FxHashMap<u64, u8>,
}

impl Marks {
    /// Take all marks away, for the function that has these addresses.
    pub fn clear(&mut self, own: &Range<u64>) {
        let size = (own.end - own.start).min(NEAR);
        self.start = own.start;
        self.near.clear();
        self.near.resize(size as usize, 0);
        self.far.clear();
    }

    /// Those on one address.
    pub fn on(&mut self, address: u64) -> &mut u8 {
        let away = address.wrapping_sub(self.start) as usize;
        match self.near.get_mut(away) {
            Some(marks) => marks,
            None => self.far.entry(address).or_default(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_address_keeps_its_marks_wherever_it_is() {
        let mut marks = Marks::default();
        marks.clear(&(0x1000..0x1010));
        for address in [0x1000, 0x100f, 0x1010, 0xfff, 0, u64::MAX] {
            assert_eq!(*marks.on(address), 0, "{address:x}");
            *marks.on(address) |= TAKEN;
            *marks.on(address) |= LED_TO;
            assert_eq!(*marks.on(address), TAKEN | LED_TO, "{address:x}");
        }
        assert_eq!((marks.near.len(), marks.far.len()), (16, 4));
        marks.clear(&(0x1000..u64::MAX));
        assert_eq!(marks.near.len() as u64, NEAR);
        for address in [0x1000, 0x1010, 0] {
            assert_eq!(*marks.on(address), 0, "{address:x} has none any more");
        }
    }
}
