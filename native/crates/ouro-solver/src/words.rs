//! Numbers of up to 128 bits, as the cheap layers compute with them.
//!
//! The Python computes in integers of no width and cuts each result to its
//! width. Every value here is cut the same way, and 128 bits hold whatever the
//! operations below make of two such values before the cut.

use crate::ops::Op;

/// The widest value the cheap layers work on, in bits.
pub(crate) const WORD: usize = 128;

/// A word whose low `width` bits are ones: `mask` of `expr.py`.
pub(crate) fn mask(width: usize) -> u128 {
    if width >= WORD {
        u128::MAX
    } else {
        (1_u128 << width) - 1
    }
}

/// How many whole bytes hold a value of `width` bits.
pub(crate) fn bytes_for(width: usize) -> usize {
    width.div_ceil(8)
}

/// A value of `width` bits read as a signed number: `signed` of `expr.py`.
///
/// `width` is 1 to 128.
pub(crate) fn signed(value: u128, width: usize) -> i128 {
    let spare = (WORD - width) as u32;
    ((value << spare) as i128) >> spare
}

/// What `FOLD` in `expr.py` computes for a two-operand operation on values of
/// `width` bits. The caller cuts the result to the width of its own node.
///
/// # Panics
///
/// When `op` is not one of `FOLD`'s operations; the one caller sorts those out
/// before it comes here.
pub(crate) fn fold(op: Op, a: u128, b: u128, width: usize) -> u128 {
    match op {
        Op::Add => a.wrapping_add(b),
        Op::Sub => a.wrapping_sub(b),
        Op::Mul => a.wrapping_mul(b),
        Op::And => a & b,
        Op::Or => a | b,
        Op::Xor => a ^ b,
        // A shift by the width or more leaves nothing.
        Op::Shl if b < width as u128 => a << b as u32,
        Op::Lshr if b < width as u128 => a >> b as u32,
        Op::Shl | Op::Lshr => 0,
        Op::Ashr => {
            // By the width or more, every bit is the sign.
            let by = b.min(width as u128) as u32;
            let moved = signed(a, width) >> by.min(WORD as u32 - 1);
            moved as u128 & mask(width)
        }
        // By zero: the quotient is all ones and the remainder is the dividend.
        Op::Udiv => a.checked_div(b).unwrap_or(mask(width)),
        Op::Urem => a.checked_rem(b).unwrap_or(a),
        Op::Eq => u128::from(a == b),
        Op::Ult => u128::from(a < b),
        Op::Slt => u128::from(signed(a, width) < signed(b, width)),
        Op::Const
        | Op::Var
        | Op::Not
        | Op::Ite
        | Op::Extract
        | Op::Concat
        | Op::Zext
        | Op::Sext => {
            unreachable!("{op:?} is not one of `FOLD`'s operations")
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{Op, bytes_for, fold, mask, signed};

    #[test]
    fn a_mask_has_as_many_ones_as_its_width() {
        assert_eq!(mask(0), 0);
        assert_eq!(mask(1), 1);
        assert_eq!(mask(8), 0xff);
        assert_eq!(mask(127), u128::MAX >> 1);
        assert_eq!(mask(128), u128::MAX);
    }

    #[test]
    fn bytes_are_counted_whole() {
        assert_eq!([1, 8, 9, 64, 65, 128].map(bytes_for), [1, 1, 2, 8, 9, 16]);
    }

    #[test]
    fn the_top_bit_is_the_sign() {
        assert_eq!(signed(0x7f, 8), 127);
        assert_eq!(signed(0x80, 8), -128);
        assert_eq!(signed(0xff, 8), -1);
        assert_eq!(signed(1, 1), -1);
        assert_eq!(signed(u128::MAX, 128), -1);
    }

    #[test]
    fn arithmetic_wraps_and_is_cut_by_the_caller() {
        assert_eq!(fold(Op::Add, 0xff, 1, 8) & mask(8), 0);
        assert_eq!(fold(Op::Sub, 0, 1, 8) & mask(8), 0xff);
        assert_eq!(fold(Op::Mul, 0x10, 0x10, 8) & mask(8), 0);
    }

    #[test]
    fn a_shift_by_the_width_or_more_leaves_only_the_fill() {
        assert_eq!(fold(Op::Shl, 0x81, 1, 8) & mask(8), 0x02);
        assert_eq!(fold(Op::Shl, 0x81, 8, 8), 0);
        assert_eq!(fold(Op::Lshr, 0x81, 7, 8), 1);
        assert_eq!(fold(Op::Lshr, 0x81, u128::MAX, 8), 0);
        assert_eq!(fold(Op::Ashr, 0x81, 1, 8), 0xc0);
        assert_eq!(fold(Op::Ashr, 0x81, 200, 8), 0xff);
        assert_eq!(fold(Op::Ashr, 0x41, 200, 8), 0);
        assert_eq!(fold(Op::Ashr, u128::MAX, u128::MAX, 128), u128::MAX);
    }

    #[test]
    fn division_by_zero_is_all_ones_and_leaves_the_dividend() {
        assert_eq!(fold(Op::Udiv, 7, 2, 8), 3);
        assert_eq!(fold(Op::Urem, 7, 2, 8), 1);
        assert_eq!(fold(Op::Udiv, 7, 0, 8), 0xff);
        assert_eq!(fold(Op::Urem, 7, 0, 8), 7);
    }

    #[test]
    fn comparisons_give_one_or_zero() {
        assert_eq!(fold(Op::Eq, 3, 3, 8), 1);
        assert_eq!(fold(Op::Eq, 3, 4, 8), 0);
        assert_eq!(fold(Op::Ult, 1, 0xff, 8), 1);
        assert_eq!(fold(Op::Slt, 1, 0xff, 8), 0);
        assert_eq!(fold(Op::Slt, 0xff, 1, 8), 1);
    }
}
