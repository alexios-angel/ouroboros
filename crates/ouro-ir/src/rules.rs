//! The rules of the group `simplify`: constants folded, what does nothing
//! dropped, and the flag arithmetic of a processor read as the comparisons it
//! stands for. Every later pass relies on them having been applied.
//!
//! A rule is given one computation and a builder. It answers with the value
//! that should stand in for the computation's result, or with nothing. The
//! other groups of rules are in `known_bits`, `mba` and `double_prec`.

use smallvec::SmallVec;

use crate::Stop;
use crate::answer::{Answer, Builder, Rule};
use crate::function::{Function, OpId, Operands, ValueId};
use crate::inputs::{apart, sides, two};
pub(crate) use crate::inputs::{at, inputs_of};
use crate::kinds::{self, Kind, Pcode};
use ouro_core::Opcode::{
    self, BoolAnd, BoolNot, BoolOr, BoolXor, Copy, FloatEqual, FloatNotEqual, IntAdd, IntAnd,
    IntCarry, IntDiv, IntEqual, IntLeft, IntLess, IntLessEqual, IntMult, IntNotEqual, IntOr,
    IntRem, IntRight, IntSBorrow, IntSCarry, IntSExt, IntSLess, IntSLessEqual, IntSRight, IntSub,
    IntXor, IntZExt, Piece, SubPiece,
};
use ouro_core::evaluate;
use ouro_core::number::{Number, ONE, ZERO, mask};

/// How many differences from zero an equality is looked for behind. Code that never
/// runs may work out a value from itself, and then there is no last one.
const DEEPEST: usize = 16;

/// The rules for `==` and `!=`, in the order they are asked.
const EQUALITY: &[Rule] = &[
    fold_constants,
    constant_goes_right,
    equal_to_itself,
    truth_and_a_number,
    sum_and_a_number,
    difference_and_zero,
    less_from_sign_and_overflow,
];

/// The rules for a kind of operation, in the order they are asked. The first
/// that has an answer is the last that is asked.
pub(crate) fn of(opcode: Opcode) -> &'static [Rule] {
    match opcode {
        Copy => &[fold_constants, copy_is_its_input],
        IntEqual | IntNotEqual => EQUALITY,
        IntLess => &[fold_constants, unsigned_less],
        IntZExt | IntSExt => &[fold_constants, widening_twice_widens_once],
        IntAdd => &[
            fold_constants,
            identities,
            constant_goes_right,
            constants_added_twice_add_once,
        ],
        IntSub => &[
            fold_constants,
            identities,
            the_same_twice,
            subtracting_a_constant_adds_its_negative,
        ],
        IntCarry | IntSCarry => &[
            fold_constants,
            constant_goes_right,
            nothing_overflows_from_zero,
        ],
        IntSBorrow => &[fold_constants, nothing_overflows_from_zero],
        IntMult => &[fold_constants, identities, constant_goes_right],
        IntXor | IntAnd | IntOr | BoolXor => &[
            fold_constants,
            identities,
            the_same_twice,
            constant_goes_right,
        ],
        IntLeft | IntRight | IntSRight => &[fold_constants, identities],
        BoolNot => &[fold_constants, negated_twice, negated_comparison],
        BoolAnd | BoolOr => &[
            fold_constants,
            identities,
            the_same_twice,
            constant_goes_right,
            two_comparisons_make_one,
        ],
        Piece => &[fold_constants, nothing_above_widens, whole_of_its_parts],
        SubPiece => &[fold_constants, part_of_a_whole],
        _ => &[fold_constants],
    }
}

/// Whether a value can only be zero or one.
fn is_truth(function: &Function, value: ValueId) -> bool {
    let made = function.maker(value).map(|maker| &function[maker].kind);
    match made {
        Some(Kind::Pcode(Pcode::Const { value })) => *value <= 1,
        Some(Kind::Compute(opcode)) => kinds::is_truth(*opcode),
        _ => false,
    }
}

impl Function {
    /// Whether two values are surely equal, being one value or one constant.
    fn same(&self, a: ValueId, b: ValueId) -> Result<bool, Stop> {
        if a == b {
            return Ok(true);
        }
        let (x, y) = (self.constant(a), self.constant(b));
        Ok(x.is_some() && x == y && self.size_of(a)? == self.size_of(b)?)
    }
}

/// `a - b` in a value of `size` bytes, when a number holds it. In a value wider
/// than a number a difference below zero is longer than one.
pub(crate) fn less(a: Number, b: Number, size: u32) -> Option<Number> {
    match mask(size) {
        Some(mask) => Some(a.wrapping_sub(b) & mask),
        None => a.checked_sub(b),
    }
}

/// `a + b` in a value of `size` bytes, when a number holds it.
pub(crate) fn sum(a: Number, b: Number, size: u32) -> Option<Number> {
    match mask(size) {
        Some(mask) => Some(a.wrapping_add(b) & mask),
        None => a.checked_add(b),
    }
}

/// The two inputs of a computation, as [`two`] and [`sides`] give them.
type Sides = (ValueId, ValueId);

impl Function {
    /// Whether `value` is `x - y`, which is written as a sum where `y` is a
    /// constant.
    fn is_difference(&self, value: ValueId, (x, y): Sides) -> Result<bool, Stop> {
        if let Some(parts) = sides(self, value, IntSub)? {
            return Ok(parts.0 == x && self.same(parts.1, y)?);
        }
        let Some(k) = self.constant(y) else {
            return Ok(false);
        };
        let (base, number) = apart(self, x)?;
        let (over, added) = apart(self, value)?;
        Ok(over == base && Some(added) == less(number, k, self.size_of(x)?))
    }

    /// Whether the two of `pair` are equal just where `x` and `y` are. They
    /// are the same two, or what the rules make of an equality where one is a
    /// sum or a difference and the other a constant. Of differences from zero
    /// in one another it looks through `most`.
    fn is_equality(&self, pair: Sides, (x, y): Sides, most: usize) -> Result<bool, Stop> {
        if self.are_the_same(pair, (x, y))? || self.are_the_same(pair, (y, x))? {
            return Ok(true);
        }
        for turned in [(x, y), (y, x)] {
            if self.is_moved(pair, turned)? {
                return Ok(true);
            }
            if let Some(parts) = self.alike_at_zero(turned)?.filter(|_| most > 0) {
                return self.is_equality(pair, parts, most - 1);
            }
        }
        Ok(false)
    }

    fn are_the_same(&self, one: Sides, other: Sides) -> Result<bool, Stop> {
        Ok(self.same(one.0, other.0)? && self.same(one.1, other.1)?)
    }

    /// Whether `pair` is `x` and `k - c`, for a sum `x + c` and a constant `k`.
    fn is_moved(&self, pair: Sides, (sum, k): Sides) -> Result<bool, Stop> {
        let Some(k) = self.constant(k) else {
            return Ok(false);
        };
        let (base, number) = apart(self, sum)?;
        let asked = self.constant(pair.1).filter(|_| pair.0 == base);
        Ok(asked.is_some() && asked == less(k, number, self.size_of(sum)?))
    }

    /// The two that are equal just where `whole` is `k`: `k` is zero and
    /// `whole` the difference of the two.
    fn alike_at_zero(&self, (whole, k): Sides) -> Result<Option<Sides>, Stop> {
        if self.constant(k) != Some(ZERO) {
            return Ok(None);
        }
        let taken = sides(self, whole, IntSub)?;
        Ok(taken.or(sides(self, whole, IntXor)?))
    }
}

fn fold_constants(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let mut values: SmallVec<[Number; 2]> = SmallVec::new();
    for value in &function[op].operands {
        // Nearly always the first input already is no constant.
        let Some(number) = function.constant(*value) else {
            return Ok(None);
        };
        values.push(number);
    }
    if values.is_empty() {
        return Ok(None);
    }
    let sizes = function[op]
        .operands
        .iter()
        .map(|value| function.size_of(*value))
        .collect::<Result<SmallVec<[u32; 2]>, Stop>>()?;
    let known = evaluate(b.opcode, &values, &sizes, b.size);
    Ok(known.map(|known| b.constant(known)))
}

fn copy_is_its_input(b: &mut Builder<'_>, op: OpId) -> Answer {
    at(&b.function[op].operands, 0).map(Some)
}

/// What a number on the right leaves of the other input: all of it, or nothing.
fn identities(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (x, y) = two(&b.function[op].operands)?;
    let Some(right) = b.function.constant(y) else {
        return Ok(None);
    };
    if right == ZERO && matches!(b.opcode, IntAnd | IntMult | BoolAnd) {
        return Ok(Some(b.constant(ZERO)));
    }
    let changes_nothing = match b.opcode {
        IntMult => right == ONE,
        BoolAnd => right == ONE && is_truth(b.function, x),
        IntAnd => Some(right) == mask(b.size),
        _ => right == ZERO,
    };
    Ok(changes_nothing.then_some(x))
}

/// `x & x` and `x | x` are `x`, `x - x` and `x ^ x` are zero.
fn the_same_twice(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (x, y) = two(&b.function[op].operands)?;
    if x != y {
        return Ok(None);
    }
    let stays = matches!(b.opcode, IntAnd | IntOr | BoolAnd | BoolOr);
    Ok(Some(if stays { x } else { b.constant(ZERO) }))
}

fn constant_goes_right(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (x, y) = two(&function[op].operands)?;
    if function.constant(x).is_some() && function.constant(y).is_none() {
        let opcode = b.opcode;
        return Ok(Some(b.op(opcode, &[y, x])));
    }
    Ok(None)
}

fn subtracting_a_constant_adds_its_negative(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (x, y) = two(&b.function[op].operands)?;
    let right = b.function.constant(y);
    let Some(negative) = right.and_then(|right| less(ZERO, right, b.size)) else {
        return Ok(None);
    };
    let negative = b.constant(negative);
    Ok(Some(b.op(IntAdd, &[x, negative])))
}

fn constants_added_twice_add_once(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (x, y) = two(&function[op].operands)?;
    let right = function.constant(y);
    let inner = inputs_of(function, x, IntAdd);
    let (Some(right), Some(inner)) = (right, inner) else {
        return Ok(None);
    };
    let left = function.constant(at(&inner, 1)?);
    let Some(both) = left.and_then(|left| sum(left, right, b.size)) else {
        return Ok(None);
    };
    let both = b.constant(both);
    Ok(Some(b.op(IntAdd, &[inner[0], both])))
}

impl Function {
    /// Whether a constant is another number, signed or not, once cut to `size` bytes.
    fn cut_changes(&self, value: ValueId, size: u32) -> Result<bool, Stop> {
        let Some(known) = self.constant(value) else {
            return Ok(false);
        };
        let Some(kept) = mask(size) else {
            return Ok(false);
        };
        // Below zero, every bit from the part's sign on is set. No constant wider
        // than a number is below zero.
        let all = mask(self.size_of(value)?);
        Ok(known > kept && all.is_none_or(|all| known <= all - (kept >> 1_usize) - ONE))
    }
}

/// Whether the low part of a value is plain to see: the value is a narrower
/// one widened, two parts side by side, or a constant.
fn has_plain_low_part(function: &Function, value: ValueId) -> bool {
    let made = function.maker(value).map(|made| &function[made].kind);
    matches!(made, Some(Kind::Compute(IntZExt | IntSExt | Piece)))
        || function.constant(value).is_some()
}

/// A part of what a computation makes.
struct Part {
    /// The computation and what it reads.
    opcode: Opcode,
    inner: Operands,
    /// How many bytes come before the part, and how many it has.
    skip: Number,
    size: u32,
}

impl Part {
    /// Whether it ends within the first `narrow` bytes of the whole.
    fn ends_within(&self, narrow: u32) -> bool {
        let end = self.skip.checked_add(Number::from(self.size));
        end.is_some_and(|end| end <= narrow)
    }
}

fn part_of_a_whole(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (whole, shift) = two(&function[op].operands)?;
    let Some(skip) = function.constant(shift) else {
        return Ok(None);
    };
    let size = b.size;
    if skip == 0 && size == function.size_of(whole)? {
        return Ok(Some(whole));
    }
    // What made the whole is asked once, and each function below is the answer
    // to one kind of it.
    let Some(maker) = function.maker(whole) else {
        return Ok(None);
    };
    let Kind::Compute(opcode) = function[maker].kind else {
        return Ok(None);
    };
    let part = Part {
        opcode,
        inner: Operands::from_slice(&function[maker].operands),
        skip,
        size,
    };
    part_of_a_computation(b, &part)
}

fn part_of_a_computation(b: &mut Builder<'_>, part: &Part) -> Answer {
    match part.opcode {
        Piece => part_of_two(b, part),
        SubPiece => part_of_a_part(b, part),
        IntZExt | IntSExt => part_of_a_widened(b, part),
        IntDiv | IntRem if part.skip == 0 => low_part_of_a_quotient(b, part),
        IntAdd | IntSub | IntMult | IntAnd | IntOr | IntXor if part.skip == 0 => {
            low_part_of_a_sum(b, part)
        }
        _ => Ok(None),
    }
}

/// A part of two values side by side that lies within one is a part of that
/// one.
fn part_of_two(b: &mut Builder<'_>, part: &Part) -> Answer {
    let (high, low) = two(&part.inner)?;
    let low_size = b.function.size_of(low)?;
    let (side, skip) = if part.ends_within(low_size) {
        (low, part.skip)
    } else if part.skip >= low_size {
        (high, part.skip - Number::from(low_size))
    } else {
        return Ok(None);
    };
    let skip = b.constant_of(skip, 4);
    Ok(Some(b.op(SubPiece, &[side, skip])))
}

fn part_of_a_part(b: &mut Builder<'_>, part: &Part) -> Answer {
    let Some(first) = b.function.constant(at(&part.inner, 1)?) else {
        return Ok(None);
    };
    let skip = b.constant_of(first.wrapping_add(part.skip), 4);
    Ok(Some(b.op(SubPiece, &[part.inner[0], skip])))
}

/// A part of a widened value is one of the value, the value widened less, or
/// zeros that were put before it.
fn part_of_a_widened(b: &mut Builder<'_>, part: &Part) -> Answer {
    let narrow = at(&part.inner, 0)?;
    let narrow_size = b.function.size_of(narrow)?;
    if part.ends_within(narrow_size) {
        let skip = b.constant_of(part.skip, 4);
        return Ok(Some(b.op(SubPiece, &[narrow, skip])));
    }
    if part.skip == 0 {
        return Ok(Some(b.op(part.opcode, &[narrow])));
    }
    let is_zeros = part.skip >= narrow_size && part.opcode == IntZExt;
    Ok(is_zeros.then(|| b.constant(ZERO)))
}

/// A quotient or remainder of two widened values is that of the values.
fn low_part_of_a_quotient(b: &mut Builder<'_>, part: &Part) -> Answer {
    let function = &*b.function;
    let mut narrow = Operands::new();
    for side in &part.inner {
        let Some(widened) = inputs_of(function, *side, IntZExt) else {
            return Ok(None);
        };
        let value = at(&widened, 0)?;
        if function.size_of(value)? != part.size {
            return Ok(None);
        }
        narrow.push(value);
    }
    Ok(Some(b.op(part.opcode, &narrow)))
}

/// The low part of a sum, product or bitwise result is that of the low parts.
fn low_part_of_a_sum(b: &mut Builder<'_>, part: &Part) -> Answer {
    let function = &*b.function;
    let mut inner = part.inner.iter();
    if !inner.any(|value| has_plain_low_part(function, *value)) {
        return Ok(None);
    }
    // An addend the cut would change may be an address, which has no name yet.
    // And how far from the stack pointer something is says which object it is.
    let is_sum = matches!(part.opcode, IntAdd | IntSub);
    for value in part.inner.iter().filter(|_| is_sum) {
        if function.is_stack_pointer(*value) || function.cut_changes(*value, part.size)? {
            return Ok(None);
        }
    }
    let zero = b.constant_of(ZERO, 4);
    let cut = |value: &ValueId| b.op(SubPiece, &[*value, zero]);
    let parts: Operands = part.inner.iter().map(cut).collect();
    Ok(Some(b.op(part.opcode, &parts)))
}

fn nothing_above_widens(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (high, low) = two(&b.function[op].operands)?;
    let is_nothing = b.function.constant(high) == Some(ZERO);
    Ok(is_nothing.then(|| b.op(IntZExt, &[low])))
}

/// Two parts of a value, one right after the other, are one part of it, or all
/// of it. A processor moves 16 bytes as four parts, and that is a plain copy.
fn whole_of_its_parts(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (high, low) = two(&function[op].operands)?;
    let Some((whole, first)) = neighbours(function, high, low)? else {
        return Ok(None);
    };
    if function.size_of(whole)? == b.size {
        return Ok(Some(whole));
    }
    let first = b.constant_of(first, 4);
    Ok(Some(b.op(SubPiece, &[whole, first])))
}

/// The value that both are parts of, and where the low one begins in it, if the
/// high one begins where the low one ends.
fn neighbours(
    function: &Function,
    high: ValueId,
    low: ValueId,
) -> Result<Option<(ValueId, Number)>, Stop> {
    let parts = [high, low].map(|part| inputs_of(function, part, SubPiece));
    let [Some(top), Some(bottom)] = parts else {
        return Ok(None);
    };
    let whole = at(&bottom, 0)?;
    let (first, next) = (at(&bottom, 1)?, at(&top, 1)?);
    let first = function.constant(first);
    let size = Number::from(function.size_of(low)?);
    let end = first.and_then(|first| first.checked_add(size));
    let are_next = at(&top, 0)? == whole && end == function.constant(next);
    Ok(first.filter(|_| are_next).map(|first| (whole, first)))
}

fn widening_twice_widens_once(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let opcode = b.opcode;
    let input = at(&function[op].operands, 0)?;
    if let Some(inner) = inputs_of(function, input, IntZExt) {
        let narrow = at(&inner, 0)?;
        return Ok(Some(b.op(IntZExt, &[narrow])));
    }
    if opcode == IntSExt
        && let Some(inner) = inputs_of(function, input, IntSExt)
    {
        let narrow = at(&inner, 0)?;
        return Ok(Some(b.op(IntSExt, &[narrow])));
    }
    Ok(None)
}

/// What a comparison turns into when its answer is negated, and whether its
/// two sides change places.
const fn negated(opcode: Opcode) -> Option<(Opcode, bool)> {
    Some(match opcode {
        IntEqual => (IntNotEqual, false),
        IntNotEqual => (IntEqual, false),
        IntLess => (IntLessEqual, true),
        IntLessEqual => (IntLess, true),
        IntSLess => (IntSLessEqual, true),
        IntSLessEqual => (IntSLess, true),
        FloatEqual => (FloatNotEqual, false),
        FloatNotEqual => (FloatEqual, false),
        _ => return None,
    })
}

fn negated_twice(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let inner = at(&function[op].operands, 0)?;
    let Some(twice) = inputs_of(function, inner, BoolNot) else {
        return Ok(None);
    };
    let first = at(&twice, 0)?;
    Ok(is_truth(function, first).then_some(first))
}

fn negated_comparison(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let Some(maker) = function.maker(at(&function[op].operands, 0)?) else {
        return Ok(None);
    };
    let Some((other, swap)) = function[maker].kind.opcode().and_then(negated) else {
        return Ok(None);
    };
    let (x, y) = two(&function[maker].operands)?;
    let inputs = if swap { [y, x] } else { [x, y] };
    Ok(Some(b.op(other, &inputs)))
}

fn equal_to_itself(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (x, y) = two(&b.function[op].operands)?;
    let asks_equal = b.opcode == IntEqual;
    Ok((x == y).then(|| b.constant(Number::from(asks_equal))))
}

/// A truth value compared with zero or one is itself, or its negation.
fn truth_and_a_number(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (x, y) = two(&b.function[op].operands)?;
    let right = b.function.constant(y);
    let Some(right) = right.filter(|_| is_truth(b.function, x)) else {
        return Ok(None);
    };
    let asks_equal = b.opcode == IntEqual;
    if right > 1 {
        return Ok(Some(b.constant(Number::from(!asks_equal))));
    }
    let is_itself = (right == 1) == asks_equal;
    Ok(Some(if is_itself { x } else { b.op(BoolNot, &[x]) }))
}

/// `x + c == k` is `x == k - c`.
fn sum_and_a_number(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (whole, right) = two(&function[op].operands)?;
    let Some(k) = function.constant(right) else {
        return Ok(None);
    };
    let Some((x, added)) = sides(function, whole, IntAdd)? else {
        return Ok(None);
    };
    let size = function.size_of(whole)?;
    let moved = function.constant(added).and_then(|c| less(k, c, size));
    Ok(moved.map(|moved| {
        let moved = b.constant_of(moved, size);
        b.op(b.opcode, &[x, moved])
    }))
}

/// `x - y == 0` is `x == y`, and so is `x ^ y == 0`.
fn difference_and_zero(b: &mut Builder<'_>, op: OpId) -> Answer {
    let alike = b.function.alike_at_zero(two(&b.function[op].operands)?)?;
    Ok(alike.map(|(x, y)| b.op(b.opcode, &[x, y])))
}

/// The sign of a difference `p - q`, held against whether that difference
/// overflowed, says which of the two is less.
fn less_from_sign_and_overflow(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (left, right) = two(&function[op].operands)?;
    for (first, second) in [(left, right), (right, left)] {
        let Some(borrow) = sides(function, first, IntSBorrow)? else {
            continue;
        };
        let Some((sign, zero)) = sides(function, second, IntSLess)? else {
            continue;
        };
        if function.constant(zero) == Some(ZERO) && function.is_difference(sign, borrow)? {
            let (p, q) = borrow;
            return Ok(Some(if b.opcode == IntNotEqual {
                b.op(IntSLess, &[p, q])
            } else {
                b.op(IntSLessEqual, &[q, p])
            }));
        }
    }
    Ok(None)
}

fn nothing_overflows_from_zero(b: &mut Builder<'_>, op: OpId) -> Answer {
    let second = at(&b.function[op].operands, 1)?;
    if b.function.constant(second) == Some(ZERO) {
        return Ok(Some(b.constant(ZERO)));
    }
    Ok(None)
}

fn unsigned_less(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (x, y) = two(&function[op].operands)?;
    if function.constant(y) == Some(ZERO) || x == y {
        return Ok(Some(b.constant(ZERO)));
    }
    if function.constant(y) == Some(ONE) {
        let size = function.size_of(x)?;
        let zero = b.constant_of(ZERO, size);
        return Ok(Some(b.op(IntEqual, &[x, zero])));
    }
    if function.constant(x) == Some(ZERO) {
        let size = function.size_of(y)?;
        let zero = b.constant_of(ZERO, size);
        return Ok(Some(b.op(IntNotEqual, &[y, zero])));
    }
    Ok(None)
}

/// `x < y || x == y` is `x <= y`, and `x <= y && x != y` is `x < y`.
fn two_comparisons_make_one(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (left, right) = two(&b.function[op].operands)?;
    let one = compared_and_equal(b, (left, right))?;
    if one.is_some() {
        return Ok(one);
    }
    compared_and_equal(b, (right, left))
}

/// That one comparison, where the first of the two inputs asks whether `x`
/// and `y` are equal.
fn compared_and_equal(b: &mut Builder<'_>, (equal, other): Sides) -> Answer {
    let function = &*b.function;
    let (same, pairs) = if b.opcode == BoolOr {
        let pairs = [(IntSLess, IntSLessEqual), (IntLess, IntLessEqual)];
        (IntEqual, pairs)
    } else {
        let pairs = [(IntSLessEqual, IntSLess), (IntLessEqual, IntLess)];
        (IntNotEqual, pairs)
    };
    let Some(equal) = sides(function, equal, same)? else {
        return Ok(None);
    };
    for (asked, both) in pairs {
        if let Some((x, y)) = sides(function, other, asked)?
            && function.is_equality(equal, (x, y), DEEPEST)?
        {
            return Ok(Some(b.op(both, &[x, y])));
        }
    }
    Ok(None)
}

#[cfg(test)]
mod examples;

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::Build;
    use crate::heritage::simplify_once;
    use crate::kinds::Pcode;
    use crate::rewrite::{Apply, run_rules};
    use crate::testing::{RSP, back, x86_function};
    use crate::told::{cut, number, store, sum as sum_of};

    /// What the rules make of a computation of two constants, 4 bytes wide
    /// like its result, or nothing when they leave it.
    fn folded(opcode: Opcode, inputs: [u64; 2]) -> Option<Number> {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[]);
        let inputs = inputs.map(|number| build.constant(entry, number, 0));
        let made = build.op(entry, opcode, &inputs, 0);
        let last = build.other(entry, &[made], &[]);
        let mut function = build.done();
        run_rules(&mut function, &mut Apply::new(&[Group::Simplify])).unwrap();
        function.constant(function[last].operands[0])
    }

    #[test]
    fn every_computation_of_constants_is_folded_first() {
        let inputs = [[12, 5], [5, 12], [7, 7], [0, 1], [1, 0]];
        let asked = Opcode::ALL.iter().filter(|opcode| opcode.is_computation());
        let mut tried = 0;
        for (opcode, inputs) in asked.flat_map(|opcode| inputs.map(|inputs| (opcode, inputs))) {
            assert!(!of(*opcode).is_empty(), "{opcode:?}");
            let known = evaluate(*opcode, &inputs.map(Number::from), &[4, 4], 4);
            if known.is_some() {
                assert_eq!(folded(*opcode, inputs), known, "{opcode:?} {inputs:?}");
                tried += 1;
            }
        }
        assert!(tried > 100, "{tried}");
    }

    #[test]
    fn the_low_half_of_a_place_on_the_stack_keeps_how_far_it_is() {
        // `lea -8(%rsp), %rax; mov %eax, (%rsi)`, and the same for `rdi`.
        let made_by = |base: &str, opcode: &str| {
            let lines = [
                number("far", 8_u64.wrapping_neg(), 64),
                sum_of("at", opcode, [base, "far"]),
                cut("low", ["at", "zero"], 32),
                store("rsi", "low", 32),
                back(&["rax"]),
            ];
            let mut function = x86_function(&lines.concat());
            function.stack = Some(RSP);
            simplify_once(&mut function).unwrap();
            let mut ops = function.every_op();
            let store = ops.find(|op| function[*op].kind == Pcode::Store).unwrap();
            let stored = function.maker(function[store].operands[1]).unwrap();
            function[stored].kind.clone()
        };
        for opcode in ["int_add", "int_sub"] {
            assert_eq!(made_by("rsp", opcode), SubPiece, "{opcode}");
            assert_eq!(made_by("rdi", opcode), IntAdd, "{opcode}");
        }
    }

    #[test]
    fn a_sum_of_constants_keeps_to_its_width() {
        assert_eq!(sum(Number::from(0xff_u32), ONE, 1), Some(ZERO));
        assert_eq!(
            sum(Number::from(0xff_u32), ONE, 2),
            Some(Number::from(0x100_u32))
        );
        assert_eq!(sum(Number::MAX, ONE, 64), Some(ZERO));
        assert_eq!(sum(ONE, ONE, 65), Some(Number::from(2_u32)));
        assert_eq!(sum(Number::MAX, ONE, 65), None);
    }

    #[test]
    fn a_difference_of_constants_keeps_to_its_width() {
        assert_eq!(less(ZERO, ONE, 1), Some(Number::from(0xff_u32)));
        assert_eq!(less(ONE, ONE, 4), Some(ZERO));
        assert_eq!(less(ZERO, ONE, 16), Some(Number::from(u128::MAX)));
        assert_eq!(less(ZERO, ONE, 64), Some(Number::MAX));
        assert_eq!(less(ONE, ZERO, 65), Some(ONE));
        assert_eq!(less(ZERO, ONE, 65), None);
    }

    #[test]
    fn what_is_worked_out_from_itself_is_no_equality() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let [x, y] = [0, 1].map(|index| build.argument(entry, index));
        let zero = build.constant(entry, 0, 0);
        let [one, other] = [IntXor, IntSub].map(|opcode| build.op(entry, opcode, &[x, zero], 0));
        build.other(entry, &[one, other], &[]);
        let mut function = build.done();
        // Each is made of the other. Only in code that never runs is there such a circle.
        for (value, read) in [(one, other), (other, one)] {
            function.set_operand(function.maker(value).unwrap(), 0, read);
        }
        assert_eq!(
            function.is_equality((x, y), (one, zero), DEEPEST),
            Ok(false)
        );
    }
}
