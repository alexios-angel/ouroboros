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
use crate::kinds::opcode::{
    BOOL_AND, BOOL_NEGATE, BOOL_OR, BOOL_XOR, COPY, FLOAT_EQUAL, FLOAT_NOTEQUAL, INT_ADD, INT_AND,
    INT_CARRY, INT_DIV, INT_EQUAL, INT_LEFT, INT_LESS, INT_LESSEQUAL, INT_MULT, INT_NOTEQUAL,
    INT_OR, INT_REM, INT_RIGHT, INT_SBORROW, INT_SCARRY, INT_SEXT, INT_SLESS, INT_SLESSEQUAL,
    INT_SRIGHT, INT_SUB, INT_XOR, INT_ZEXT, PIECE, SUBPIECE,
};
use crate::kinds::{CONST, Kind, is_computation, is_truth as kind_is_truth};
use crate::number::{Number, ONE, ZERO, mask};
use crate::rewrite::Builder;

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
pub(crate) fn of(kind: Kind) -> &'static [Rule] {
    match kind {
        COPY => &[FOLD, rule!(copy_is_its_input)],
        INT_EQUAL | INT_NOTEQUAL => &[FOLD, GOES_RIGHT, rule!(equality)],
        INT_LESS => &[FOLD, rule!(unsigned_less)],
        INT_ZEXT | INT_SEXT => &[FOLD, rule!(widening_twice_widens_once)],
        INT_ADD => &[
            FOLD,
            IDENTITIES,
            GOES_RIGHT,
            rule!(constants_added_twice_add_once),
        ],
        INT_SUB => &[
            FOLD,
            IDENTITIES,
            rule!(subtracting_a_constant_adds_its_negative),
        ],
        INT_CARRY | INT_SCARRY => &[FOLD, GOES_RIGHT, OVERFLOW],
        INT_SBORROW => &[FOLD, OVERFLOW],
        INT_XOR | INT_AND | INT_OR | INT_MULT | BOOL_XOR => &[FOLD, IDENTITIES, GOES_RIGHT],
        INT_LEFT | INT_RIGHT | INT_SRIGHT => &[FOLD, IDENTITIES],
        BOOL_NEGATE => &[FOLD, rule!(negation)],
        BOOL_AND => &[FOLD, IDENTITIES, GOES_RIGHT, rule!(less_and_not_equal)],
        BOOL_OR => &[FOLD, IDENTITIES, GOES_RIGHT, rule!(less_or_equal)],
        PIECE => &[FOLD, rule!(whole_of_its_parts)],
        SUBPIECE => &[FOLD, rule!(part_of_a_whole)],
        _ if is_computation(kind) => &[FOLD],
        _ => &[],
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
pub(crate) fn inputs_of(function: &Function, value: ValueId, kind: Kind) -> Option<Operands> {
    let maker = function.maker(value)?;
    (function[maker].kind == kind).then(|| function[maker].operands.clone())
}

/// `_sides`: the two inputs of the computation that made `value`, if it is of
/// this kind.
fn sides(
    function: &Function,
    value: ValueId,
    kind: Kind,
) -> Result<Option<(ValueId, ValueId)>, Stop> {
    let Some(found) = inputs_of(function, value, kind) else {
        return Ok(None);
    };
    Ok(Some((at(&found, 0)?, at(&found, 1)?)))
}

/// `is_truth` of `passes/pcode/rules.py`: whether a value can only be zero or one.
fn is_truth(function: &Function, value: ValueId) -> bool {
    function.maker(value).is_some_and(|maker| {
        let made = &function[maker];
        if made.kind == CONST {
            made.number <= 1
        } else {
            kind_is_truth(made.kind)
        }
    })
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

/// `_apart`: a value as another one and the constant added to it.
fn apart(function: &Function, value: ValueId) -> Result<(ValueId, Number), Stop> {
    if let Some((base, added)) = sides(function, value, INT_ADD)?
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
    if let Some(parts) = sides(function, value, INT_SUB)? {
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
            for kind in [INT_SUB, INT_XOR] {
                if let Some(parts) = sides(function, whole, kind)? {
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
    match b
        .host
        .evaluate(function[op].kind, &values, &sizes, b.size)?
    {
        Some(known) => b.constant(known).map(Some),
        None => Ok(None),
    }
}

fn copy_is_its_input(b: &mut Builder<'_>, op: OpId) -> Answer {
    at(&b.function[op].operands, 0).map(Some)
}

fn identities(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let kind = function[op].kind;
    let (x, y) = two(&function[op].operands)?;
    let right = function.constant(y);
    if right == Some(ZERO) {
        if matches!(
            kind,
            INT_ADD
                | INT_SUB
                | INT_OR
                | INT_XOR
                | INT_LEFT
                | INT_RIGHT
                | INT_SRIGHT
                | BOOL_OR
                | BOOL_XOR
        ) {
            return Ok(Some(x));
        }
        if matches!(kind, INT_AND | INT_MULT | BOOL_AND) {
            return b.constant(ZERO).map(Some);
        }
    }
    if right == Some(ONE) && kind == INT_MULT {
        return Ok(Some(x));
    }
    if right == Some(ONE) && kind == BOOL_AND && is_truth(function, x) {
        return Ok(Some(x));
    }
    if right.is_some() && right == mask(b.size) && kind == INT_AND {
        return Ok(Some(x));
    }
    if x == y {
        if matches!(kind, INT_AND | INT_OR | BOOL_AND | BOOL_OR) {
            return Ok(Some(x));
        }
        if matches!(kind, INT_XOR | INT_SUB | BOOL_XOR) {
            return b.constant(ZERO).map(Some);
        }
    }
    Ok(None)
}

fn constant_goes_right(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (x, y) = two(&function[op].operands)?;
    if function.constant(x).is_some() && function.constant(y).is_none() {
        let kind = function[op].kind;
        return Ok(Some(b.op(kind, &[y, x])));
    }
    Ok(None)
}

fn subtracting_a_constant_adds_its_negative(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (x, y) = two(&b.function[op].operands)?;
    let Some(right) = b.function.constant(y) else {
        return Ok(None);
    };
    let negative = b.constant(right.wrapping_neg())?;
    Ok(Some(b.op(INT_ADD, &[x, negative])))
}

fn constants_added_twice_add_once(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (x, y) = two(&function[op].operands)?;
    let right = function.constant(y);
    let inner = inputs_of(function, x, INT_ADD);
    let (Some(right), Some(inner)) = (right, inner) else {
        return Ok(None);
    };
    let Some(left) = function.constant(at(&inner, 1)?) else {
        return Ok(None);
    };
    let sum = b.constant(left.wrapping_add(right))?;
    Ok(Some(b.op(INT_ADD, &[inner[0], sum])))
}

/// Whether a constant is another number, signed or not, once cut to `size` bytes.
fn cut_changes(function: &Function, value: ValueId, size: u32) -> Result<bool, Stop> {
    let Some(known) = function.constant(value) else {
        return Ok(false);
    };
    let all = mask(function.size_of(value)?).ok_or(Stop::NotRepeated("a wide constant"))?;
    let kept = mask(size).ok_or(Stop::NotRepeated("a wide part"))?;
    // Below zero, every bit from the part's sign on is set.
    Ok(known > kept && known <= all - (kept >> 1_usize) - ONE)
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
    let kind = function[maker].kind;
    let inner = function[maker].operands.clone();
    // Whether the part ends within the first `narrow` bytes of the whole.
    let ends_within = |narrow: u32| {
        skip.checked_add(Number::from(size))
            .is_some_and(|end| end <= narrow)
    };
    match kind {
        PIECE => {
            let (high, low) = two(&inner)?;
            let low_size = function.size_of(low)?;
            if ends_within(low_size) {
                let skip = b.constant_of(skip, 4)?;
                return Ok(Some(b.op(SUBPIECE, &[low, skip])));
            }
            if skip >= low_size {
                let skip = b.constant_of(skip - Number::from(low_size), 4)?;
                return Ok(Some(b.op(SUBPIECE, &[high, skip])));
            }
        }
        // A quotient or remainder of two widened values is that of the values.
        INT_DIV | INT_REM if skip == 0 => {
            let mut narrow = Operands::new();
            for side in &inner {
                let Some(widened) = inputs_of(function, *side, INT_ZEXT) else {
                    return Ok(None);
                };
                let value = at(&widened, 0)?;
                if function.size_of(value)? != size {
                    return Ok(None);
                }
                narrow.push(value);
            }
            return Ok(Some(b.op(kind, &narrow)));
        }
        INT_ZEXT | INT_SEXT => {
            let narrow = at(&inner, 0)?;
            let narrow_size = function.size_of(narrow)?;
            if ends_within(narrow_size) {
                let skip = b.constant_of(skip, 4)?;
                return Ok(Some(b.op(SUBPIECE, &[narrow, skip])));
            }
            if skip == 0 {
                return Ok(Some(b.op(kind, &[narrow])));
            }
            if skip >= narrow_size && kind == INT_ZEXT {
                return b.constant(ZERO).map(Some);
            }
        }
        SUBPIECE => {
            if let Some(first) = function.constant(at(&inner, 1)?) {
                let skip = b.constant_of(first.wrapping_add(skip), 4)?;
                return Ok(Some(b.op(SUBPIECE, &[inner[0], skip])));
            }
        }
        // The low part of a sum, product or bitwise result is that of the low parts.
        INT_ADD | INT_SUB | INT_MULT | INT_AND | INT_OR | INT_XOR
            if skip == 0
                && inner.iter().any(|value| {
                    let widened = function.maker(*value).is_some_and(|made| {
                        matches!(function[made].kind, INT_ZEXT | INT_SEXT | PIECE)
                    });
                    widened || function.constant(*value).is_some()
                }) =>
        {
            // An addend the cut would change may be an address, which has no name yet.
            if matches!(kind, INT_ADD | INT_SUB) {
                for value in &inner {
                    if cut_changes(function, *value, size)? {
                        return Ok(None);
                    }
                }
            }
            let zero = b.constant_of(ZERO, 4)?;
            let parts: Operands = inner
                .iter()
                .map(|value| b.op(SUBPIECE, &[*value, zero]))
                .collect();
            return Ok(Some(b.op(kind, &parts)));
        }
        _ => {}
    }
    Ok(None)
}

fn whole_of_its_parts(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (high, low) = two(&function[op].operands)?;
    if function.constant(high) == Some(ZERO) {
        return Ok(Some(b.op(INT_ZEXT, &[low])));
    }
    let (Some(top), Some(bottom)) = (
        inputs_of(function, high, SUBPIECE),
        inputs_of(function, low, SUBPIECE),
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
    let kind = function[op].kind;
    let input = at(&function[op].operands, 0)?;
    if let Some(inner) = inputs_of(function, input, INT_ZEXT) {
        let narrow = at(&inner, 0)?;
        return Ok(Some(b.op(INT_ZEXT, &[narrow])));
    }
    if kind == INT_SEXT
        && let Some(inner) = inputs_of(function, input, INT_SEXT)
    {
        let narrow = at(&inner, 0)?;
        return Ok(Some(b.op(INT_SEXT, &[narrow])));
    }
    Ok(None)
}

/// `NEGATED`: what a comparison turns into when its answer is negated, and
/// whether its two sides change places.
const fn negated(kind: Kind) -> Option<(Kind, bool)> {
    Some(match kind {
        INT_EQUAL => (INT_NOTEQUAL, false),
        INT_NOTEQUAL => (INT_EQUAL, false),
        INT_LESS => (INT_LESSEQUAL, true),
        INT_LESSEQUAL => (INT_LESS, true),
        INT_SLESS => (INT_SLESSEQUAL, true),
        INT_SLESSEQUAL => (INT_SLESS, true),
        FLOAT_EQUAL => (FLOAT_NOTEQUAL, false),
        FLOAT_NOTEQUAL => (FLOAT_EQUAL, false),
        _ => return None,
    })
}

fn negation(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let inner = at(&function[op].operands, 0)?;
    if let Some(twice) = inputs_of(function, inner, BOOL_NEGATE) {
        let first = at(&twice, 0)?;
        if is_truth(function, first) {
            return Ok(Some(first));
        }
    }
    let Some(maker) = function.maker(inner) else {
        return Ok(None);
    };
    let Some((other, swap)) = negated(function[maker].kind) else {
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
    let kind = function[op].kind;
    let asks_equal = kind == INT_EQUAL;
    let (x, y) = two(&function[op].operands)?;
    let right = function.constant(y);
    if x == y {
        return b.constant(Number::from(asks_equal)).map(Some);
    }
    if let Some(right) = right {
        if is_truth(function, x) {
            // A truth value compared with zero or one is itself, or its negation.
            if right > 1 {
                return b.constant(Number::from(!asks_equal)).map(Some);
            }
            let is_itself = (right == 1) == asks_equal;
            return Ok(Some(if is_itself {
                x
            } else {
                b.op(BOOL_NEGATE, &[x])
            }));
        }
        // x + c == k is x == k - c, and x - y == 0 is x == y.
        if let Some(inner) = inputs_of(function, x, INT_ADD)
            && let Some(c) = function.constant(at(&inner, 1)?)
        {
            let size = function.size_of(x)?;
            let moved = b.constant_of(right.wrapping_sub(c), size)?;
            return Ok(Some(b.op(kind, &[inner[0], moved])));
        }
        if right == 0 {
            for difference in [INT_SUB, INT_XOR] {
                if let Some(inner) = inputs_of(function, x, difference) {
                    let sides = [at(&inner, 0)?, at(&inner, 1)?];
                    return Ok(Some(b.op(kind, &sides)));
                }
            }
        }
    }
    less_from_sign_and_overflow(b, kind, [x, y])
}

/// The last part of `equality`: the sign of a difference `p - q`, held
/// against whether that difference overflowed, says which of the two is less.
fn less_from_sign_and_overflow(b: &mut Builder<'_>, kind: Kind, sides: [ValueId; 2]) -> Answer {
    let function = &*b.function;
    let [left, right] = sides;
    for (first, second) in [(left, right), (right, left)] {
        let (Some(borrow), Some(sign)) = (
            inputs_of(function, first, INT_SBORROW),
            inputs_of(function, second, INT_SLESS),
        ) else {
            continue;
        };
        if function.constant(at(&sign, 1)?) != Some(ZERO) {
            continue;
        }
        let (p, q) = two(&borrow)?;
        if is_difference(function, sign[0], p, q)? {
            return Ok(Some(if kind == INT_NOTEQUAL {
                b.op(INT_SLESS, &[p, q])
            } else {
                b.op(INT_SLESSEQUAL, &[q, p])
            }));
        }
    }
    Ok(None)
}

fn nothing_overflows_from_zero(b: &mut Builder<'_>, op: OpId) -> Answer {
    let second = at(&b.function[op].operands, 1)?;
    if b.function.constant(second) == Some(ZERO) {
        return b.constant(ZERO).map(Some);
    }
    Ok(None)
}

fn unsigned_less(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (x, y) = two(&function[op].operands)?;
    if function.constant(y) == Some(ZERO) || x == y {
        return b.constant(ZERO).map(Some);
    }
    if function.constant(y) == Some(ONE) {
        let size = function.size_of(x)?;
        let zero = b.constant_of(ZERO, size)?;
        return Ok(Some(b.op(INT_EQUAL, &[x, zero])));
    }
    if function.constant(x) == Some(ZERO) {
        let size = function.size_of(y)?;
        let zero = b.constant_of(ZERO, size)?;
        return Ok(Some(b.op(INT_NOTEQUAL, &[y, zero])));
    }
    Ok(None)
}

fn less_or_equal(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let (left, right) = two(&function[op].operands)?;
    for (first, second) in [(left, right), (right, left)] {
        let Some(equal) = sides(function, first, INT_EQUAL)? else {
            continue;
        };
        for (below, both) in [(INT_SLESS, INT_SLESSEQUAL), (INT_LESS, INT_LESSEQUAL)] {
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
        let Some(differ) = sides(function, first, INT_NOTEQUAL)? else {
            continue;
        };
        for (both, below) in [(INT_SLESSEQUAL, INT_SLESS), (INT_LESSEQUAL, INT_LESS)] {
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
    use crate::kinds::opcode::INT_2COMP;
    use crate::kinds::{BRANCH, LOAD};

    fn names(kind: Kind) -> Vec<&'static str> {
        of(kind).iter().map(|rule| rule.name).collect()
    }

    #[test]
    fn every_computation_is_folded_first_and_nothing_else_has_rules() {
        assert_eq!(names(INT_2COMP), ["fold_constants"]);
        assert_eq!(
            names(INT_ADD),
            [
                "fold_constants",
                "identities",
                "constant_goes_right",
                "constants_added_twice_add_once"
            ]
        );
        for kind in [CONST, LOAD, BRANCH, 1000] {
            assert!(of(kind).is_empty());
        }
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
