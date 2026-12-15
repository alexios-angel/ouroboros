//! The whole numbers this crate computes with: a constant's number, and what
//! a computation of constants comes to.
//!
//! The Python's whole numbers have no widest. A number here has 512 bits,
//! which is as wide as the widest register there is, and whatever would need
//! more is left to the Python.

/// A whole number from zero up, of 512 bits.
pub type Number = ruint::aliases::U512;

/// How many bits a [`Number`] has: `WIDEST` of `passes/flat.py`.
pub(crate) const WIDEST: u32 = Number::BITS as u32;

pub(crate) const ZERO: Number = Number::ZERO;
pub(crate) const ONE: Number = Number::ONE;

/// All ones, `size` bytes wide: `_mask` of `passes/simplify.py`. None when
/// that is more than a number holds, and so more than any constant there is.
pub(crate) fn mask(size: u32) -> Option<Number> {
    let bits = size.checked_mul(8).filter(|bits| *bits <= WIDEST)?;
    // A shift by every bit there is leaves none: no bytes wide, it is zero.
    Some(Number::MAX >> (WIDEST - bits))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_mask_is_all_ones_of_its_width() {
        assert_eq!(mask(0), Some(ZERO));
        assert_eq!(mask(1), Some(Number::from(0xff_u32)));
        assert_eq!(mask(4), Some(Number::from(0xffff_ffff_u32)));
        assert_eq!(mask(16), Some(Number::from(u128::MAX)));
        assert_eq!(mask(64), Some(Number::MAX));
        assert_eq!(mask(65), None);
        assert_eq!(mask(u32::MAX), None);
    }
}
