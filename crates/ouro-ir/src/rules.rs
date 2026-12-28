//! The rules of the group `simplify`: `passes/pcode/simplify.py`, a function here
//! for each function there, under the same name and asked in the same order.
//!
//! A rule is given one computation and a builder. It answers with the value
//! that should stand in for the computation's result, or with nothing.
//!
//! The Python reads `x, y = op.inputs` and `inner[1]` and fails when an
//! operation has too few inputs. Here [`two`] and [`at`] stop instead, and
//! the Python is left to fail in its own words.

use smallvec::SmallVec;

use crate::Stop;
use crate::function::{Function, OpId, Operands, ValueId};
use crate::kinds::{self, Kind, Pcode};
use crate::rewrite::Builder;
use ouro_core::Opcode::{
    self, BoolAnd, BoolNot, BoolOr, BoolXor, Copy, FloatEqual, FloatNotEqual, IntAdd, IntAnd,
    IntCarry, IntDiv, IntEqual, IntLeft, IntLess, IntLessEqual, IntMult, IntNotEqual, IntOr,
    IntRem, IntRight, IntSBorrow, IntSCarry, IntSExt, IntSLess, IntSLessEqual, IntSRight, IntSub,
    IntXor, IntZExt, Piece, SubPiece,
};
use ouro_core::evaluate;
use ouro_core::number::{Number, ONE, ZERO, mask};

/// What a rule answers: a value to stand in for the computation, or nothing.
pub(crate) type Answer = Result<Option<ValueId>, Stop>;

/// One rule, with the name its Python function has.
pub struct Rule {
    /// The name of the function in `passes/pcode/simplify.py`.
    pub name: &'static str,
    pub(crate) apply: fn(&mut Builder<'_>, OpId) -> Answer,
}

/// Makes the table entry of the rule that is the function of that name.
macro_rules! rule {
    ($function:ident) => {
        Rule {
            name: stringify!($function),
            apply: $function,
        }
    };
}
// The other groups make their entries the same way.
pub(crate) use rule;

const FOLD: Rule = rule!(fold_constants);
const IDENTITIES: Rule = rule!(identities);
const GOES_RIGHT: Rule = rule!(constant_goes_right);
const OVERFLOW: Rule = rule!(nothing_overflows_from_zero);

/// The rules of a kind of operation, in the order they are asked: what
/// `rules._GROUPS["simplify"]` holds once `passes/pcode/simplify.py` is loaded. A
/// test on the Python side holds the two against each other by name.
pub(crate) fn of(opcode: Opcode) -> &'static [Rule] {
    match opcode {
        Copy => &[FOLD, rule!(copy_is_its_input)],
        IntEqual | IntNotEqual => &[FOLD, GOES_RIGHT, rule!(equality)],
        IntLess => &[FOLD, rule!(unsigned_less)],
        IntZExt | IntSExt => &[FOLD, rule!(widening_twice_widens_once)],
        IntAdd => &[
            FOLD,
            IDENTITIES,
            GOES_RIGHT,
            rule!(constants_added_twice_add_once),
        ],
        IntSub => &[
            FOLD,
            IDENTITIES,
            rule!(subtracting_a_constant_adds_its_negative),
        ],
        IntCarry | IntSCarry => &[FOLD, GOES_RIGHT, OVERFLOW],
        IntSBorrow => &[FOLD, OVERFLOW],
        IntXor | IntAnd | IntOr | IntMult | BoolXor => &[FOLD, IDENTITIES, GOES_RIGHT],
        IntLeft | IntRight | IntSRight => &[FOLD, IDENTITIES],
        BoolNot => &[FOLD, rule!(negation)],
        BoolAnd => &[FOLD, IDENTITIES, GOES_RIGHT, rule!(less_and_not_equal)],
        BoolOr => &[FOLD, IDENTITIES, GOES_RIGHT, rule!(less_or_equal)],
        Piece => &[FOLD, rule!(whole_of_its_parts)],
        SubPiece => &[FOLD, rule!(part_of_a_whole)],
        _ => &[FOLD],
    }
}

/// `x, y = values`: both of exactly two.
pub(crate) fn two(values: &[ValueId]) -> Result<(ValueId, ValueId), Stop> {
    match values {
        [x, y] => Ok((*x, *y)),
        _ => Err(Stop::NotRepeated(
            "a computation that has not just two inputs",
        )),
    }
}

/// `values[index]`.
pub(crate) fn at(values: &[ValueId], index: usize) -> Result<ValueId, Stop> {
    values
        .get(index)
        .copied()
        .ok_or(Stop::NotRepeated("a computation with too few inputs"))
}

/// `match(value, name)` of `passes/pcode/rules.py`: the inputs of the computation
/// that made `value`, if it is of this kind.
pub(crate) fn inputs_of(function: &Function, value: ValueId, opcode: Opcode) -> Option<Operands> {
    let maker = function.maker(value)?;
    (function[maker].kind == opcode).then(|| function[maker].operands.clone())
}

/// `_sides`: the two inputs of the computation that made `value`, if it is of
/// this kind.
fn sides(
    function: &Function,
    value: ValueId,
    opcode: Opcode,
) -> Result<Option<(ValueId, ValueId)>, Stop> {
    let Some(found) = inputs_of(function, value, opcode) else {
        return Ok(None);
    };
    Ok(Some((at(&found, 0)?, at(&found, 1)?)))
}

/// `is_truth` of `passes/pcode/rules.py`: whether a value can only be zero or one.
fn is_truth(function: &Function, value: ValueId) -> bool {
    let made = function.maker(value).map(|maker| &function[maker].kind);
    match made {
        Some(Kind::Pcode(Pcode::Const { value })) => *value <= 1,
        Some(Kind::Compute(opcode)) => kinds::is_truth(*opcode),
        _ => false,
    }
}

/// `same` of `passes/pcode/rules.py`: whether two values are surely equal, being
/// one value or one constant.
fn same(function: &Function, a: ValueId, b: ValueId) -> Result<bool, Stop> {
    if a == b {
        return Ok(true);
    }
    let (x, y) = (function.constant(a), function.constant(b));
    Ok(x.is_some() && x == y && function.size_of(a)? == function.size_of(b)?)
}

/// `a - b & _mask(size)`, when a number holds it. Wider than that it is the
/// plain difference, or more than any constant there is where `b` is more.
fn less(a: Number, b: Number, size: u32) -> Option<Number> {
    match mask(size) {
        Some(mask) => Some(a.wrapping_sub(b) & mask),
        None => a.checked_sub(b),
    }
}

/// `a + b & _mask(size)`, when a number holds it.
fn sum(a: Number, b: Number, size: u32) -> Option<Number> {
    match mask(size) {
        Some(mask) => Some(a.wrapping_add(b) & mask),
        None => a.checked_add(b),
    }
}

/// `_apart`: a value as another one and the constant added to it.
fn apart(function: &Function, value: ValueId) -> Result<(ValueId, Number), Stop> {
    if let Some((base, added)) = sides(function, value, IntAdd)?
        && let Some(number) = function.constant(added)
    {
        return Ok((base, number));
    }
    Ok((value, ZERO))
}

/// `_is_difference`: whether `value` is `x - y`, which is written as a sum
/// where `y` is a constant.
fn is_difference(
    function: &Function,
    value: ValueId,
    x: ValueId,
    y: ValueId,
) -> Result<bool, Stop> {
    if let Some(parts) = sides(function, value, IntSub)? {
        return Ok(parts.0 == x && same(function, parts.1, y)?);
    }
    let Some(k) = function.constant(y) else {
        return Ok(false);
    };
    let (base, number) = apart(function, x)?;
    let (over, added) = apart(function, value)?;
    Ok(over == base && Some(added) == less(number, k, function.size_of(x)?))
}

/// `_is_equality`: whether the two of `pair` are equal just where `x` and `y`
/// are. They are the same two, or what [`equality`] makes of them where one
/// is a sum or a difference and the other a constant.
fn is_equality(
    function: &Function,
    pair: (ValueId, ValueId),
    x: ValueId,
    y: ValueId,
) -> Result<bool, Stop> {
    if (same(function, pair.0, x)? && same(function, pair.1, y)?)
        || (same(function, pair.0, y)? && same(function, pair.1, x)?)
    {
        return Ok(true);
    }
    for (whole, other) in [(x, y), (y, x)] {
        let Some(k) = function.constant(other) else {
            continue;
        };
        let (base, number) = apart(function, whole)?;
        if pair.0 == base
            && let Some(asked) = function.constant(pair.1)
            && Some(asked) == less(k, number, function.size_of(whole)?)
        {
            return Ok(true);
        }
        if k == ZERO {
            for opcode in [IntSub, IntXor] {
                if let Some(parts) = sides(function, whole, opcode)? {
                    return is_equality(function, pair, parts.0, parts.1);
                }
            }
        }
    }
    Ok(false)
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

fn identities(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let opcode = b.opcode;
    let (x, y) = two(&function[op].operands)?;
    let right = function.constant(y);
    if right == Some(ZERO) {
        if matches!(
            opcode,
            IntAdd | IntSub | IntOr | IntXor | IntLeft | IntRight | IntSRight | BoolOr | BoolXor
        ) {
            return Ok(Some(x));
        }
        if matches!(opcode, IntAnd | IntMult | BoolAnd) {
            return Ok(Some(b.constant(ZERO)));
        }
    }
    if right == Some(ONE) && opcode == IntMult {
        return Ok(Some(x));
    }
    if right == Some(ONE) && opcode == BoolAnd && is_truth(function, x) {
        return Ok(Some(x));
    }
    if right.is_some() && right == mask(b.size) && opcode == IntAnd {
        return Ok(Some(x));
    }
    if x == y {
        if matches!(opcode, IntAnd | IntOr | BoolAnd | BoolOr) {
            return Ok(Some(x));
        }
        if matches!(opcode, IntXor | IntSub | BoolXor) {
            return Ok(Some(b.constant(ZERO)));
        }
    }
    Ok(None)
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

/// Whether a constant is another number, signed or not, once cut to `size` bytes.
fn cut_changes(function: &Function, value: ValueId, size: u32) -> Result<bool, Stop> {
    let Some(known) = function.constant(value) else {
        return Ok(false);
    };
    let Some(kept) = mask(size) else {
        return Ok(false);
    };
    // Below zero, every bit from the part's sign on is set. No constant wider
    // than a number is below zero.
    let all = mask(function.size_of(value)?);
    Ok(known > kept && all.is_none_or(|all| known <= all - (kept >> 1_usize) - ONE))
}

/// Whether the low part of a value is plain to see: the value is a narrower
/// one widened, two parts side by side, or a constant.
fn has_plain_low_part(function: &Function, value: ValueId) -> bool {
    let made = function.maker(value).map(|made| &function[made].kind);
    matches!(made, Some(Kind::Compute(IntZExt | IntSExt | Piece)))
        || function.constant(value).is_some()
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
    // What made the whole is asked once, and every case below is one answer to it.
    let Some(maker) = function.maker(whole) else {
        return Ok(None);
    };
    let Kind::Compute(opcode) = function[maker].kind else {
        return Ok(None);
    };
    let inner = function[maker].operands.clone();
    // Whether the part ends within the first `narrow` bytes of the whole.
    let ends_within = |narrow: u32| {
        skip.checked_add(Number::from(size))
            .is_some_and(|end| end <= narrow)
    };
    match opcode {
        Piece => {
            let (high, low) = two(&inner)?;
            let low_size = function.size_of(low)?;
            if ends_within(low_size) {
                let skip = b.constant_of(skip, 4);
                return Ok(Some(b.op(SubPiece, &[low, skip])));
            }
            if skip >= low_size {
                let skip = b.constant_of(skip - Number::from(low_size), 4);
                return Ok(Some(b.op(SubPiece, &[high, skip])));
            }
        }
        // A quotient or remainder of two widened values is that of the values.
        IntDiv | IntRem if skip == 0 => {
            let mut narrow = Operands::new();
            for side in &inner {
                let Some(widened) = inputs_of(function, *side, IntZExt) else {
                    return Ok(None);
                };
                let value = at(&widened, 0)?;
                if function.size_of(value)? != size {
                    return Ok(None);
                }
                narrow.push(value);
            }
            return Ok(Some(b.op(opcode, &narrow)));
        }
        IntZExt | IntSExt => {
            let narrow = at(&inner, 0)?;
            let narrow_size = function.size_of(narrow)?;
            if ends_within(narrow_size) {
                let skip = b.constant_of(skip, 4);
                return Ok(Some(b.op(SubPiece, &[narrow, skip])));
            }
            if skip == 0 {
                return Ok(Some(b.op(opcode, &[narrow])));
            }
            if skip >= narrow_size && opcode == IntZExt {
                return Ok(Some(b.constant(ZERO)));
            }
        }
        SubPiece => {
            if let Some(first) = function.constant(at(&inner, 1)?) {
                let skip = b.constant_of(first.wrapping_add(skip), 4);
                return Ok(Some(b.op(SubPiece, &[inner[0], skip])));
            }
        }
        // The low part of a sum, product or bitwise result is that of the low parts.
        IntAdd | IntSub | IntMult | IntAnd | IntOr | IntXor
            if skip == 0
                && inner
                    .iter()
                    .any(|value| has_plain_low_part(function, *value)) =>
        {
            // An addend the cut would change may be an address, which has no name yet.
            if matches!(opcode, IntAdd | IntSub) {
                for value in &inner {
                    if cut_changes(function, *value, size)? {
                        return Ok(None);
                    }
                }
            }
            let zero = b.constant_of(ZERO, 4);
            let parts: Operands = inner
                .iter()
                .map(|value| b.op(SubPiece, &[*value, zero]))
                .collect();
            return Ok(Some(b.op(opcode, &parts)));
        }
        _ => {}
    }
    Ok(None)
}

fn whole_of_its_parts(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (high, low) = two(&function[op].operands)?;
    if function.constant(high) == Some(ZERO) {
        return Ok(Some(b.op(IntZExt, &[low])));
    }
    let (Some(top), Some(bottom)) = (
        inputs_of(function, high, SubPiece),
        inputs_of(function, low, SubPiece),
    ) else {
        return Ok(None);
    };
    let whole = at(&top, 0)?;
    let is_the_whole = whole == at(&bottom, 0)?
        && function.constant(at(&bottom, 1)?) == Some(ZERO)
        && function.constant(at(&top, 1)?) == Some(Number::from(function.size_of(low)?))
        && function.size_of(whole)? == b.size;
    Ok(is_the_whole.then_some(whole))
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

/// `NEGATED`: what a comparison turns into when its answer is negated, and
/// whether its two sides change places.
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

fn negation(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let inner = at(&function[op].operands, 0)?;
    if let Some(twice) = inputs_of(function, inner, BoolNot) {
        let first = at(&twice, 0)?;
        if is_truth(function, first) {
            return Ok(Some(first));
        }
    }
    let Some(maker) = function.maker(inner) else {
        return Ok(None);
    };
    let Some((other, swap)) = function[maker].kind.opcode().and_then(negated) else {
        return Ok(None);
    };
    let (x, y) = two(&function[maker].operands)?;
    Ok(Some(if swap {
        b.op(other, &[y, x])
    } else {
        b.op(other, &[x, y])
    }))
}

fn equality(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let opcode = b.opcode;
    let asks_equal = opcode == IntEqual;
    let (x, y) = two(&function[op].operands)?;
    let right = function.constant(y);
    if x == y {
        return Ok(Some(b.constant(Number::from(asks_equal))));
    }
    if let Some(right) = right {
        if is_truth(function, x) {
            // A truth value compared with zero or one is itself, or its negation.
            if right > 1 {
                return Ok(Some(b.constant(Number::from(!asks_equal))));
            }
            let is_itself = (right == 1) == asks_equal;
            return Ok(Some(if is_itself { x } else { b.op(BoolNot, &[x]) }));
        }
        // x + c == k is x == k - c, and x - y == 0 is x == y.
        if let Some(inner) = inputs_of(function, x, IntAdd)
            && let Some(c) = function.constant(at(&inner, 1)?)
            && let Some(moved) = less(right, c, function.size_of(x)?)
        {
            let moved = b.constant_of(moved, function.size_of(x)?);
            return Ok(Some(b.op(opcode, &[inner[0], moved])));
        }
        if right == 0 {
            for difference in [IntSub, IntXor] {
                if let Some(inner) = inputs_of(function, x, difference) {
                    let sides = [at(&inner, 0)?, at(&inner, 1)?];
                    return Ok(Some(b.op(opcode, &sides)));
                }
            }
        }
    }
    less_from_sign_and_overflow(b, [x, y])
}

/// The last part of `equality`: the sign of a difference `p - q`, held
/// against whether that difference overflowed, says which of the two is less.
fn less_from_sign_and_overflow(b: &mut Builder<'_>, sides: [ValueId; 2]) -> Answer {
    let function = &*b.function;
    let [left, right] = sides;
    for (first, second) in [(left, right), (right, left)] {
        let (Some(borrow), Some(sign)) = (
            inputs_of(function, first, IntSBorrow),
            inputs_of(function, second, IntSLess),
        ) else {
            continue;
        };
        if function.constant(at(&sign, 1)?) != Some(ZERO) {
            continue;
        }
        let (p, q) = two(&borrow)?;
        if is_difference(function, sign[0], p, q)? {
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

fn less_or_equal(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (left, right) = two(&function[op].operands)?;
    for (first, second) in [(left, right), (right, left)] {
        let Some(equal) = sides(function, first, IntEqual)? else {
            continue;
        };
        for (below, both) in [(IntSLess, IntSLessEqual), (IntLess, IntLessEqual)] {
            if let Some(lower) = sides(function, second, below)?
                && is_equality(function, equal, lower.0, lower.1)?
            {
                return Ok(Some(b.op(both, &[lower.0, lower.1])));
            }
        }
    }
    Ok(None)
}

fn less_and_not_equal(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (left, right) = two(&function[op].operands)?;
    for (first, second) in [(left, right), (right, left)] {
        let Some(differ) = sides(function, first, IntNotEqual)? else {
            continue;
        };
        for (both, below) in [(IntSLessEqual, IntSLess), (IntLessEqual, IntLess)] {
            if let Some(upto) = sides(function, second, both)?
                && is_equality(function, differ, upto.0, upto.1)?
            {
                return Ok(Some(b.op(below, &[upto.0, upto.1])));
            }
        }
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;
    // A computation no rule but the folding one is written for.
    use ouro_core::Opcode::IntNegative;

    fn names(opcode: Opcode) -> Vec<&'static str> {
        of(opcode).iter().map(|rule| rule.name).collect()
    }

    #[test]
    fn every_computation_is_folded_first() {
        assert_eq!(names(IntNegative), ["fold_constants"]);
        assert_eq!(
            names(IntAdd),
            [
                "fold_constants",
                "identities",
                "constant_goes_right",
                "constants_added_twice_add_once"
            ]
        );
        assert!(
            Opcode::ALL
                .iter()
                .all(|opcode| names(*opcode)[0] == "fold_constants")
        );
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
}
