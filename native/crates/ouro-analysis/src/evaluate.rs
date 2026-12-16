//! One computation on known numbers: `evaluate` of `emulation/vm.py`.
//!
//! The Python computes in integers with no widest and cuts the result to
//! its width at the end. Here a number is a `u128`: sums, differences and
//! products wrap at 128 bits, which is the same once the result is cut to
//! sixteen bytes or fewer. Where a number is read with a sign it must fit
//! the bytes it is said to have, or the twin stops.

use crate::opcode::{
    BOOL_AND, BOOL_NEGATE, BOOL_OR, BOOL_XOR, COPY, INT_2COMP, INT_ADD, INT_AND, INT_CARRY,
    INT_DIV, INT_EQUAL, INT_LEFT, INT_LESS, INT_LESSEQUAL, INT_MULT, INT_NEGATE, INT_NOTEQUAL,
    INT_OR, INT_REM, INT_RIGHT, INT_SBORROW, INT_SCARRY, INT_SDIV, INT_SEXT, INT_SLESS,
    INT_SLESSEQUAL, INT_SREM, INT_SRIGHT, INT_SUB, INT_XOR, INT_ZEXT, LZCOUNT, PIECE, POPCOUNT,
    SUBPIECE,
};
use crate::{Stop, TOO_FEW, TOO_WIDE};

/// The widest number the twin computes with, in bytes.
pub const WIDEST: u32 = 16;

/// A number read with a sign does not fit the bytes it is said to have.
const NOT_FITTING: Stop = Stop("a number wider than the place it is read from");
/// The Python fails on an input of no bytes, or leaves 128 bits with it.
const NO_BYTES: Stop = Stop("a computation on a number of no bytes");

/// All ones in the low `size` bytes.
///
/// # Errors
///
/// When that is more than sixteen bytes.
pub fn mask(size: u32) -> Result<u128, Stop> {
    match size {
        0..WIDEST => Ok((1 << (8 * size)) - 1),
        WIDEST => Ok(u128::MAX),
        _ => Err(TOO_WIDE),
    }
}

/// `value`, which has `size` bytes, read as a number with a sign: `_signed`.
fn signed(value: u128, size: u32) -> Result<i128, Stop> {
    if size == 0 {
        return Err(NO_BYTES);
    }
    if value > mask(size)? {
        return Err(NOT_FITTING);
    }
    let bits = 8 * size;
    let plain = value as i128;
    Ok(if bits < 128 && value >> (bits - 1) != 0 {
        plain - (1 << bits)
    } else {
        // At 128 bits the cast itself reads the top bit as the sign.
        plain
    })
}

/// Whether a sum or a difference of signed numbers left the numbers `bits`
/// bits hold. `None` is one that left even 128 bits.
fn left_its_width(total: Option<i128>, bits: u32) -> bool {
    match total {
        None => true,
        Some(_) if bits >= 128 => false,
        Some(total) => {
            let half = 1_i128 << (bits - 1);
            total < -half || total >= half
        }
    }
}

/// `(a + b) >> bits`, counting the bit a sum carries past the 128th.
fn carry(a: u128, b: u128, bits: u32) -> u128 {
    let (sum, carried) = a.overflowing_add(b);
    let carried = u128::from(carried);
    if bits >= 128 {
        carried
    } else {
        (sum >> bits) | (carried << (128 - bits))
    }
}

/// The result of a two input operation on numbers of `size` bytes: `_binary`.
/// `ones` is the mask of the result's width.
fn binary(code: u32, a: u128, b: u128, size: u32, ones: u128) -> Result<Option<u128>, Stop> {
    if size == 0 {
        return Err(NO_BYTES);
    }
    if size > WIDEST {
        return Err(TOO_WIDE);
    }
    let bits = 8 * size;
    let in_reach = b < u128::from(bits);
    Ok(Some(match code {
        INT_ADD => a.wrapping_add(b) & ones,
        INT_SUB => a.wrapping_sub(b) & ones,
        INT_XOR => a ^ b,
        INT_AND => a & b,
        INT_OR => a | b,
        INT_MULT => a.wrapping_mul(b) & ones,
        INT_EQUAL => u128::from(a == b),
        INT_NOTEQUAL => u128::from(a != b),
        INT_LESS => u128::from(a < b),
        INT_LESSEQUAL => u128::from(a <= b),
        INT_SLESS => u128::from(signed(a, size)? < signed(b, size)?),
        INT_SLESSEQUAL => u128::from(signed(a, size)? <= signed(b, size)?),
        INT_CARRY => carry(a, b, bits),
        INT_SCARRY => {
            let total = signed(a, size)?.checked_add(signed(b, size)?);
            u128::from(left_its_width(total, bits))
        }
        INT_SBORROW => {
            let total = signed(a, size)?.checked_sub(signed(b, size)?);
            u128::from(left_its_width(total, bits))
        }
        INT_LEFT if in_reach => (a << (b as u32)) & ones,
        INT_RIGHT if in_reach => a >> (b as u32),
        INT_LEFT | INT_RIGHT => 0,
        INT_SRIGHT => {
            let by = b.min(u128::from(bits - 1)) as u32;
            (signed(a, size)? >> by) as u128 & ones
        }
        BOOL_XOR => (a ^ b) & 1,
        BOOL_AND => a & b & 1,
        BOOL_OR => (a | b) & 1,
        INT_DIV | INT_REM | INT_SDIV | INT_SREM if b == 0 => return Ok(None),
        INT_DIV => a / b,
        INT_REM => a % b,
        INT_SDIV | INT_SREM => {
            let (x, y) = (signed(a, size)?, signed(b, size)?);
            // The quotient rounds towards zero, and is kept as its low 128 bits.
            let magnitude = x.unsigned_abs() / y.unsigned_abs();
            let quotient = if (x < 0) == (y < 0) {
                magnitude
            } else {
                magnitude.wrapping_neg()
            };
            if code == INT_SDIV {
                quotient & ones
            } else {
                (x as u128).wrapping_sub(quotient.wrapping_mul(y as u128)) & ones
            }
        }
        _ => return Ok(None),
    }))
}

/// Whether `code` is one of the two input operations `_binary` works out.
const fn is_binary(code: u32) -> bool {
    matches!(
        code,
        INT_ADD
            | INT_SUB
            | INT_XOR
            | INT_AND
            | INT_OR
            | INT_MULT
            | INT_EQUAL
            | INT_NOTEQUAL
            | INT_LESS
            | INT_LESSEQUAL
            | INT_SLESS
            | INT_SLESSEQUAL
            | INT_CARRY
            | INT_SCARRY
            | INT_SBORROW
            | INT_LEFT
            | INT_RIGHT
            | INT_SRIGHT
            | BOOL_XOR
            | BOOL_AND
            | BOOL_OR
            | INT_DIV
            | INT_REM
            | INT_SDIV
            | INT_SREM
    )
}

/// Work out one computation on known inputs, or `None` when it is not
/// modelled.
///
/// `sizes` are the widths of the inputs in bytes. The result is cut to
/// `out_size` where the Python cuts it, which is not for every operation.
///
/// # Errors
///
/// When the Python would fail (an input the operation reads is not there),
/// or would compute with a number that 128 bits do not hold.
pub fn evaluate(
    code: u32,
    values: &[u128],
    sizes: &[u32],
    out_size: u32,
) -> Result<Option<u128>, Stop> {
    let ones = mask(out_size)?;
    let first = *values.first().ok_or(TOO_FEW)?;
    let second = || values.get(1).copied().ok_or(TOO_FEW);
    let size = || sizes.first().copied().ok_or(TOO_FEW);
    if is_binary(code) {
        return binary(code, first, second()?, size()?, ones);
    }
    Ok(Some(match code {
        COPY | INT_ZEXT => first & ones,
        INT_SEXT => signed(first, size()?)? as u128 & ones,
        INT_2COMP => first.wrapping_neg() & ones,
        INT_NEGATE => !first & ones,
        BOOL_NEGATE => (first ^ 1) & 1,
        POPCOUNT => u128::from(first.count_ones()) & ones,
        LZCOUNT => {
            let length = u128::from(u128::BITS - first.leading_zeros());
            (8 * u128::from(size()?)).wrapping_sub(length) & ones
        }
        SUBPIECE => {
            let bytes = second()?;
            let kept = if bytes < u128::from(WIDEST) {
                first >> (8 * bytes as u32)
            } else {
                0
            };
            kept & ones
        }
        PIECE => {
            let low_bytes = sizes.get(1).copied().ok_or(TOO_FEW)?;
            let high = if low_bytes < WIDEST {
                first << (8 * low_bytes)
            } else {
                0
            };
            (high | second()?) & ones
        }
        _ => return Ok(None),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::opcode::CALLOTHER;

    fn of(code: u32, values: &[u128], size: u32) -> Option<u128> {
        evaluate(code, values, &[size, size], size).expect("the twin holds these")
    }

    #[test]
    fn sums_wrap_at_the_width_of_the_result() {
        assert_eq!(of(INT_ADD, &[0xFF, 1], 1), Some(0));
        assert_eq!(of(INT_SUB, &[0, 1], 2), Some(0xFFFF));
        assert_eq!(of(INT_MULT, &[u128::MAX, 2], 16), Some(u128::MAX - 1));
        assert_eq!(of(INT_2COMP, &[1], 16), Some(u128::MAX));
        // One byte less than the widest is cut as every narrower width is.
        assert_eq!(of(INT_2COMP, &[1], 15), Some((1 << 120) - 1));
    }

    #[test]
    fn a_carry_is_the_bit_past_the_width_even_the_129th() {
        assert_eq!(of(INT_CARRY, &[0xFF, 1], 1), Some(1));
        assert_eq!(of(INT_CARRY, &[0xFE, 1], 1), Some(0));
        assert_eq!(of(INT_CARRY, &[u128::MAX, 1], 16), Some(1));
        assert_eq!(of(INT_CARRY, &[u128::MAX, 0], 16), Some(0));
        // Inputs wider than their place are added as they are, as the Python adds them.
        assert_eq!(
            of(INT_CARRY, &[u128::MAX, u128::MAX], 1),
            Some(u128::MAX >> 7)
        );
    }

    #[test]
    fn signed_overflow_is_seen_at_every_width() {
        assert_eq!(of(INT_SCARRY, &[0x7F, 1], 1), Some(1));
        assert_eq!(of(INT_SCARRY, &[0x7E, 1], 1), Some(0));
        assert_eq!(of(INT_SBORROW, &[0x80, 1], 1), Some(1));
        assert_eq!(of(INT_SBORROW, &[0x81, 1], 1), Some(0));
        let least = 1_u128 << 127;
        assert_eq!(of(INT_SCARRY, &[least - 1, 1], 16), Some(1));
        assert_eq!(of(INT_SCARRY, &[least - 2, 1], 16), Some(0));
        assert_eq!(of(INT_SBORROW, &[least, 1], 16), Some(1));
    }

    #[test]
    fn order_with_a_sign_reads_the_top_bit() {
        assert_eq!(of(INT_SLESS, &[0xFF, 0], 1), Some(1));
        assert_eq!(of(INT_LESS, &[0xFF, 0], 1), Some(0));
        assert_eq!(of(INT_SLESSEQUAL, &[5, 5], 4), Some(1));
        assert_eq!(of(INT_SLESS, &[u128::MAX, 0], 16), Some(1));
    }

    #[test]
    fn shifts_past_the_width_give_nothing_but_the_sign() {
        assert_eq!(of(INT_LEFT, &[1, 7], 1), Some(0x80));
        assert_eq!(of(INT_LEFT, &[1, 8], 1), Some(0));
        assert_eq!(of(INT_RIGHT, &[0x80, 7], 1), Some(1));
        assert_eq!(of(INT_RIGHT, &[0x80, 8], 1), Some(0));
        assert_eq!(of(INT_SRIGHT, &[0x80, 200], 1), Some(0xFF));
        assert_eq!(of(INT_SRIGHT, &[0x40, 200], 1), Some(0));
        assert_eq!(of(INT_LEFT, &[3, 127], 16), Some(1 << 127));
    }

    #[test]
    fn division_rounds_towards_zero_and_by_zero_is_not_known() {
        assert_eq!(of(INT_DIV, &[7, 2], 1), Some(3));
        assert_eq!(of(INT_REM, &[7, 2], 1), Some(1));
        assert_eq!(of(INT_SDIV, &[0xF9, 2], 1), Some(0xFD)); // -7 / 2 is -3
        assert_eq!(of(INT_SREM, &[0xF9, 2], 1), Some(0xFF)); // and leaves -1
        assert_eq!(of(INT_SDIV, &[7, 0xFE], 1), Some(0xFD));
        assert_eq!(of(INT_SREM, &[7, 0xFE], 1), Some(1));
        for code in [INT_DIV, INT_REM, INT_SDIV, INT_SREM] {
            assert_eq!(of(code, &[7, 0], 1), None);
        }
        // The least number over minus one does not fit, and is cut like any other.
        assert_eq!(of(INT_SDIV, &[1 << 127, u128::MAX], 16), Some(1 << 127));
        assert_eq!(of(INT_SREM, &[1 << 127, u128::MAX], 16), Some(0));
    }

    #[test]
    fn one_input_operations_cut_what_the_python_cuts() {
        assert_eq!(of(INT_NEGATE, &[0], 2), Some(0xFFFF));
        assert_eq!(of(BOOL_NEGATE, &[1], 1), Some(0));
        assert_eq!(of(BOOL_NEGATE, &[0], 1), Some(1));
        assert_eq!(of(POPCOUNT, &[0xF0F0], 2), Some(8));
        assert_eq!(of(LZCOUNT, &[1], 2), Some(15));
        assert_eq!(of(LZCOUNT, &[0], 16), Some(128));
        assert_eq!(evaluate(INT_SEXT, &[0x80], &[1], 2), Ok(Some(0xFF80)));
        assert_eq!(evaluate(INT_ZEXT, &[0x80], &[1], 2), Ok(Some(0x80)));
        // The bitwise three are not cut at all.
        assert_eq!(evaluate(INT_OR, &[0x1FF, 0], &[1, 1], 1), Ok(Some(0x1FF)));
    }

    #[test]
    fn pieces_are_put_together_and_taken_apart() {
        assert_eq!(evaluate(PIECE, &[0xAB, 0xCD], &[1, 1], 2), Ok(Some(0xABCD)));
        assert_eq!(evaluate(PIECE, &[1, 2], &[8, 16], 16), Ok(Some(2)));
        assert_eq!(evaluate(SUBPIECE, &[0xABCD, 1], &[2, 4], 1), Ok(Some(0xAB)));
        assert_eq!(evaluate(SUBPIECE, &[0xABCD, 16], &[2, 4], 1), Ok(Some(0)));
        assert_eq!(
            evaluate(SUBPIECE, &[0xABCD, u128::MAX], &[2, 4], 1),
            Ok(Some(0))
        );
    }

    #[test]
    fn what_the_python_does_not_model_is_not_known() {
        assert_eq!(of(CALLOTHER, &[1, 2], 4), None);
        assert_eq!(of(47, &[1, 2], 4), None);
    }

    #[test]
    fn the_twin_stops_where_the_python_fails_or_goes_wider() {
        assert_eq!(evaluate(INT_ADD, &[], &[1, 1], 1), Err(TOO_FEW));
        assert_eq!(evaluate(INT_ADD, &[1], &[1, 1], 1), Err(TOO_FEW));
        assert_eq!(evaluate(INT_ADD, &[1, 1], &[], 1), Err(TOO_FEW));
        assert_eq!(evaluate(PIECE, &[1, 1], &[1], 1), Err(TOO_FEW));
        assert_eq!(evaluate(SUBPIECE, &[1], &[1], 1), Err(TOO_FEW));
        assert_eq!(evaluate(COPY, &[1], &[1], 17), Err(TOO_WIDE));
        assert_eq!(evaluate(INT_ADD, &[1, 1], &[17, 17], 16), Err(TOO_WIDE));
        assert_eq!(evaluate(INT_ADD, &[1, 1], &[0, 0], 1), Err(NO_BYTES));
        assert_eq!(evaluate(INT_SEXT, &[1], &[0], 1), Err(NO_BYTES));
        assert_eq!(
            evaluate(INT_SLESS, &[0x100, 0], &[1, 1], 1),
            Err(NOT_FITTING)
        );
        assert_eq!(
            evaluate(INT_SLESS, &[0, 0x100], &[1, 1], 1),
            Err(NOT_FITTING)
        );
        assert_eq!(evaluate(INT_SEXT, &[0x100], &[1], 2), Err(NOT_FITTING));
    }
}
