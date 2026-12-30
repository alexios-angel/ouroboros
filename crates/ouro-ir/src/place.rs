//! Where a value is kept.

/// Bytes of one space: where each run of them starts and where it ends.
pub type Runs = Vec<(u64, u64)>;

/// A run of bytes in an address space.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Place {
    /// Its space, by the space's place among the language's, or
    /// [`Place::STACK`].
    pub space: u32,
    /// Where in the space it starts. For a slot of the stack frame this is
    /// not the offset as it is counted: see [`Place::stack`].
    pub offset: u64,
    /// How many bytes it is.
    pub size: u32,
}

impl Place {
    /// The space the slots of the stack frame are in. It is no space of the
    /// language, and so has no place among them.
    pub const STACK: u32 = u32::MAX;

    /// The bit that says whether a number is below zero.
    const SIGN: u64 = 1 << 63;

    /// A slot of the stack frame, `offset` bytes from where the stack pointer
    /// was when the function was entered.
    ///
    /// The offset may be below zero, and the slots are kept in order by it.
    /// It is held with its sign bit turned over: that puts the offsets below
    /// zero before the others when they are compared as the numbers they are
    /// held as. So what sorts places, and measures from one to another, need
    /// not tell a slot from a register.
    #[must_use]
    pub const fn stack(offset: i64, size: u32) -> Self {
        Self {
            space: Self::STACK,
            offset: offset as u64 ^ Self::SIGN,
            size,
        }
    }

    /// How far a slot of the stack frame is from the stack pointer on entry.
    /// None for a place that is no such slot.
    #[must_use]
    pub const fn stack_offset(self) -> Option<i64> {
        if self.space == Self::STACK {
            Some((self.offset ^ Self::SIGN) as i64)
        } else {
            None
        }
    }

    /// Whether every byte of another place is one of this one's.
    pub(crate) fn holds(self, other: Self) -> bool {
        self.space == other.space && self.offset <= other.offset && other.end() <= self.end()
    }

    /// One past its last byte, when that is an offset there is.
    pub(crate) fn stop(self) -> Option<u64> {
        self.offset.checked_add(u64::from(self.size))
    }

    /// The same as a number that cannot go round.
    pub(crate) fn end(self) -> u128 {
        u128::from(self.offset) + u128::from(self.size)
    }

    /// Whether it shares a byte with another place.
    pub(crate) fn overlaps(self, other: Self) -> bool {
        self.space == other.space
            && u128::from(self.offset) < other.end()
            && u128::from(other.offset) < self.end()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn places_overlap_where_they_share_a_byte() {
        let place = |space, offset, size| Place {
            space,
            offset,
            size,
        };
        let eight = place(1, 8, 8);
        assert!(eight.overlaps(eight) && eight.overlaps(place(1, 15, 1)));
        assert!(eight.overlaps(place(1, 0, 9)) && !eight.overlaps(place(1, 0, 8)));
        assert!(!eight.overlaps(place(1, 16, 8)) && !eight.overlaps(place(2, 8, 8)));
        // The last byte of a space is followed by no other.
        let last = place(1, u64::MAX, 1);
        assert_eq!((last.stop(), last.end()), (None, 1 << 64));
        assert!(last.overlaps(last) && !last.overlaps(place(1, 0, 8)));
    }

    #[test]
    fn stack_slots_are_in_the_order_of_their_offsets() {
        let offsets = [i64::MIN, -16, -1, 0, 1, 8, i64::MAX];
        let slots = offsets.map(|offset| Place::stack(offset, 8));
        assert!(slots.windows(2).all(|pair| pair[0].offset < pair[1].offset));
        assert_eq!(slots.map(Place::stack_offset), offsets.map(Some));
        assert!(slots.iter().all(|slot| slot.space == Place::STACK));
        // From one slot to another is as far as from one offset to the other.
        let (below, above) = (Place::stack(-8, 8), Place::stack(8, 4));
        assert_eq!(above.offset - below.offset, 16);
        assert_eq!(below.stop(), Some(Place::stack(0, 1).offset));
        // A slot that would end past the last offset there is has no end.
        assert_eq!(Place::stack(i64::MAX, 1).stop(), None);
        let register = Place {
            space: 2,
            offset: 8,
            size: 8,
        };
        assert_eq!(register.stack_offset(), None);
    }

    #[test]
    fn a_place_ends_where_its_bytes_do() {
        let place = |offset, size| Place {
            space: 0,
            offset,
            size,
        };
        assert_eq!(place(8, 4).stop(), Some(12));
        assert_eq!(place(u64::MAX, 1).stop(), None);
    }
}
