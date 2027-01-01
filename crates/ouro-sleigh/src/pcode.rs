//! The values p-code is made of.
//!
//! [`Varnode`] and [`PcodeOp`] are `Varnode` and `RawPcodeOp` of
//! `src/ouroboros/sleigh/types.py`. [`Pcode`] holds many operations in less room.

mod list;
mod ops;

use ouro_core::Opcode;
use smallvec::SmallVec;

pub(crate) use list::Head;
pub use list::Pcode;
pub use ops::Ops;

/// The index of the constant space in every language.
pub const CONST_SPACE: u32 = 0;

/// A run of bytes in an address space, or a constant when the space is zero.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Varnode {
    /// Index of the address space.
    pub space: u32,
    /// Size in bytes.
    pub size: u32,
    /// Where it starts in its space, or the constant's value.
    pub offset: u64,
}

impl Varnode {
    /// A constant of `size` bytes.
    #[must_use]
    pub const fn constant(value: u64, size: u32) -> Self {
        Self {
            space: CONST_SPACE,
            size,
            offset: value,
        }
    }

    /// Whether the two share a byte.
    #[must_use]
    pub const fn overlaps(&self, other: &Self) -> bool {
        self.space == other.space
            && self.offset < other.offset.saturating_add(other.size as u64)
            && other.offset < self.offset.saturating_add(self.size as u64)
    }

    /// Whether every byte of `other` is one of this.
    #[must_use]
    pub const fn covers(&self, other: &Self) -> bool {
        self.space == other.space
            && self.offset <= other.offset
            && other.offset.saturating_add(other.size as u64)
                <= self.offset.saturating_add(self.size as u64)
    }
}

/// Most operations have at most this many inputs; one with more keeps them on the heap.
pub type Inputs = SmallVec<[Varnode; 4]>;

/// One p-code operation exactly as the instruction's specification wrote it.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub struct PcodeOp {
    /// What the operation does.
    pub opcode: Opcode,
    /// Where the result goes, when there is one.
    pub output: Option<Varnode>,
    /// What it reads.
    pub inputs: Inputs,
}

/// The same, of which the varnodes stand somewhere else.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Op<'a> {
    /// What the operation does.
    pub opcode: Opcode,
    /// Where the result goes, when there is one.
    pub output: Option<&'a Varnode>,
    /// What it reads.
    pub inputs: &'a [Varnode],
}

#[cfg(test)]
mod tests {
    use super::*;

    const fn place(space: u32, offset: u64, size: u32) -> Varnode {
        Varnode {
            space,
            size,
            offset,
        }
    }

    #[test]
    fn places_can_share_bytes() {
        let place_8 = place(4, 8, 4);
        for (other, overlaps, covers) in [
            (place(4, 8, 4), true, true),
            (place(4, 10, 2), true, true),
            (place(4, 10, 4), true, false),
            (place(4, 4, 8), true, false),
            (place(4, 4, 4), false, false),
            (place(4, 12, 4), false, false),
            (place(3, 8, 4), false, false),
        ] {
            assert_eq!(place_8.overlaps(&other), overlaps, "{other:?}");
            assert_eq!(other.overlaps(&place_8), overlaps, "{other:?}");
            assert_eq!(place_8.covers(&other), covers, "{other:?}");
        }
        let last = place(3, u64::MAX - 1, 8);
        assert!(last.covers(&last) && last.overlaps(&place(3, u64::MAX - 1, 1)));
    }
}
