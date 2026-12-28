//! Whole numbers wider than a machine's words.

use ruint::Uint;

/// A whole number from zero up, of 512 bits: as wide as the widest register
/// there is.
pub type Number = ruint::aliases::U512;

/// How many bits a [`Number`] has.
pub const WIDEST: u32 = Number::BITS as u32;

/// Nothing.
pub const ZERO: Number = Number::ZERO;
/// One.
pub const ONE: Number = Number::ONE;

/// All ones, `size` bytes wide. None when that is more than a number holds,
/// and so more than any constant there is.
#[must_use]
pub fn mask(size: u32) -> Option<Number> {
    size.checked_mul(8)
        .filter(|bits| *bits <= WIDEST)
        .map(low_ones)
}

/// A whole number that may be below zero, as the bits it has once it is cut
/// to a width.
#[must_use]
pub fn as_bits(number: i64) -> Number {
    let size = Number::from(number.unsigned_abs());
    if number.is_negative() {
        size.wrapping_neg()
    } else {
        size
    }
}

/// A number `size` bytes wide, read with its sign: the top bit of the width
/// says that it is below zero. None when 64 bits do not hold it then, and when
/// the width does not hold the number.
#[must_use]
pub fn signed(number: Number, size: u32) -> Option<i64> {
    // All ones, as wide as the number.
    let ones = mask(size).filter(|ones| size > 0 && number <= *ones)?;
    if number > ones >> 1 {
        // It is then as far below zero as it is from all ones, and one more.
        let below = i64::try_from(ones - number).ok()?;
        Some(-1 - below)
    } else {
        i64::try_from(number).ok()
    }
}

/// The lowest `bits` bits, set. Every bit, when a number has no more than
/// that.
#[must_use]
pub fn low_ones<const BITS: usize, const LIMBS: usize>(bits: u32) -> Uint<BITS, LIMBS> {
    // A shift by all the bits there are, or more, leaves nothing.
    !(Uint::MAX << bits as usize)
}

/// A number as a count, when it is below `limit`: a shift, or a place in a
/// list. One that is `limit` or more is told apart here and never cut short.
#[must_use]
pub fn below<const BITS: usize, const LIMBS: usize>(
    number: Uint<BITS, LIMBS>,
    limit: u32,
) -> Option<u32> {
    (number < Uint::from(limit)).then(|| number.as_limbs()[0] as u32)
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

    #[test]
    fn the_lowest_bits_are_set_up_to_every_bit_there_is() {
        assert_eq!(low_ones(0), ZERO);
        assert_eq!(low_ones(1), ONE);
        assert_eq!(low_ones(12), Number::from(0xfff_u32));
        assert_eq!(low_ones(511), Number::MAX >> 1);
        assert_eq!(low_ones(512), Number::MAX);
        assert_eq!(low_ones(u32::MAX), Number::MAX);
    }

    #[test]
    fn a_number_is_a_count_only_below_the_limit() {
        assert_eq!(below(ZERO, 1), Some(0));
        assert_eq!(below(Number::from(511_u32), 512), Some(511));
        assert_eq!(below(Number::from(512_u32), 512), None);
        // One whose lowest word alone would pass for a small count.
        assert_eq!(below((ONE << 64) | Number::from(3_u32), 512), None);
        assert_eq!(below(ZERO, 0), None);
    }

    #[test]
    fn a_number_below_zero_is_its_bits() {
        assert_eq!(as_bits(5), Number::from(5));
        assert_eq!(as_bits(-1), Number::MAX);
        assert_eq!(as_bits(i64::MIN) & low_ones(64), ONE << 63);
    }

    #[test]
    fn a_number_may_be_below_zero_by_its_width() {
        let read = |number: u64, size| signed(Number::from(number), size);
        assert_eq!(read(8, 8), Some(8));
        assert_eq!(read(u64::MAX - 7, 8), Some(-8));
        assert_eq!(read(1 << 63, 8), Some(i64::MIN));
        assert_eq!(read(0xffff_fff8, 4), Some(-8));
        assert_eq!(read(0x7fff_ffff, 4), Some(0x7fff_ffff));
        assert_eq!(read(0x80, 1), Some(-128));
        assert_eq!(read(0x7f, 1), Some(127));
        // A number its own width does not hold.
        assert_eq!(read(0x1_0000_0000, 4), None);
        assert_eq!(signed(ONE << 64, 8), None);
        // One of no bytes, or of more than there are.
        assert_eq!(read(0, 0), None);
        assert_eq!(read(1, 65), None);
        // One wider than a word is cut to 64 bits only where it is that near
        // zero.
        let ones = mask(32).expect("a number holds 32 bytes");
        assert_eq!(read(1, 9), Some(1));
        assert_eq!(signed(ones - Number::from(7), 32), Some(-8));
        assert_eq!(signed(ones, 32), Some(-1));
        assert_eq!(read(i64::MAX as u64, 32), Some(i64::MAX));
        assert_eq!(signed(ONE << 63, 32), None);
        let lowest = ones - Number::from(i64::MAX as u64);
        assert_eq!(signed(lowest, 32), Some(i64::MIN));
        assert_eq!(signed(lowest - ONE, 32), None);
    }
}
