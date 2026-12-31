//! What a computation of p-code makes of known numbers.

use ruint::Uint;

use crate::Opcode::{
    self, BoolAnd, BoolNot, BoolOr, BoolXor, Copy, IntAdd, IntAnd, IntCarry, IntDiv, IntEqual,
    IntLeft, IntLess, IntLessEqual, IntMult, IntNegative, IntNot, IntNotEqual, IntOr, IntRem,
    IntRight, IntSBorrow, IntSCarry, IntSDiv, IntSExt, IntSLess, IntSLessEqual, IntSRem, IntSRight,
    IntSub, IntXor, IntZExt, LzCount, Piece, PopCount, SubPiece,
};
use crate::number::{below, low_ones};

/// A number a computation reads, which fits the bits it has.
#[derive(Clone, Copy)]
struct Input<const BITS: usize, const LIMBS: usize> {
    value: Uint<BITS, LIMBS>,
    bits: u32,
}

impl<const BITS: usize, const LIMBS: usize> Input<BITS, LIMBS> {
    /// The lowest `size` bytes of a number. None when that is nothing, or
    /// more than `BITS`.
    fn new(value: Uint<BITS, LIMBS>, size: u32) -> Option<Self> {
        let bits = size.checked_mul(8)?;
        (1..=BITS as u32).contains(&bits).then(|| Self {
            value: value & low_ones(bits),
            bits,
        })
    }

    /// Whether its top bit is set, which is its sign when it is read with one.
    fn is_negative(self) -> bool {
        self.value.bit(self.bits as usize - 1)
    }

    /// The number read with a sign, which every bit above it repeats.
    fn signed(self) -> Uint<BITS, LIMBS> {
        negated_if(self.distance(), self.is_negative())
    }

    /// How far the number read with a sign is from zero.
    fn distance(self) -> Uint<BITS, LIMBS> {
        if self.is_negative() {
            self.value.wrapping_neg() & low_ones(self.bits)
        } else {
            self.value
        }
    }

    /// A number that is larger than another's when this one, read with a
    /// sign, is.
    fn in_order(self) -> Uint<BITS, LIMBS> {
        self.value ^ (Uint::ONE << (self.bits as usize - 1))
    }
}

fn negated_if<const BITS: usize, const LIMBS: usize>(
    value: Uint<BITS, LIMBS>,
    negative: bool,
) -> Uint<BITS, LIMBS> {
    if negative {
        value.wrapping_neg()
    } else {
        value
    }
}

/// What a computation of one input comes to, before it is cut to a width.
fn of_one<const BITS: usize, const LIMBS: usize>(
    opcode: Opcode,
    input: Input<BITS, LIMBS>,
) -> Option<Uint<BITS, LIMBS>> {
    let value = input.value;
    Some(match opcode {
        Copy | IntZExt => value,
        IntSExt => input.signed(),
        IntNegative => value.wrapping_neg(),
        IntNot => !value,
        BoolNot => Uint::from(!value.bit(0)),
        PopCount => Uint::from(value.count_ones()),
        LzCount => Uint::from(input.bits as usize - value.bit_len()),
        _ => return None,
    })
}

/// Both numbers that a computation of two reads.
#[derive(Clone, Copy)]
struct Inputs<const BITS: usize, const LIMBS: usize> {
    left: Input<BITS, LIMBS>,
    right: Input<BITS, LIMBS>,
}

impl<const BITS: usize, const LIMBS: usize> Inputs<BITS, LIMBS> {
    /// The right one as wide as the left, as both sides of a comparison and of
    /// a division are taken to be.
    fn other(self) -> Input<BITS, LIMBS> {
        Input {
            value: self.right.value,
            bits: self.left.bits,
        }
    }

    /// Whether what a computation asks of the two is so. None for one that
    /// makes a number.
    fn is_so(self, opcode: Opcode) -> Option<bool> {
        let Self { left, right } = self;
        let (a, b) = (left.value, right.value);
        let top = left.bits as usize - 1;
        Some(match opcode {
            BoolXor => a.bit(0) != b.bit(0),
            BoolAnd => a.bit(0) && b.bit(0),
            BoolOr => a.bit(0) || b.bit(0),
            IntEqual => a == b,
            IntNotEqual => a != b,
            IntLess => a < b,
            IntLessEqual => a <= b,
            IntSLess => left.in_order() < self.other().in_order(),
            IntSLessEqual => left.in_order() <= self.other().in_order(),
            IntCarry => {
                let (sum, past_the_widest) = a.overflowing_add(b);
                past_the_widest || sum.bit(top + 1)
            }
            // A sum has the wrong sign when both sides have the other one.
            IntSCarry => {
                let sum = a.wrapping_add(b);
                ((a ^ sum) & (b ^ sum)).bit(top)
            }
            IntSBorrow => ((a ^ b) & (a ^ a.wrapping_sub(b))).bit(top),
            _ => return None,
        })
    }

    /// The number a computation makes of the two, before it is cut to a width.
    fn number(self, opcode: Opcode) -> Option<Uint<BITS, LIMBS>> {
        let Self { left, right } = self;
        let (a, b, other) = (left.value, right.value, self.other());
        let shift = || below(b, left.bits).map(|by| by as usize);
        Some(match opcode {
            IntAdd => a.wrapping_add(b),
            IntSub => a.wrapping_sub(b),
            IntMult => a.wrapping_mul(b),
            IntXor => a ^ b,
            IntAnd => a & b,
            IntOr => a | b,
            IntLeft => shift().map_or(Uint::ZERO, |by| a << by),
            IntRight => shift().map_or(Uint::ZERO, |by| a >> by),
            IntSRight => left.signed().arithmetic_shr(shift().unwrap_or(BITS - 1)),
            IntDiv | IntRem | IntSDiv | IntSRem if b.is_zero() => return None,
            IntDiv => a / b,
            IntRem => a % b,
            // A quotient is rounded towards zero, and what is left has the sign
            // of what was divided.
            IntSDiv => negated_if(
                left.distance() / other.distance(),
                left.is_negative() != other.is_negative(),
            ),
            IntSRem => negated_if(left.distance() % other.distance(), left.is_negative()),
            Piece => (a << right.bits as usize) | b,
            SubPiece => {
                below(b, left.bits / 8).map_or(Uint::ZERO, |bytes| a >> (8 * bytes as usize))
            }
            _ => return None,
        })
    }
}

/// What `opcode` makes of known numbers.
///
/// `sizes` are the widths of the inputs in bytes, and `size` that of the
/// result. Every number is cut to its width. None for what comes to no number
/// (a division by zero), for what isn't worked out here (a computation of
/// floating-point numbers, or one with more inputs) and for a width that
/// `BITS` don't hold.
#[must_use]
pub fn evaluate<const BITS: usize, const LIMBS: usize>(
    opcode: Opcode,
    values: &[Uint<BITS, LIMBS>],
    sizes: &[u32],
    size: u32,
) -> Option<Uint<BITS, LIMBS>> {
    let made = match (values, sizes) {
        ([value], [bytes]) => of_one(opcode, Input::new(*value, *bytes)?),
        ([left, right], [first, second]) => {
            let (left, right) = (Input::new(*left, *first)?, Input::new(*right, *second)?);
            let both = Inputs { left, right };
            let truth = both.is_so(opcode).map(Uint::from);
            truth.or_else(|| both.number(opcode))
        }
        _ => None,
    }?;
    Input::new(made, size).map(|made| made.value)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Number;
    use crate::Opcode::{CallOther, FloatAdd};

    /// What a computation comes to, which is the same in 128 bits and in 512.
    fn known(opcode: Opcode, values: &[u128], sizes: &[u32], size: u32) -> Option<u128> {
        let narrow: Vec<Uint<128, 2>> = values.iter().copied().map(Uint::from).collect();
        let wide: Vec<Number> = values.iter().copied().map(Uint::from).collect();
        let found = evaluate(opcode, &narrow, sizes, size).map(|known| known.to::<u128>());
        let again = evaluate(opcode, &wide, sizes, size).map(|known| known.to::<u128>());
        assert_eq!(found, again, "{opcode:?} of {values:x?}");
        found
    }

    fn of(opcode: Opcode, values: &[u128], size: u32) -> Option<u128> {
        known(opcode, values, &vec![size; values.len()], size)
    }

    #[test]
    fn sums_wrap_at_the_width_of_the_result() {
        assert_eq!(of(IntAdd, &[0xFF, 1], 1), Some(0));
        assert_eq!(of(IntSub, &[0, 1], 2), Some(0xFFFF));
        assert_eq!(of(IntMult, &[u128::MAX, 2], 16), Some(u128::MAX - 1));
        assert_eq!(of(IntNegative, &[1], 16), Some(u128::MAX));
        assert_eq!(of(IntNegative, &[1], 15), Some((1 << 120) - 1));
        assert_eq!(known(IntAdd, &[0xFF, 1], &[1, 1], 2), Some(0x100));
    }

    #[test]
    fn a_carry_is_the_bit_past_the_width_even_past_the_widest() {
        assert_eq!(of(IntCarry, &[0xFF, 1], 1), Some(1));
        assert_eq!(of(IntCarry, &[0xFE, 1], 1), Some(0));
        assert_eq!(of(IntCarry, &[u128::MAX, 1], 16), Some(1));
        assert_eq!(of(IntCarry, &[u128::MAX, 0], 16), Some(0));
        let most = [Number::MAX, Number::ONE];
        assert_eq!(evaluate(IntCarry, &most, &[64, 64], 1), Some(Number::ONE));
    }

    #[test]
    fn signed_overflow_is_seen_at_every_width() {
        assert_eq!(of(IntSCarry, &[0x7F, 1], 1), Some(1));
        assert_eq!(of(IntSCarry, &[0x7E, 1], 1), Some(0));
        assert_eq!(of(IntSCarry, &[0x80, 0xFF], 1), Some(1));
        assert_eq!(of(IntSCarry, &[0x7F, 0xFF], 1), Some(0));
        assert_eq!(of(IntSCarry, &[0x80, 1], 1), Some(0));
        assert_eq!(of(IntSCarry, &[1, 0x80], 1), Some(0));
        assert_eq!(of(IntSBorrow, &[0x80, 1], 1), Some(1));
        assert_eq!(of(IntSBorrow, &[0x81, 1], 1), Some(0));
        assert_eq!(of(IntSBorrow, &[0x7F, 0xFF], 1), Some(1));
        assert_eq!(of(IntSBorrow, &[0x82, 0x81], 1), Some(0));
        assert_eq!(of(IntSBorrow, &[1, 2], 1), Some(0));
        let least = 1_u128 << 127;
        assert_eq!(of(IntSCarry, &[least - 1, 1], 16), Some(1));
        assert_eq!(of(IntSCarry, &[least - 2, 1], 16), Some(0));
        assert_eq!(of(IntSBorrow, &[least, 1], 16), Some(1));
    }

    #[test]
    fn numbers_are_compared_with_a_sign_and_without() {
        assert_eq!(of(IntSLess, &[0xFF, 0], 1), Some(1));
        assert_eq!(of(IntSLess, &[0, 0xFF], 1), Some(0));
        assert_eq!(of(IntSLess, &[5, 5], 1), Some(0));
        assert_eq!(of(IntLess, &[0xFF, 0], 1), Some(0));
        assert_eq!(of(IntLess, &[0, 0xFF], 1), Some(1));
        assert_eq!(of(IntLess, &[5, 5], 1), Some(0));
        assert_eq!(of(IntLessEqual, &[5, 5], 4), Some(1));
        assert_eq!(of(IntLessEqual, &[6, 5], 4), Some(0));
        assert_eq!(of(IntSLessEqual, &[5, 5], 4), Some(1));
        assert_eq!(of(IntSLessEqual, &[5, 0xFFFF_FFFF], 4), Some(0));
        assert_eq!(of(IntSLess, &[u128::MAX, 0], 16), Some(1));
        assert_eq!(of(IntEqual, &[5, 5], 4), Some(1));
        assert_eq!(of(IntEqual, &[5, 4], 4), Some(0));
        assert_eq!(of(IntNotEqual, &[5, 5], 4), Some(0));
        assert_eq!(of(IntNotEqual, &[5, 4], 4), Some(1));
    }

    #[test]
    fn a_second_number_is_read_with_a_sign_at_the_width_of_the_first() {
        assert_eq!(known(IntSLess, &[0, 1], &[2, 1], 1), Some(1));
        assert_eq!(known(IntSLess, &[0, 0xFF], &[2, 1], 1), Some(1));
        assert_eq!(known(IntSLessEqual, &[0xFF, 0xFF], &[2, 1], 1), Some(1));
        assert_eq!(known(IntSDiv, &[0x1FE, 0xFF], &[2, 1], 2), Some(2));
        assert_eq!(known(IntSRem, &[0x1FF, 0xFF], &[2, 1], 2), Some(1));
    }

    #[test]
    fn bits_are_put_together() {
        assert_eq!(of(IntXor, &[0b1100, 0b1010], 1), Some(0b0110));
        assert_eq!(of(IntAnd, &[0b1100, 0b1010], 1), Some(0b1000));
        assert_eq!(of(IntOr, &[0b1100, 0b1010], 1), Some(0b1110));
        // A truth is the lowest bit alone.
        assert_eq!(of(BoolXor, &[0b11, 0b10], 1), Some(1));
        assert_eq!(of(BoolXor, &[0b11, 0b01], 1), Some(0));
        assert_eq!(of(BoolXor, &[0b10, 0b00], 1), Some(0));
        assert_eq!(of(BoolAnd, &[0b11, 0b11], 1), Some(1));
        assert_eq!(of(BoolAnd, &[0b10, 0b11], 1), Some(0));
        assert_eq!(of(BoolOr, &[0b11, 0b01], 1), Some(1));
        assert_eq!(of(BoolOr, &[0b10, 0b01], 1), Some(1));
        assert_eq!(of(BoolOr, &[0b10, 0b10], 1), Some(0));
    }

    #[test]
    fn shifts_past_the_width_give_nothing_but_the_sign() {
        assert_eq!(of(IntLeft, &[1, 7], 1), Some(0x80));
        assert_eq!(of(IntLeft, &[1, 8], 1), Some(0));
        assert_eq!(of(IntRight, &[0x80, 7], 1), Some(1));
        assert_eq!(of(IntRight, &[0x80, 8], 1), Some(0));
        assert_eq!(of(IntSRight, &[0x80, 3], 1), Some(0xF0));
        assert_eq!(of(IntSRight, &[0x80, 200], 1), Some(0xFF));
        assert_eq!(of(IntSRight, &[0x40, 200], 1), Some(0));
        assert_eq!(of(IntLeft, &[3, 127], 16), Some(1 << 127));
        // A shift is counted in a number of its own width.
        assert_eq!(known(IntLeft, &[1, 0x101], &[8, 1], 8), Some(2));
        assert_eq!(known(IntLeft, &[1, 0x101], &[8, 2], 8), Some(0));
    }

    #[test]
    fn division_rounds_towards_zero_and_by_zero_is_not_known() {
        assert_eq!(of(IntDiv, &[7, 2], 1), Some(3));
        assert_eq!(of(IntRem, &[7, 2], 1), Some(1));
        assert_eq!(of(IntSDiv, &[0xF9, 2], 1), Some(0xFD)); // -7 / 2 is -3
        assert_eq!(of(IntSRem, &[0xF9, 2], 1), Some(0xFF)); // and leaves -1
        assert_eq!(of(IntSDiv, &[7, 0xFE], 1), Some(0xFD));
        assert_eq!(of(IntSRem, &[7, 0xFE], 1), Some(1));
        assert_eq!(of(IntSDiv, &[0xF9, 0xFE], 1), Some(3));
        assert_eq!(of(IntSRem, &[0xF9, 0xFE], 1), Some(0xFF));
        for opcode in [IntDiv, IntRem, IntSDiv, IntSRem] {
            assert_eq!(of(opcode, &[7, 0], 1), None);
        }
        // The least number over minus one does not fit, and is cut like any other.
        assert_eq!(of(IntSDiv, &[1 << 127, u128::MAX], 16), Some(1 << 127));
        assert_eq!(of(IntSRem, &[1 << 127, u128::MAX], 16), Some(0));
    }

    #[test]
    fn one_number_is_turned_over_widened_and_counted() {
        assert_eq!(of(Copy, &[0x1FF], 1), Some(0xFF));
        assert_eq!(of(IntNot, &[0], 2), Some(0xFFFF));
        assert_eq!(of(BoolNot, &[1], 1), Some(0));
        assert_eq!(of(BoolNot, &[0], 1), Some(1));
        assert_eq!(of(PopCount, &[0xF0F0], 2), Some(8));
        assert_eq!(of(LzCount, &[1], 2), Some(15));
        assert_eq!(of(LzCount, &[0], 16), Some(128));
        assert_eq!(known(IntSExt, &[0x80], &[1], 2), Some(0xFF80));
        assert_eq!(known(IntSExt, &[0x7F], &[1], 2), Some(0x7F));
        assert_eq!(known(IntZExt, &[0x80], &[1], 2), Some(0x80));
    }

    #[test]
    fn pieces_are_put_together_and_taken_apart() {
        assert_eq!(known(Piece, &[0xAB, 0xCD], &[1, 1], 2), Some(0xABCD));
        assert_eq!(known(Piece, &[1, 2], &[8, 16], 16), Some(2));
        assert_eq!(known(SubPiece, &[0xABCD, 1], &[2, 4], 1), Some(0xAB));
        assert_eq!(known(SubPiece, &[0xABCD, 0], &[2, 4], 1), Some(0xCD));
        assert_eq!(known(SubPiece, &[0x00AB_CDEF, 2], &[4, 4], 1), Some(0xAB));
        assert_eq!(known(SubPiece, &[0xABCD, 2], &[2, 4], 1), Some(0));
        assert_eq!(known(SubPiece, &[0xABCD, u128::MAX], &[2, 4], 1), Some(0));
    }

    #[test]
    fn what_comes_to_no_number_here_is_not_known() {
        assert_eq!(of(CallOther, &[1, 2], 4), None);
        assert_eq!(of(CallOther, &[1], 4), None);
        assert_eq!(of(FloatAdd, &[1, 2], 4), None);
        // Inputs that are not there, and one too many.
        assert_eq!(of(IntAdd, &[], 1), None);
        assert_eq!(of(IntAdd, &[1], 1), None);
        assert_eq!(of(Copy, &[1, 1], 1), None);
        assert_eq!(known(IntAdd, &[1, 1], &[1], 1), None);
    }

    #[test]
    fn a_width_that_the_numbers_do_not_have_is_not_known() {
        let one = Uint::<128, 2>::ONE;
        assert_eq!(evaluate(Copy, &[one], &[16], 16), Some(one));
        assert_eq!(evaluate(Copy, &[one], &[17], 16), None);
        assert_eq!(evaluate(Copy, &[one], &[16], 17), None);
        assert_eq!(evaluate(Copy, &[one], &[0], 16), None);
        assert_eq!(evaluate(Copy, &[one], &[u32::MAX], 16), None);
        assert_eq!(evaluate(IntAdd, &[one, one], &[1, 0], 1), None);
        let wide = Number::MAX;
        assert_eq!(evaluate(Copy, &[wide], &[64], 64), Some(wide));
        assert_eq!(evaluate(Copy, &[wide], &[64], 65), None);
    }
}
