//! What a computation makes of sets.
//!
//! Listed inputs are worked out number by number. Inputs too many to list
//! go through the few operations an interval survives. An address in the
//! stack frame stays one when plain numbers are added to it.

use std::rc::Rc;

use num_integer::Integer;
use ruint::Uint;

use crate::mask;
use crate::value_set::{EXACT, Plain, Single, Stack, ValueSet, WIDEST, bits_of, fits};
use ouro_core::Opcode::{
    self, Copy, IntAdd, IntAnd, IntLeft, IntMult, IntRight, IntSExt, IntSub, IntZExt,
};
use ouro_core::evaluate;

/// An operation on one or two inputs.
pub(crate) struct Computation<'a> {
    pub opcode: Opcode,
    /// How many bytes each input has.
    pub sizes: &'a [u32],
    /// How many bytes the result has.
    pub size: u32,
}

impl Computation<'_> {
    /// What it makes of its `inputs`. None when that is not known.
    pub(crate) fn of(&self, inputs: &[Rc<ValueSet>]) -> Option<Rc<ValueSet>> {
        let bits = bits_of(self.size)?;
        let (first, second) = match inputs {
            [first] => (first, None),
            [first, second] => (first, Some(second)),
            _ => return None,
        };
        let (a, b) = match (&**first, second.map(|second| &**second)) {
            (ValueSet::Plain(a), None) => (a, None),
            (ValueSet::Plain(a), Some(ValueSet::Plain(b))) => (a, Some(b)),
            _ => return self.framed(first, second),
        };
        let listed = match (&a.members, b.map(|b| &b.members)) {
            (Some(xs), None) => Some((xs, None)),
            (Some(xs), Some(Some(ys))) => Some((xs, Some(ys))),
            _ => None,
        };
        let made = match listed {
            Some((xs, ys)) if xs.len() * ys.map_or(1, |ys| ys.len()) <= EXACT => {
                Plain::of(self.each(xs, ys.map(|ys| &**ys))?, bits)
            }
            // Too many to list: the operations an interval survives.
            _ => self.ranged(a, b),
        };
        made.map(|made| Rc::new(ValueSet::Plain(made)))
    }

    /// When one of the inputs is an address in the stack frame.
    fn framed(&self, a: &Rc<ValueSet>, b: Option<&Rc<ValueSet>>) -> Option<Rc<ValueSet>> {
        match (self.opcode, b.map(|b| &**b)) {
            (Copy, _) => Some(Rc::clone(a)),
            (IntAdd | IntSub, Some(b)) => self.moved(a, b),
            (IntAnd, Some(by)) => self.aligns(a, by).then(|| Rc::clone(a)),
            _ => None,
        }
    }

    /// The stack addresses of one input with each of the plain numbers of the other added to
    /// them, or taken from them. None when either is not listed, or the sums are too many to
    /// list or out of reach.
    fn moved(&self, a: &ValueSet, b: &ValueSet) -> Option<Rc<ValueSet>> {
        let (base, by) = match (a, b) {
            (ValueSet::Stack(base), ValueSet::Plain(by)) => (base, by),
            // A plain number less a stack address is neither.
            (ValueSet::Plain(by), ValueSet::Stack(base)) if self.opcode == IntAdd => (base, by),
            _ => return None,
        };
        let steps = by.members.as_ref()?.iter();
        let steps = steps
            .map(|number| signed(*number, by.bits))
            .collect::<Option<Vec<_>>>()?;
        let step_by = if self.opcode == IntSub {
            i128::checked_sub
        } else {
            i128::checked_add
        };
        let pairs = base
            .members
            .iter()
            .flat_map(|offset| steps.iter().map(move |step| (offset, step)));
        let made = pairs.map(|(offset, step)| step_by(*offset, *step));
        let made = made.collect::<Option<Vec<_>>>()?;
        let made = Stack::of(made, bits_of(self.size)?)?;
        Some(Rc::new(ValueSet::Stack(made)))
    }

    /// Whether a mask only aligns the stack pointer: the frame is taken to be aligned already.
    /// It keeps every bit but the low four.
    fn aligns(&self, a: &ValueSet, by: &ValueSet) -> bool {
        let (ValueSet::Stack(_), Some(Single::Number(by))) = (a, by.single()) else {
            return false;
        };
        mask(self.size).is_some_and(|full| by.trailing_zeros() >= 4 && by >> 4 == full >> 4)
    }

    /// Every result on listed inputs, cut to the result's width. None as soon as one is not
    /// known.
    fn each(&self, xs: &[u128], ys: Option<&[u128]>) -> Option<Vec<u128>> {
        let mut sizes = self.sizes.iter().chain([&self.size]);
        if sizes.any(|size| *size > WIDEST / 8) {
            return None;
        }
        let known = &|numbers: &[Word]| {
            let known = evaluate(self.opcode, numbers, self.sizes, self.size);
            known.map(|known| known.to::<u128>())
        };
        match ys {
            None => xs.iter().map(|x| known(&[Word::from(*x)])).collect(),
            Some(ys) => xs
                .iter()
                .flat_map(|x| ys.iter().map(|y| [Word::from(*x), Word::from(*y)]))
                .map(|pair| known(&pair))
                .collect(),
        }
    }

    /// What an interval becomes under the operations it survives.
    fn ranged(&self, a: &Plain, b: Option<&Plain>) -> Option<Plain> {
        let bits = bits_of(self.size)?;
        match (self.opcode, b) {
            // The sign bit is clear in all of them.
            (IntSExt, _) if !fits(a.high, a.bits - 1) => None,
            (Copy | IntZExt | IntSExt, _) => Plain::span(bits, a.stride, Some(a.low), Some(a.high)),
            (IntAdd, Some(b)) => {
                let (low, high) = (a.low.checked_add(b.low), a.high.checked_add(b.high));
                Plain::span(bits, a.stride.gcd(&b.stride), low, high)
            }
            (_, Some(b)) => self.ranged_by(a, b.single()?),
            _ => None,
        }
    }

    /// The same for the operations with one number on the right.
    fn ranged_by(&self, a: &Plain, by: u128) -> Option<Plain> {
        let bits = bits_of(self.size)?;
        // The interval with its bounds and its stride put through an operation, which gives
        // none for a number that 128 bits do not hold.
        let scaled = |grown: &dyn Fn(u128) -> Option<u128>| {
            Plain::span(bits, grown(a.stride)?, grown(a.low), grown(a.high))
        };
        match self.opcode {
            IntSub => {
                let (low, high) = (a.low.checked_sub(by), a.high.checked_sub(by));
                Plain::span(bits, a.stride, low, high)
            }
            IntMult => scaled(&|number| number.checked_mul(by)),
            IntLeft if by < u128::from(bits) => scaled(&|number| shifted(number, by as u32)),
            IntRight => {
                let by = u32::try_from(by).unwrap_or(u128::BITS);
                let right = |number: u128| Some(number.unbounded_shr(by));
                Plain::span(bits, 1, right(a.low), right(a.high))
            }
            IntAnd => Plain::span(bits, 1, Some(0), Some(a.high.min(by))),
            _ => None,
        }
    }
}

/// A number of `bits` bits read with a sign. What is past those bits, in a
/// number wider than its place, is kept.
fn signed(number: u128, bits: u32) -> Option<i128> {
    if bits >= WIDEST {
        return Some(number as i128);
    }
    let plain = i128::try_from(number).ok()?;
    Some(if fits(number, bits - 1) {
        plain
    } else {
        plain - (1 << bits)
    })
}

/// A number of a set, as [`evaluate`] takes it.
type Word = Uint<128, 2>;

/// `number << by`, when 128 bits hold it.
fn shifted(number: u128, by: u32) -> Option<u128> {
    let made = number.checked_shl(by)?;
    (made >> by == number).then_some(made)
}

#[cfg(test)]
mod tests {
    use super::*;
    use ouro_core::Opcode::{BoolNot, CallOther, IntDiv, IntEqual, IntOr, IntSLess, IntXor, Piece};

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
        let set = Stack::of(numbers.to_vec(), 64).expect("a set of these");
        Rc::new(ValueSet::Stack(set))
    }

    fn compute(
        opcode: Opcode,
        inputs: &[Rc<ValueSet>],
        sizes: &[u32],
        size: u32,
    ) -> Option<Rc<ValueSet>> {
        let computation = Computation {
            opcode,
            sizes,
            size,
        };
        computation.of(inputs)
    }

    /// The computation on eight-byte inputs, with an eight-byte result.
    fn of(opcode: Opcode, inputs: &[Rc<ValueSet>]) -> Option<Rc<ValueSet>> {
        compute(opcode, inputs, &[8, 8][..inputs.len()], 8)
    }

    fn many() -> Vec<u128> {
        (0..40).collect()
    }

    #[test]
    fn listed_inputs_are_worked_out_number_by_number() {
        let sum = of(IntAdd, &[plain(&[1, 2], 64), plain(&[10, 20], 64)]);
        assert_eq!(sum, Some(plain(&[11, 12, 21, 22], 64)));
        let wrapped = of(IntSub, &[plain(&[0], 64), plain(&[1], 64)]);
        assert_eq!(wrapped, Some(plain(&[u128::from(u64::MAX)], 64)));
        assert_eq!(of(BoolNot, &[plain(&[0, 1], 8)]), Some(plain(&[0, 1], 64)));
        // What the computation leaves uncut is cut to the result's width.
        let cut = compute(IntOr, &[plain(&[0x1FF], 8), plain(&[0], 8)], &[1, 1], 1);
        assert_eq!(cut, Some(plain(&[0xFF], 8)));
    }

    #[test]
    fn one_result_that_is_not_known_leaves_none_known() {
        let by_zero = of(IntDiv, &[plain(&[8], 64), plain(&[2, 0], 64)]);
        assert_eq!(by_zero, None);
        assert_eq!(of(CallOther, &[plain(&[8], 64)]), None);
        // Nor is one of a place with more bytes than a set has room for.
        let small = [plain(&[1], 8), plain(&[2], 8)];
        assert_eq!(compute(IntOr, &small, &[17, 1], 1), None);
        assert_eq!(compute(IntOr, &small, &[1, 1], 17), None);
        assert_eq!(
            of(IntDiv, &[plain(&[8], 64), plain(&[2, 4], 64)]),
            Some(plain(&[2, 4], 64))
        );
    }

    #[test]
    fn as_many_results_as_a_set_lists_are_worked_out_and_no_more() {
        let most: Vec<u128> = (0..1024).collect();
        let listed = of(IntAdd, &[plain(&most, 64), plain(&[1], 64)]);
        let ValueSet::Plain(listed) = &*listed.expect("a set") else {
            panic!("plain numbers add to plain numbers");
        };
        assert_eq!(
            listed.members.as_ref().map(|members| members.len()),
            Some(1024)
        );
        // Forty by forty is too many: the sum of two intervals.
        let sum = of(IntAdd, &[plain(&many(), 64), plain(&many(), 64)]);
        assert_eq!(sum, Some(plain(&(0..79).collect::<Vec<_>>(), 64)));
        // An exclusive or of too many is not known at all.
        assert_eq!(of(IntXor, &[plain(&many(), 64), plain(&many(), 64)]), None);
        // Twenty-five by forty is a thousand pairs, and each is worked out;
        // twenty-five by forty-one is one pair too many.
        let few: Vec<u128> = (0..25).collect();
        let worked = of(IntXor, &[plain(&few, 64), plain(&many(), 64)]);
        assert_eq!(worked, Some(plain(&(0..64).collect::<Vec<_>>(), 64)));
        let more: Vec<u128> = (0..41).collect();
        assert_eq!(of(IntXor, &[plain(&few, 64), plain(&more, 64)]), None);
    }

    #[test]
    fn an_interval_survives_a_copy_and_a_widening() {
        let wide = interval(32, 4, 8, 8000);
        for opcode in [Copy, IntZExt, IntSExt] {
            assert_eq!(
                of(opcode, &[Rc::clone(&wide)]),
                Some(interval(64, 4, 8, 8000))
            );
        }
        // With the sign bit set in some, widening with a sign is not known.
        let signed = interval(16, 1, 0, 0x8000);
        assert_eq!(of(IntSExt, &[Rc::clone(&signed)]), None);
        assert_eq!(of(IntZExt, &[signed]), Some(interval(64, 1, 0, 0x8000)));
        // A narrower result than the numbers has no such interval.
        assert_eq!(compute(Copy, &[wide], &[4], 1), None);
    }

    #[test]
    fn an_interval_survives_a_sum_and_a_difference() {
        let wide = interval(64, 4, 8, 8000);
        let sum = of(IntAdd, &[Rc::clone(&wide), plain(&[2, 8], 64)]);
        assert_eq!(sum, Some(interval(64, 2, 10, 8008)));
        let less = of(IntSub, &[Rc::clone(&wide), plain(&[8], 64)]);
        assert_eq!(less, Some(interval(64, 4, 0, 7992)));
        // Below zero there is no interval, nor with more than one number taken away.
        assert_eq!(of(IntSub, &[Rc::clone(&wide), plain(&[9], 64)]), None);
        assert_eq!(of(IntSub, &[Rc::clone(&wide), plain(&[1, 2], 64)]), None);
        // Past the width there is none either, even past all 128 bits.
        let top = interval(128, 1, 0, u128::MAX);
        let past = compute(IntAdd, &[Rc::clone(&top), plain(&[1], 128)], &[16, 16], 16);
        assert_eq!(past, None);
        let past = of(IntAdd, &[wide, plain(&[u128::from(u64::MAX)], 64)]);
        assert_eq!(past, None);
    }

    #[test]
    fn an_interval_survives_a_product_and_a_shift() {
        let wide = interval(64, 4, 8, 8000);
        let product = of(IntMult, &[Rc::clone(&wide), plain(&[3], 64)]);
        assert_eq!(product, Some(interval(64, 12, 24, 24000)));
        let nothing = of(IntMult, &[Rc::clone(&wide), plain(&[0], 64)]);
        assert_eq!(nothing, Some(plain(&[0], 64)));
        let left = of(IntLeft, &[Rc::clone(&wide), plain(&[2], 64)]);
        assert_eq!(left, Some(interval(64, 16, 32, 32000)));
        let right = of(IntRight, &[Rc::clone(&wide), plain(&[2], 64)]);
        assert_eq!(right, Some(interval(64, 1, 2, 2000)));
        let gone = of(IntRight, &[Rc::clone(&wide), plain(&[u128::MAX], 64)]);
        assert_eq!(gone, Some(plain(&[0], 64)));
        // A shift by the width or more, or by more than one number, is not known.
        assert_eq!(of(IntLeft, &[Rc::clone(&wide), plain(&[64], 64)]), None);
        assert_eq!(of(IntLeft, &[Rc::clone(&wide), plain(&[1, 2], 64)]), None);
        // Not even nought alone, as an interval no solve makes, is shifted by its width.
        let nought = interval(64, 1, 0, 0);
        assert_eq!(of(IntLeft, &[nought, plain(&[64], 64)]), None);
        assert_eq!(of(IntMult, &[Rc::clone(&wide), plain(&[1, 2], 64)]), None);
        // A product or a shift past the width is not known, nor one past 128 bits.
        let big = plain(&[1 << 62], 64);
        assert_eq!(of(IntMult, &[Rc::clone(&wide), Rc::clone(&big)]), None);
        assert_eq!(of(IntLeft, &[Rc::clone(&wide), plain(&[63], 64)]), None);
        let top = interval(128, 1, 0, u128::MAX);
        let sizes = [16, 16];
        let past = compute(IntMult, &[Rc::clone(&top), plain(&[2], 128)], &sizes, 16);
        assert_eq!(past, None);
        let past = compute(IntLeft, &[top, plain(&[1], 128)], &sizes, 16);
        assert_eq!(past, None);
    }

    #[test]
    fn a_mask_bounds_an_interval() {
        let wide = interval(64, 4, 8, 8000);
        let masked = of(IntAnd, &[Rc::clone(&wide), plain(&[0xFF], 64)]);
        assert_eq!(masked, Some(plain(&(0..256).collect::<Vec<_>>(), 64)));
        let loose = of(IntAnd, &[Rc::clone(&wide), plain(&[0xFFFF], 64)]);
        assert_eq!(loose, Some(interval(64, 1, 0, 8000)));
        assert_eq!(of(IntAnd, &[Rc::clone(&wide), plain(&[1, 3], 64)]), None);
        // No other operation says anything of an interval.
        assert_eq!(of(IntOr, &[Rc::clone(&wide), plain(&[1], 64)]), None);
        assert_eq!(of(IntEqual, &[wide, plain(&[1], 64)]), None);
    }

    #[test]
    fn a_stack_address_moved_by_plain_numbers_is_a_stack_address() {
        let frame = offsets(&[-8, 0]);
        let down = plain(&[u128::from(u64::MAX) - 15, 8], 64);
        let sum = of(IntAdd, &[Rc::clone(&frame), Rc::clone(&down)]);
        assert_eq!(sum, Some(offsets(&[-24, -16, 0, 8])));
        let sum = of(IntAdd, &[Rc::clone(&down), Rc::clone(&frame)]);
        assert_eq!(sum, Some(offsets(&[-24, -16, 0, 8])));
        let less = of(IntSub, &[Rc::clone(&frame), Rc::clone(&down)]);
        assert_eq!(less, Some(offsets(&[-16, -8, 8, 16])));
        // A plain number less a stack address is none, nor are two of them added.
        assert_eq!(of(IntSub, &[Rc::clone(&down), Rc::clone(&frame)]), None);
        assert_eq!(of(IntAdd, &[Rc::clone(&frame), Rc::clone(&frame)]), None);
        assert_eq!(of(IntSub, &[Rc::clone(&frame), Rc::clone(&frame)]), None);
        // Nor one moved by numbers too many to list.
        assert_eq!(
            of(IntAdd, &[Rc::clone(&frame), interval(64, 1, 0, 5000)]),
            None
        );
        // The result is as wide as the operation says.
        let narrow = compute(IntAdd, &[frame, plain(&[8], 64)], &[8, 8], 4);
        let expected = Stack::of(vec![0, 8], 32).expect("a set");
        assert_eq!(narrow, Some(Rc::new(ValueSet::Stack(expected))));
    }

    #[test]
    fn a_step_has_the_sign_of_its_own_width() {
        // 0xF8 is minus eight as one byte, and 248 as a number of two.
        let frame = offsets(&[0]);
        let byte = compute(IntAdd, &[Rc::clone(&frame), plain(&[0xF8], 8)], &[8, 1], 8);
        assert_eq!(byte, Some(offsets(&[-8])));
        let word = compute(IntAdd, &[Rc::clone(&frame), plain(&[0xF8], 16)], &[8, 2], 8);
        assert_eq!(word, Some(offsets(&[248])));
        // A number wider than its place keeps what is past the place.
        let odd = compute(IntAdd, &[Rc::clone(&frame), plain(&[0x1F8], 8)], &[8, 1], 8);
        assert_eq!(odd, Some(offsets(&[0xF8])));
        let whole = plain(&[u128::MAX], 128);
        let sizes = [8, 16];
        assert_eq!(
            compute(IntAdd, &[Rc::clone(&frame), whole], &sizes, 8),
            Some(offsets(&[-1]))
        );
        // Of one that 127 bits do not hold, in a narrower place, nothing is known.
        let wide = plain(&[u128::MAX], 64);
        assert_eq!(of(IntAdd, &[frame, wide]), None);
    }

    #[test]
    fn more_sums_than_a_set_lists_are_not_known_nor_is_one_out_of_reach() {
        let base = offsets(&(0..40).map(|n| 1000 * n).collect::<Vec<_>>());
        assert_eq!(of(IntAdd, &[Rc::clone(&base), plain(&many(), 64)]), None);
        let few: Vec<u128> = (0..25).collect();
        assert!(of(IntAdd, &[base, plain(&few, 64)]).is_some());
        let edge = Rc::new(ValueSet::Stack(Stack::one(i128::MAX, 64)));
        assert_eq!(of(IntAdd, &[Rc::clone(&edge), plain(&[1], 64)]), None);
        let edge = Rc::new(ValueSet::Stack(Stack::one(i128::MIN, 64)));
        assert_eq!(of(IntSub, &[edge, plain(&[1], 64)]), None);
    }

    #[test]
    fn a_stack_address_is_copied_and_aligned_as_it_is() {
        let frame = offsets(&[-8, 0]);
        let copied = of(Copy, &[Rc::clone(&frame)]).expect("a set");
        assert!(Rc::ptr_eq(&copied, &frame));
        let align = plain(&[u128::from(u64::MAX) - 15], 64);
        let aligned = of(IntAnd, &[Rc::clone(&frame), align]);
        assert!(Rc::ptr_eq(&aligned.expect("a set"), &frame));
        // A mask that does more than align, or is not one number, says nothing.
        for mask in [plain(&[0xFFF0], 64), plain(&[u128::from(u64::MAX) - 7], 64)] {
            assert_eq!(of(IntAnd, &[Rc::clone(&frame), mask]), None);
        }
        let two = plain(&[u128::from(u64::MAX) - 15, u128::from(u64::MAX) - 31], 64);
        assert_eq!(of(IntAnd, &[Rc::clone(&frame), two]), None);
        // Nor does a mask that is itself a stack address, or one masked by it.
        assert_eq!(of(IntAnd, &[Rc::clone(&frame), offsets(&[-16])]), None);
        assert_eq!(of(IntAnd, &[Rc::clone(&frame), offsets(&[16])]), None);
        let align = plain(&[u128::from(u64::MAX) - 15], 64);
        assert_eq!(of(IntAnd, &[align, Rc::clone(&frame)]), None);
        // No other operation keeps a stack address, and a copy keeps its first input.
        assert_eq!(of(IntOr, &[Rc::clone(&frame), plain(&[1], 64)]), None);
        assert_eq!(of(IntSExt, &[Rc::clone(&frame)]), None);
        let first = plain(&[7], 64);
        let copied = of(Copy, &[Rc::clone(&first), frame]);
        assert!(Rc::ptr_eq(&copied.expect("a set"), &first));
    }

    #[test]
    fn other_than_one_or_two_inputs_or_a_wider_result_is_not_known() {
        assert_eq!(of(Copy, &[]), None);
        let one = plain(&[1], 64);
        let three = [Rc::clone(&one), Rc::clone(&one), Rc::clone(&one)];
        assert_eq!(compute(IntAdd, &three, &[8, 8, 8], 8), None);
        assert_eq!(compute(Copy, &[Rc::clone(&one)], &[8], 17), None);
    }

    #[test]
    fn odd_inputs_are_worked_out_as_far_as_they_can_be() {
        let one = plain(&[1], 64);
        assert_eq!(of(IntAdd, &[Rc::clone(&one)]), None);
        assert_eq!(of(Piece, &[Rc::clone(&one)]), None);
        // A number wider than its place is cut to it, which makes this one -1.
        let odd = plain(&[0x1FF], 8);
        let less = compute(IntSLess, &[odd, one], &[1, 1], 1);
        assert_eq!(less, Some(plain(&[1], 8)));
    }
}
