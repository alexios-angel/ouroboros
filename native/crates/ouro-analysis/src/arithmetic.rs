//! What a computation makes of sets: `_compute` of `analysis/vsa.py`.
//!
//! Listed inputs are worked out number by number. Inputs too many to list
//! go through the few operations an interval survives. An address in the
//! stack frame stays one when plain numbers are added to it.

use std::rc::Rc;

use num_integer::Integer;

use crate::evaluate::{evaluate, mask};
use crate::opcode::{
    COPY, INT_ADD, INT_AND, INT_LEFT, INT_MULT, INT_RIGHT, INT_SEXT, INT_SUB, INT_ZEXT,
};
use crate::state::FAR;
use crate::value_set::{EXACT, Plain, Single, Stack, ValueSet, WIDEST, bits_of, fits};
use crate::{Stop, TOO_FEW, TOO_WIDE};

/// The Python works such a computation out from its first two inputs alone.
pub(crate) const TOO_MANY: Stop = Stop("a computation of more than two inputs");
/// A stride is never more than the distance it steps over, so it cannot
/// outgrow 128 bits while the bounds do not.
const ODD_STRIDE: Stop = Stop("a stride that outgrew its bounds");

/// What the operation `code` makes of `inputs`, which are `sizes` bytes
/// wide, as a result of `size` bytes. None when that is not known.
pub(crate) fn compute(
    code: u32,
    inputs: &[Rc<ValueSet>],
    sizes: &[u32],
    size: u32,
) -> Result<Option<Rc<ValueSet>>, Stop> {
    let (first, second) = match inputs {
        [] => return Err(TOO_FEW),
        [first] => (first, None),
        [first, second] => (first, Some(second)),
        _ => return Err(TOO_MANY),
    };
    let bits = bits_of(size)?;
    let (a, b) = match (&**first, second.map(|second| &**second)) {
        (ValueSet::Plain(a), None) => (a, None),
        (ValueSet::Plain(a), Some(ValueSet::Plain(b))) => (a, Some(b)),
        _ => return framed(code, first, second, bits, size),
    };
    let listed = match (&a.members, b.map(|b| &b.members)) {
        (Some(xs), None) => Some((xs, None)),
        (Some(xs), Some(Some(ys))) => Some((xs, Some(ys))),
        _ => None,
    };
    let made = match listed {
        Some((xs, ys)) if xs.len() * ys.map_or(1, |ys| ys.len()) <= EXACT => {
            match each(code, xs, ys.map(|ys| &**ys), sizes, size)? {
                Some(made) => Some(Plain::of(made, bits)?),
                None => None,
            }
        }
        // Too many to list: the operations an interval survives.
        _ => ranged(code, a, b, bits)?,
    };
    Ok(made.map(|made| Rc::new(ValueSet::Plain(made))))
}

/// A computation one of whose inputs is an address in the stack frame.
fn framed(
    code: u32,
    a: &Rc<ValueSet>,
    b: Option<&Rc<ValueSet>>,
    bits: u32,
    size: u32,
) -> Result<Option<Rc<ValueSet>>, Stop> {
    if matches!(code, INT_ADD | INT_SUB)
        && let Some(b) = b
    {
        // A stack address moved by plain numbers is a stack address.
        match (&**a, &**b) {
            // A plain number less a stack address is neither.
            (ValueSet::Plain(_), ValueSet::Stack(_)) if code == INT_SUB => return Ok(None),
            (ValueSet::Stack(base), ValueSet::Plain(by))
            | (ValueSet::Plain(by), ValueSet::Stack(base)) => return moved(code, base, by, bits),
            _ => {}
        }
    }
    if code == COPY {
        return Ok(Some(Rc::clone(a)));
    }
    if code == INT_AND
        && matches!(**a, ValueSet::Stack(_))
        && let Some(by) = b.and_then(|b| b.single())
    {
        // Aligning the stack pointer: the frame is taken to be aligned already.
        let full = mask(size)?;
        // The mask keeps every bit but the low four.
        let aligns =
            matches!(by, Single::Number(by) if by.trailing_zeros() >= 4 && by >> 4 == full >> 4);
        return Ok(aligns.then(|| Rc::clone(a)));
    }
    Ok(None)
}

/// The stack addresses `base` with each of the plain numbers `by` added to
/// them, or taken from them. None when either is not listed, or the sums are
/// too many to list.
fn moved(code: u32, base: &Stack, by: &Plain, bits: u32) -> Result<Option<Rc<ValueSet>>, Stop> {
    let Some(numbers) = &by.members else {
        return Ok(None);
    };
    let steps = numbers
        .iter()
        .map(|number| signed(*number, by.bits))
        .collect::<Result<Vec<_>, _>>()?;
    let mut made = Vec::with_capacity(base.members.len() * steps.len());
    for offset in base.members.iter() {
        for step in &steps {
            let sum = if code == INT_SUB {
                offset.checked_sub(*step)
            } else {
                offset.checked_add(*step)
            };
            made.push(sum.ok_or(FAR)?);
        }
    }
    let sums = Stack::of(made, bits)?;
    Ok(sums.map(|sums| Rc::new(ValueSet::Stack(sums))))
}

/// A number of `bits` bits read with a sign, the way the Python reads a
/// step: `n - (1 << bits) if n >> (bits - 1) else n`.
fn signed(number: u128, bits: u32) -> Result<i128, Stop> {
    if bits >= WIDEST {
        return Ok(number as i128);
    }
    let plain = i128::try_from(number).map_err(|_| TOO_WIDE)?;
    Ok(if fits(number, bits - 1) {
        plain
    } else {
        plain - (1 << bits)
    })
}

/// Every result of the computation on listed inputs, cut to the result's
/// width. None as soon as one is not known.
fn each(
    code: u32,
    xs: &[u128],
    ys: Option<&[u128]>,
    sizes: &[u32],
    size: u32,
) -> Result<Option<Vec<u128>>, Stop> {
    let full = mask(size)?;
    let mut made = Vec::with_capacity(xs.len() * ys.map_or(1, <[u128]>::len));
    for &x in xs {
        let Some(ys) = ys else {
            let Some(got) = evaluate(code, &[x], sizes, size)? else {
                return Ok(None);
            };
            made.push(got & full);
            continue;
        };
        for &y in ys {
            let Some(got) = evaluate(code, &[x, y], sizes, size)? else {
                return Ok(None);
            };
            made.push(got & full);
        }
    }
    Ok(Some(made))
}

/// What an interval becomes under the operations it survives.
fn ranged(code: u32, a: &Plain, b: Option<&Plain>, bits: u32) -> Result<Option<Plain>, Stop> {
    let unchanged = || Plain::span(bits, a.stride, Some(a.low), Some(a.high));
    match code {
        COPY | INT_ZEXT => return unchanged(),
        // The sign bit is clear in all of them.
        INT_SEXT if fits(a.high, a.bits - 1) => return unchanged(),
        _ => {}
    }
    let Some(b) = b else {
        return Ok(None);
    };
    match (code, b.single()) {
        (INT_ADD, _) => {
            let (low, high) = (a.low.checked_add(b.low), a.high.checked_add(b.high));
            Plain::span(bits, a.stride.gcd(&b.stride), low, high)
        }
        (INT_SUB, Some(by)) => {
            let (low, high) = (a.low.checked_sub(by), a.high.checked_sub(by));
            Plain::span(bits, a.stride, low, high)
        }
        (INT_MULT, Some(by)) => scaled(a, bits, |number| number.checked_mul(by)),
        (INT_LEFT, Some(by)) if by < u128::from(bits) => {
            scaled(a, bits, |number| shifted(number, by as u32))
        }
        (INT_RIGHT, Some(by)) => {
            let right = |number: u128| u32::try_from(by).map_or(0, |by| number.unbounded_shr(by));
            Plain::span(bits, 1, Some(right(a.low)), Some(right(a.high)))
        }
        (INT_AND, Some(by)) => Plain::span(bits, 1, Some(0), Some(a.high.min(by))),
        _ => Ok(None),
    }
}

/// The interval with its bounds and its stride put through `grown`, which
/// gives none for a number that 128 bits do not hold.
fn scaled(
    a: &Plain,
    bits: u32,
    grown: impl Fn(u128) -> Option<u128>,
) -> Result<Option<Plain>, Stop> {
    let Some(high) = grown(a.high) else {
        return Ok(None);
    };
    let stride = grown(a.stride).ok_or(ODD_STRIDE)?;
    Plain::span(bits, stride, grown(a.low), Some(high))
}

/// `number << by`, when 128 bits hold it.
fn shifted(number: u128, by: u32) -> Option<u128> {
    let made = number.checked_shl(by)?;
    (made >> by == number).then_some(made)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::opcode::{
        BOOL_NEGATE, CALLOTHER, INT_DIV, INT_EQUAL, INT_OR, INT_SLESS, INT_XOR, PIECE,
    };

    fn plain(numbers: &[u128], bits: u32) -> Rc<ValueSet> {
        let set = Plain::of(numbers.to_vec(), bits).expect("a set of these");
        Rc::new(ValueSet::Plain(set))
    }

    fn interval(bits: u32, stride: u128, low: u128, high: u128) -> Rc<ValueSet> {
        Rc::new(ValueSet::Plain(Plain {
            bits,
            stride,
            low,
            high,
            members: None,
        }))
    }

    fn offsets(numbers: &[i128]) -> Rc<ValueSet> {
        let set = Stack::of(numbers.to_vec(), 64).expect("some offsets");
        Rc::new(ValueSet::Stack(set.expect("few enough")))
    }

    /// The computation on eight-byte inputs, with an eight-byte result.
    fn of(code: u32, inputs: &[Rc<ValueSet>]) -> Result<Option<Rc<ValueSet>>, Stop> {
        compute(code, inputs, &[8, 8][..inputs.len()], 8)
    }

    fn many() -> Vec<u128> {
        (0..40).collect()
    }

    #[test]
    fn listed_inputs_are_worked_out_number_by_number() {
        let sum = of(INT_ADD, &[plain(&[1, 2], 64), plain(&[10, 20], 64)]);
        assert_eq!(sum, Ok(Some(plain(&[11, 12, 21, 22], 64))));
        let wrapped = of(INT_SUB, &[plain(&[0], 64), plain(&[1], 64)]);
        assert_eq!(wrapped, Ok(Some(plain(&[u128::from(u64::MAX)], 64))));
        assert_eq!(
            of(BOOL_NEGATE, &[plain(&[0, 1], 8)]),
            Ok(Some(plain(&[0, 1], 64)))
        );
        // What the computation leaves uncut is cut to the result's width.
        let cut = compute(INT_OR, &[plain(&[0x1FF], 8), plain(&[0], 8)], &[1, 1], 1);
        assert_eq!(cut, Ok(Some(plain(&[0xFF], 8))));
    }

    #[test]
    fn one_result_that_is_not_known_leaves_none_known() {
        let by_zero = of(INT_DIV, &[plain(&[8], 64), plain(&[2, 0], 64)]);
        assert_eq!(by_zero, Ok(None));
        assert_eq!(of(CALLOTHER, &[plain(&[8], 64)]), Ok(None));
        assert_eq!(
            of(INT_DIV, &[plain(&[8], 64), plain(&[2, 4], 64)]),
            Ok(Some(plain(&[2, 4], 64)))
        );
    }

    #[test]
    fn as_many_results_as_a_set_lists_are_worked_out_and_no_more() {
        let most: Vec<u128> = (0..1024).collect();
        let listed = of(INT_ADD, &[plain(&most, 64), plain(&[1], 64)]).expect("no stop");
        let ValueSet::Plain(listed) = &*listed.expect("a set") else {
            panic!("plain numbers add to plain numbers");
        };
        assert_eq!(
            listed.members.as_ref().map(|members| members.len()),
            Some(1024)
        );
        // Forty by forty is too many: the sum of two intervals.
        let sum = of(INT_ADD, &[plain(&many(), 64), plain(&many(), 64)]);
        assert_eq!(sum, Ok(Some(plain(&(0..79).collect::<Vec<_>>(), 64))));
        // An exclusive or of too many is not known at all.
        assert_eq!(
            of(INT_XOR, &[plain(&many(), 64), plain(&many(), 64)]),
            Ok(None)
        );
        // Twenty-five by forty is a thousand pairs, and each is worked out;
        // twenty-five by forty-one is one pair too many.
        let few: Vec<u128> = (0..25).collect();
        let worked = of(INT_XOR, &[plain(&few, 64), plain(&many(), 64)]);
        assert_eq!(worked, Ok(Some(plain(&(0..64).collect::<Vec<_>>(), 64))));
        let more: Vec<u128> = (0..41).collect();
        assert_eq!(of(INT_XOR, &[plain(&few, 64), plain(&more, 64)]), Ok(None));
    }

    #[test]
    fn an_interval_survives_a_copy_and_a_widening() {
        let wide = interval(32, 4, 8, 8000);
        for code in [COPY, INT_ZEXT, INT_SEXT] {
            assert_eq!(
                of(code, &[Rc::clone(&wide)]),
                Ok(Some(interval(64, 4, 8, 8000)))
            );
        }
        // With the sign bit set in some, widening with a sign is not known.
        let signed = interval(16, 1, 0, 0x8000);
        assert_eq!(of(INT_SEXT, &[Rc::clone(&signed)]), Ok(None));
        assert_eq!(
            of(INT_ZEXT, &[signed]),
            Ok(Some(interval(64, 1, 0, 0x8000)))
        );
        // A narrower result than the numbers has no such interval.
        assert_eq!(compute(COPY, &[wide], &[4], 1), Ok(None));
    }

    #[test]
    fn an_interval_survives_a_sum_and_a_difference() {
        let wide = interval(64, 4, 8, 8000);
        let sum = of(INT_ADD, &[Rc::clone(&wide), plain(&[2, 8], 64)]);
        assert_eq!(sum, Ok(Some(interval(64, 2, 10, 8008))));
        let less = of(INT_SUB, &[Rc::clone(&wide), plain(&[8], 64)]);
        assert_eq!(less, Ok(Some(interval(64, 4, 0, 7992))));
        // Below zero there is no interval, nor with more than one number taken away.
        assert_eq!(of(INT_SUB, &[Rc::clone(&wide), plain(&[9], 64)]), Ok(None));
        assert_eq!(
            of(INT_SUB, &[Rc::clone(&wide), plain(&[1, 2], 64)]),
            Ok(None)
        );
        // Past the width there is none either, even past all 128 bits.
        let top = interval(128, 1, 0, u128::MAX);
        let past = compute(INT_ADD, &[Rc::clone(&top), plain(&[1], 128)], &[16, 16], 16);
        assert_eq!(past, Ok(None));
        let past = of(INT_ADD, &[wide, plain(&[u128::from(u64::MAX)], 64)]);
        assert_eq!(past, Ok(None));
    }

    #[test]
    fn an_interval_survives_a_product_and_a_shift() {
        let wide = interval(64, 4, 8, 8000);
        let product = of(INT_MULT, &[Rc::clone(&wide), plain(&[3], 64)]);
        assert_eq!(product, Ok(Some(interval(64, 12, 24, 24000))));
        let nothing = of(INT_MULT, &[Rc::clone(&wide), plain(&[0], 64)]);
        assert_eq!(nothing, Ok(Some(plain(&[0], 64))));
        let left = of(INT_LEFT, &[Rc::clone(&wide), plain(&[2], 64)]);
        assert_eq!(left, Ok(Some(interval(64, 16, 32, 32000))));
        let right = of(INT_RIGHT, &[Rc::clone(&wide), plain(&[2], 64)]);
        assert_eq!(right, Ok(Some(interval(64, 1, 2, 2000))));
        let gone = of(INT_RIGHT, &[Rc::clone(&wide), plain(&[u128::MAX], 64)]);
        assert_eq!(gone, Ok(Some(plain(&[0], 64))));
        // A shift by the width or more, or by more than one number, is not known.
        assert_eq!(
            of(INT_LEFT, &[Rc::clone(&wide), plain(&[64], 64)]),
            Ok(None)
        );
        assert_eq!(
            of(INT_LEFT, &[Rc::clone(&wide), plain(&[1, 2], 64)]),
            Ok(None)
        );
        // Not even nought alone, as an interval no solve makes, is shifted by its width.
        let nought = interval(64, 1, 0, 0);
        assert_eq!(of(INT_LEFT, &[nought, plain(&[64], 64)]), Ok(None));
        assert_eq!(
            of(INT_MULT, &[Rc::clone(&wide), plain(&[1, 2], 64)]),
            Ok(None)
        );
        // A product or a shift past the width is not known, nor one past 128 bits.
        let big = plain(&[1 << 62], 64);
        assert_eq!(of(INT_MULT, &[Rc::clone(&wide), Rc::clone(&big)]), Ok(None));
        assert_eq!(
            of(INT_LEFT, &[Rc::clone(&wide), plain(&[63], 64)]),
            Ok(None)
        );
        let top = interval(128, 1, 0, u128::MAX);
        let sizes = [16, 16];
        let past = compute(INT_MULT, &[Rc::clone(&top), plain(&[2], 128)], &sizes, 16);
        assert_eq!(past, Ok(None));
        let past = compute(INT_LEFT, &[top, plain(&[1], 128)], &sizes, 16);
        assert_eq!(past, Ok(None));
    }

    #[test]
    fn a_mask_bounds_an_interval() {
        let wide = interval(64, 4, 8, 8000);
        let masked = of(INT_AND, &[Rc::clone(&wide), plain(&[0xFF], 64)]);
        assert_eq!(masked, Ok(Some(plain(&(0..256).collect::<Vec<_>>(), 64))));
        let loose = of(INT_AND, &[Rc::clone(&wide), plain(&[0xFFFF], 64)]);
        assert_eq!(loose, Ok(Some(interval(64, 1, 0, 8000))));
        assert_eq!(
            of(INT_AND, &[Rc::clone(&wide), plain(&[1, 3], 64)]),
            Ok(None)
        );
        // No other operation says anything of an interval.
        assert_eq!(of(INT_OR, &[Rc::clone(&wide), plain(&[1], 64)]), Ok(None));
        assert_eq!(of(INT_EQUAL, &[wide, plain(&[1], 64)]), Ok(None));
    }

    #[test]
    fn a_stack_address_moved_by_plain_numbers_is_a_stack_address() {
        let frame = offsets(&[-8, 0]);
        let down = plain(&[u128::from(u64::MAX) - 15, 8], 64);
        let sum = of(INT_ADD, &[Rc::clone(&frame), Rc::clone(&down)]);
        assert_eq!(sum, Ok(Some(offsets(&[-24, -16, 0, 8]))));
        let sum = of(INT_ADD, &[Rc::clone(&down), Rc::clone(&frame)]);
        assert_eq!(sum, Ok(Some(offsets(&[-24, -16, 0, 8]))));
        let less = of(INT_SUB, &[Rc::clone(&frame), Rc::clone(&down)]);
        assert_eq!(less, Ok(Some(offsets(&[-16, -8, 8, 16]))));
        // A plain number less a stack address is none, nor are two of them added.
        assert_eq!(
            of(INT_SUB, &[Rc::clone(&down), Rc::clone(&frame)]),
            Ok(None)
        );
        assert_eq!(
            of(INT_ADD, &[Rc::clone(&frame), Rc::clone(&frame)]),
            Ok(None)
        );
        assert_eq!(
            of(INT_SUB, &[Rc::clone(&frame), Rc::clone(&frame)]),
            Ok(None)
        );
        // Nor one moved by numbers too many to list.
        assert_eq!(
            of(INT_ADD, &[Rc::clone(&frame), interval(64, 1, 0, 5000)]),
            Ok(None)
        );
        // The result is as wide as the operation says.
        let narrow = compute(INT_ADD, &[frame, plain(&[8], 64)], &[8, 8], 4);
        let expected = Stack::of(vec![0, 8], 32)
            .expect("offsets")
            .expect("few enough");
        assert_eq!(narrow, Ok(Some(Rc::new(ValueSet::Stack(expected)))));
    }

    #[test]
    fn a_step_has_the_sign_of_its_own_width() {
        // 0xF8 is minus eight as one byte, and 248 as a number of two.
        let frame = offsets(&[0]);
        let byte = compute(INT_ADD, &[Rc::clone(&frame), plain(&[0xF8], 8)], &[8, 1], 8);
        assert_eq!(byte, Ok(Some(offsets(&[-8]))));
        let word = compute(
            INT_ADD,
            &[Rc::clone(&frame), plain(&[0xF8], 16)],
            &[8, 2],
            8,
        );
        assert_eq!(word, Ok(Some(offsets(&[248]))));
        // A number wider than its place keeps what is past the place.
        let odd = compute(
            INT_ADD,
            &[Rc::clone(&frame), plain(&[0x1F8], 8)],
            &[8, 1],
            8,
        );
        assert_eq!(odd, Ok(Some(offsets(&[0xF8]))));
        let whole = plain(&[u128::MAX], 128);
        let sizes = [8, 16];
        assert_eq!(
            compute(INT_ADD, &[Rc::clone(&frame), whole], &sizes, 8),
            Ok(Some(offsets(&[-1])))
        );
        // One that 127 bits do not hold, in a narrower place, is left to the Python.
        let wide = plain(&[u128::MAX], 64);
        assert_eq!(of(INT_ADD, &[frame, wide]), Err(TOO_WIDE));
    }

    #[test]
    fn more_sums_than_a_set_lists_are_not_known_and_one_out_of_reach_stops() {
        let base = offsets(&(0..40).map(|n| 1000 * n).collect::<Vec<_>>());
        assert_eq!(
            of(INT_ADD, &[Rc::clone(&base), plain(&many(), 64)]),
            Ok(None)
        );
        let few: Vec<u128> = (0..25).collect();
        assert!(
            of(INT_ADD, &[base, plain(&few, 64)])
                .expect("no stop")
                .is_some()
        );
        let edge = Rc::new(ValueSet::Stack(Stack::one(i128::MAX, 64)));
        assert_eq!(of(INT_ADD, &[Rc::clone(&edge), plain(&[1], 64)]), Err(FAR));
        let edge = Rc::new(ValueSet::Stack(Stack::one(i128::MIN, 64)));
        assert_eq!(of(INT_SUB, &[edge, plain(&[1], 64)]), Err(FAR));
    }

    #[test]
    fn a_stack_address_is_copied_and_aligned_as_it_is() {
        let frame = offsets(&[-8, 0]);
        let copied = of(COPY, &[Rc::clone(&frame)])
            .expect("no stop")
            .expect("a set");
        assert!(Rc::ptr_eq(&copied, &frame));
        let align = plain(&[u128::from(u64::MAX) - 15], 64);
        let aligned = of(INT_AND, &[Rc::clone(&frame), align]).expect("no stop");
        assert!(Rc::ptr_eq(&aligned.expect("a set"), &frame));
        // A mask that does more than align, or is not one number, says nothing.
        for mask in [plain(&[0xFFF0], 64), plain(&[u128::from(u64::MAX) - 7], 64)] {
            assert_eq!(of(INT_AND, &[Rc::clone(&frame), mask]), Ok(None));
        }
        let two = plain(&[u128::from(u64::MAX) - 15, u128::from(u64::MAX) - 31], 64);
        assert_eq!(of(INT_AND, &[Rc::clone(&frame), two]), Ok(None));
        // Nor does a mask that is itself a stack address, or one masked by it.
        assert_eq!(of(INT_AND, &[Rc::clone(&frame), offsets(&[-16])]), Ok(None));
        assert_eq!(of(INT_AND, &[Rc::clone(&frame), offsets(&[16])]), Ok(None));
        let align = plain(&[u128::from(u64::MAX) - 15], 64);
        assert_eq!(of(INT_AND, &[align, Rc::clone(&frame)]), Ok(None));
        // No other operation keeps a stack address, and a copy keeps its first input.
        assert_eq!(of(INT_OR, &[Rc::clone(&frame), plain(&[1], 64)]), Ok(None));
        assert_eq!(of(INT_SEXT, &[Rc::clone(&frame)]), Ok(None));
        let first = plain(&[7], 64);
        let copied = of(COPY, &[Rc::clone(&first), frame]).expect("no stop");
        assert!(Rc::ptr_eq(&copied.expect("a set"), &first));
    }

    #[test]
    fn the_twin_stops_where_the_python_fails_or_goes_wider() {
        assert_eq!(of(COPY, &[]), Err(TOO_FEW));
        let one = plain(&[1], 64);
        let three = [Rc::clone(&one), Rc::clone(&one), Rc::clone(&one)];
        assert_eq!(compute(INT_ADD, &three, &[8, 8, 8], 8), Err(TOO_MANY));
        assert_eq!(of(INT_ADD, &[Rc::clone(&one)]), Err(TOO_FEW));
        assert_eq!(of(PIECE, &[Rc::clone(&one)]), Err(TOO_FEW));
        assert_eq!(compute(COPY, &[Rc::clone(&one)], &[8], 17), Err(TOO_WIDE));
        let odd = plain(&[0x100], 8);
        let fits_not = Stop("a number wider than the place it is read from");
        assert_eq!(compute(INT_SLESS, &[odd, one], &[1, 1], 1), Err(fits_not));
    }
}
