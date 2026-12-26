//! The rules of the group `double_prec`: `passes/pcode/double_prec.py`, a function
//! here for each function there, under the same name.
//!
//! A machine adds two numbers twice its word size in halves: the low halves
//! first, then the high halves and the carry out of the low ones. These rules
//! write the high half as what it is, the top of one wide addition or
//! subtraction, and join two halves of one wide value back into it. A product
//! twice the word size comes in two halves as well.

use crate::Stop;
use crate::function::{Function, OpId, Operands, ValueId};
use crate::kinds::Kind;
use crate::kinds::opcode::{
    INT_ADD, INT_CARRY, INT_LESS, INT_MULT, INT_SEXT, INT_SUB, INT_ZEXT, PIECE, SUBPIECE,
};
use crate::number::{Number, mask};
use crate::rewrite::Builder;
use crate::rules::{Answer, Rule, at, inputs_of, rule, two};

/// The widest value put back together, in bytes: `WIDEST`.
const WIDEST: u32 = 16;

/// The rules of a kind of operation, in the order they are asked: what
/// `rules._GROUPS["double_prec"]` holds once `passes/pcode/double_prec.py` is
/// loaded. A test on the Python side holds the two against each other by
/// name.
pub(crate) fn of(kind: Kind) -> &'static [Rule] {
    match kind {
        INT_ADD => &[rule!(high_half_of_a_sum)],
        INT_SUB => &[rule!(high_half_of_a_difference)],
        PIECE => &[rule!(halves_of_one_value)],
        _ => &[],
    }
}

/// `_flag`: the two numbers whose carry or borrow `value` is, seen through a
/// widening.
fn flag(function: &Function, value: ValueId, overflow: Kind) -> Result<Option<Operands>, Stop> {
    let seen = match inputs_of(function, value, INT_ZEXT) {
        Some(widened) => at(&widened, 0)?,
        None => value,
    };
    Ok(inputs_of(function, seen, overflow))
}

/// The halves of the two numbers a high half is computed from: the high ones,
/// which `halves` computes with `kind`, and the low ones, whose `overflow`
/// the value `carried` is. None unless the low halves are as wide as the
/// high.
fn halves_of(
    b: &Builder<'_>,
    halves: ValueId,
    carried: ValueId,
    kind: Kind,
    overflow: Kind,
) -> Result<Option<(Operands, Operands)>, Stop> {
    let function = &*b.function;
    let low = flag(function, carried, overflow)?;
    let high = inputs_of(function, halves, kind);
    let (Some(low), Some(high)) = (low, high) else {
        return Ok(None);
    };
    if function.size_of(at(&low, 0)?)? != b.size {
        return Ok(None);
    }
    Ok(Some((high, low)))
}

/// `_wide`: the top half of `kind` done on the two numbers whose halves are
/// given.
fn wide(b: &mut Builder<'_>, kind: Kind, high: &[ValueId], low: &[ValueId]) -> Answer {
    let half = b.size;
    let left = b.op_of(PIECE, &[at(high, 0)?, at(low, 0)?], 2 * half);
    let right = b.op_of(PIECE, &[at(high, 1)?, at(low, 1)?], 2 * half);
    let whole = b.op_of(kind, &[left, right], 2 * half);
    let skipped = b.constant_of(Number::from(half), 4)?;
    Ok(Some(b.op(SUBPIECE, &[whole, skipped])))
}

/// `(c + d) + carry(a, b)` is the top of `(c:a) + (d:b)`.
fn high_half_of_a_sum(b: &mut Builder<'_>, op: OpId) -> Answer {
    if 2 * b.size > WIDEST {
        return Ok(None);
    }
    let (first, second) = two(&b.function[op].operands)?;
    for (halves, carry) in [(first, second), (second, first)] {
        if let Some((high, low)) = halves_of(b, halves, carry, INT_ADD, INT_CARRY)? {
            return wide(b, INT_ADD, &high, &low);
        }
    }
    Ok(None)
}

/// `(c - d) - (a < b)` is the top of `(c:a) - (d:b)`.
fn high_half_of_a_difference(b: &mut Builder<'_>, op: OpId) -> Answer {
    if 2 * b.size > WIDEST {
        return Ok(None);
    }
    let operands = &b.function[op].operands;
    let (borrow, halves) = (at(operands, 1)?, at(operands, 0)?);
    match halves_of(b, halves, borrow, INT_SUB, INT_LESS)? {
        Some((high, low)) => wide(b, INT_SUB, &high, &low),
        None => Ok(None),
    }
}

/// `has_low_half`: whether the low half of a wide number is `half`. The
/// number is joined of halves, or is a narrow one widened, or both are
/// constants.
fn has_low_half(function: &Function, wide: ValueId, half: ValueId) -> Result<bool, Stop> {
    if let Some(known) = function.constant(wide) {
        let ones = mask(function.size_of(half)?)
            .ok_or(Stop::NotRepeated("a constant wider than the twin holds"))?;
        return Ok(function.constant(half) == Some(known & ones));
    }
    let parts = [PIECE, INT_ZEXT, INT_SEXT]
        .into_iter()
        .find_map(|kind| inputs_of(function, wide, kind));
    Ok(parts.is_some_and(|parts| parts.last() == Some(&half)))
}

/// Joining the top of a wide sum to the sum of the low halves gives the wide
/// sum. So it is with a difference and a product: no low half depends on a
/// high one.
fn halves_of_one_value(b: &mut Builder<'_>, op: OpId) -> Answer {
    let function = &*b.function;
    let operands = &function[op].operands;
    let Some(top) = inputs_of(function, at(operands, 0)?, SUBPIECE) else {
        return Ok(None);
    };
    let skipped = function.constant(at(&top, 1)?);
    let bottom = at(operands, 1)?;
    let low_size = function.size_of(bottom)?;
    let wide = at(&top, 0)?;
    if skipped != Some(Number::from(low_size)) || function.size_of(wide)? != b.size {
        return Ok(None);
    }
    for kind in [INT_ADD, INT_SUB, INT_MULT] {
        let whole = inputs_of(function, wide, kind);
        let low = inputs_of(function, bottom, kind);
        if let (Some(whole), Some(low)) = (whole, low)
            && each_side_has_its_low_half(function, &whole, &low)?
        {
            return Ok(Some(wide));
        }
    }
    Ok(None)
}

/// Whether each side of a wide computation has for its low half the side of
/// the low one that stands at its place.
///
/// The Python pairs the sides with `zip(..., strict=True)`, which fails when
/// one computation has more sides than the other, once every pair before
/// agreed.
fn each_side_has_its_low_half(
    function: &Function,
    whole: &[ValueId],
    low: &[ValueId],
) -> Result<bool, Stop> {
    for (side, half) in whole.iter().zip(low) {
        if !has_low_half(function, *side, *half)? {
            return Ok(false);
        }
    }
    if whole.len() != low.len() {
        return Err(Stop::NotRepeated(
            "two computations of one kind that have not as many inputs",
        ));
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::{Build, readers, text};
    use crate::kinds::opcode::{INT_SCARRY, INT_XOR};
    use crate::kinds::{BRANCH, CONST, LOAD};
    use crate::rewrite::{Apply, any_fits, run_rules};
    use crate::testing::Arithmetic;

    /// The types a test's values have, by their place: a word, a flag, half
    /// a word, two words, and what counts bytes.
    const WIDTHS: &[i32] = &[64, 8, 32, 128, 32];
    const WORD: usize = 0;
    const FLAG: usize = 1;
    const HALF: usize = 2;
    const TWO_WORDS: usize = 3;
    const COUNT: usize = 4;

    fn names(kind: Kind) -> Vec<&'static str> {
        of(kind).iter().map(|rule| rule.name).collect()
    }

    /// Run the rules of this group alone over a function.
    fn settle(function: &mut Function) -> Result<bool, Stop> {
        let mut apply = Apply::new(&[Group::DoublePrec]);
        run_rules(function, &mut Arithmetic, &mut apply)
    }

    /// Whether a rule of this group has an answer somewhere in a function.
    fn fits(function: &mut Function) -> Result<bool, Stop> {
        any_fits(function, &mut Arithmetic, &[Group::DoublePrec])
    }

    /// How a compiler leaves the high half of a wide sum or difference, and
    /// what a test changes of it.
    #[derive(Clone, Copy)]
    struct HighHalf {
        /// What is done to the high halves and the flag.
        top: Kind,
        /// What is done to the two high halves.
        inner: Kind,
        /// What the flag says of the two low halves.
        overflow: Kind,
        /// The type of the low halves, and that of the high ones.
        low: usize,
        high: usize,
        /// Whether the flag is widened before it is used.
        widened: bool,
        /// Whether the flag is the first of the two inputs.
        flag_first: bool,
    }

    /// `(c + d) + zext(carry(a, b))`.
    const SUM: HighHalf = HighHalf {
        top: INT_ADD,
        inner: INT_ADD,
        overflow: INT_CARRY,
        low: WORD,
        high: WORD,
        widened: true,
        flag_first: false,
    };

    /// `(c - d) - zext(a < b)`.
    const DIFFERENCE: HighHalf = HighHalf {
        top: INT_SUB,
        inner: INT_SUB,
        overflow: INT_LESS,
        ..SUM
    };

    /// A function of one block that takes `a`, `b`, `c` and `d`, computes
    /// the high half as `written` says, and hands it to an operation that
    /// keeps it alive.
    fn high_half(written: HighHalf) -> Function {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[written.low, written.low, written.high, written.high]);
        let [a, b, c, d] = [0, 1, 2, 3].map(|index| build.argument(entry, index));
        let mut flag = build.op(entry, written.overflow, &[a, b], FLAG);
        if written.widened {
            flag = build.op(entry, INT_ZEXT, &[flag], written.high);
        }
        let halves = build.op(entry, written.inner, &[c, d], written.high);
        let inputs = if written.flag_first {
            [flag, halves]
        } else {
            [halves, flag]
        };
        let top = build.op(entry, written.top, &inputs, written.high);
        build.other(entry, &[top], &[]);
        build.done()
    }

    /// Whether the rules leave a function exactly as it is.
    fn is_left_alone(mut function: Function) -> bool {
        let before = text(&function);
        settle(&mut function) == Ok(false)
            && fits(&mut function) == Ok(false)
            && text(&function) == before
    }

    #[test]
    fn the_rules_are_asked_of_sums_differences_and_joins_alone() {
        assert_eq!(names(INT_ADD), ["high_half_of_a_sum"]);
        assert_eq!(names(INT_SUB), ["high_half_of_a_difference"]);
        assert_eq!(names(PIECE), ["halves_of_one_value"]);
        for kind in [INT_XOR, SUBPIECE, CONST, LOAD, BRANCH] {
            assert!(of(kind).is_empty());
        }
    }

    #[test]
    fn the_high_half_of_a_sum_is_the_top_of_one_wide_sum() {
        let mut function = high_half(SUM);
        assert_eq!(settle(&mut function), Ok(true));
        // The two numbers are joined of their halves, added, and the low
        // half of the sum is skipped. What computed the carry is left for
        // the clean-ups.
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1, v2, v3): v4 = INT_CARRY(v0, v1); v5 = INT_ZEXT(v4); \
                 v6 = INT_ADD(v2, v3); v8 = PIECE(v2, v0); v9 = PIECE(v3, v1); \
                 v10 = INT_ADD(v8, v9); v11 = const 8; v12 = SUBPIECE(v10, v11); other0(v12)"
            ]
        );
        let sizes = [8, 9, 10, 11, 12].map(|value| function.size_of(ValueId(value)));
        assert_eq!(sizes, [Ok(16), Ok(16), Ok(16), Ok(4), Ok(8)]);
    }

    #[test]
    fn the_carry_may_come_first_and_need_not_be_widened() {
        for written in [
            HighHalf {
                flag_first: true,
                ..SUM
            },
            HighHalf {
                widened: false,
                ..SUM
            },
        ] {
            let mut function = high_half(written);
            assert_eq!(settle(&mut function), Ok(true));
            let line = &text(&function)[0];
            assert!(line.contains("= PIECE(v2, v0); "), "{line}");
            assert!(line.contains("= PIECE(v3, v1); "), "{line}");
        }
    }

    #[test]
    fn a_sum_that_is_no_high_half_is_left_alone() {
        // The flag is no carry, the high halves are not added, and the low
        // halves are narrower than the high ones.
        for written in [
            HighHalf {
                overflow: INT_SCARRY,
                ..SUM
            },
            HighHalf {
                overflow: INT_LESS,
                ..SUM
            },
            HighHalf {
                inner: INT_SUB,
                ..SUM
            },
            HighHalf { low: HALF, ..SUM },
        ] {
            assert!(is_left_alone(high_half(written)));
        }
    }

    #[test]
    fn the_high_half_of_a_difference_is_the_top_of_one_wide_difference() {
        let mut function = high_half(DIFFERENCE);
        assert_eq!(settle(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1, v2, v3): v4 = INT_LESS(v0, v1); v5 = INT_ZEXT(v4); \
                 v6 = INT_SUB(v2, v3); v8 = PIECE(v2, v0); v9 = PIECE(v3, v1); \
                 v10 = INT_SUB(v8, v9); v11 = const 8; v12 = SUBPIECE(v10, v11); other0(v12)"
            ]
        );
        let sizes = [8, 9, 10, 11, 12].map(|value| function.size_of(ValueId(value)));
        assert_eq!(sizes, [Ok(16), Ok(16), Ok(16), Ok(4), Ok(8)]);

        let mut plain = high_half(HighHalf {
            widened: false,
            ..DIFFERENCE
        });
        assert_eq!(settle(&mut plain), Ok(true));
    }

    #[test]
    fn a_difference_that_is_no_high_half_is_left_alone() {
        // The borrow is taken from, the flag is no borrow, the high halves
        // are not taken from each other, and the low halves are narrower.
        for written in [
            HighHalf {
                flag_first: true,
                ..DIFFERENCE
            },
            HighHalf {
                overflow: INT_CARRY,
                ..DIFFERENCE
            },
            HighHalf {
                inner: INT_ADD,
                ..DIFFERENCE
            },
            HighHalf {
                low: HALF,
                ..DIFFERENCE
            },
        ] {
            assert!(is_left_alone(high_half(written)));
        }
    }

    #[test]
    fn nothing_wider_than_sixteen_bytes_is_put_together() {
        // Two words are sixteen bytes, and their sum would be thirty-two.
        for written in [SUM, DIFFERENCE] {
            let wide = HighHalf {
                low: TWO_WORDS,
                high: TWO_WORDS,
                ..written
            };
            assert!(is_left_alone(high_half(wide)));
            // Half words make a word, which is well within.
            let mut narrow = high_half(HighHalf {
                low: HALF,
                high: HALF,
                ..written
            });
            assert_eq!(settle(&mut narrow), Ok(true));
        }
    }

    /// The two halves of one wide sum or difference joined again, and what a
    /// test changes of that.
    #[derive(Clone, Copy)]
    struct Joined {
        /// What is done to the two wide numbers, and to their low halves.
        wide: Kind,
        low: Kind,
        /// How many bytes of the wide result are skipped for its top; none
        /// when that is no constant.
        skipped: Option<u64>,
        /// The type of the two halves joined.
        whole: usize,
        /// Whether the low halves are computed with their sides exchanged.
        exchanged: bool,
        /// Whether the second wide number is joined of halves.
        second_of_halves: bool,
        /// Whether the top is a part cut from the wide result.
        top_is_cut: bool,
    }

    const SUM_JOINED: Joined = Joined {
        wide: INT_ADD,
        low: INT_ADD,
        skipped: Some(8),
        whole: TWO_WORDS,
        exchanged: false,
        second_of_halves: true,
        top_is_cut: true,
    };

    /// A function of one block that takes the low halves `a` and `b`, the
    /// high halves `c` and `d`, a count and a wide number, and joins the top
    /// of `(c:a) wide (d:b)` to `a low b` as `written` says.
    fn joined(written: Joined) -> Function {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD, WORD, WORD, WORD, COUNT, TWO_WORDS]);
        let [a, b, c, d, count, other] = [0, 1, 2, 3, 4, 5].map(|at| build.argument(entry, at));
        let first = build.op(entry, PIECE, &[c, a], TWO_WORDS);
        let second = if written.second_of_halves {
            build.op(entry, PIECE, &[d, b], TWO_WORDS)
        } else {
            other
        };
        let wide = build.op(entry, written.wide, &[first, second], TWO_WORDS);
        let skipped = match written.skipped {
            Some(bytes) => build.constant(entry, bytes, COUNT),
            None => count,
        };
        let top = if written.top_is_cut {
            build.op(entry, SUBPIECE, &[wide, skipped], WORD)
        } else {
            c
        };
        let sides = if written.exchanged { [b, a] } else { [a, b] };
        let low = build.op(entry, written.low, &sides, WORD);
        let whole = build.op(entry, PIECE, &[top, low], written.whole);
        build.other(entry, &[whole], &[]);
        build.done()
    }

    #[test]
    fn the_halves_of_one_wide_sum_are_that_sum() {
        let mut function = joined(SUM_JOINED);
        assert_eq!(settle(&mut function), Ok(true));
        // What read the join reads the wide sum.
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1, v2, v3, v4, v5): v6 = PIECE(v2, v0); v7 = PIECE(v3, v1); \
                 v8 = INT_ADD(v6, v7); v9 = const 8; v10 = SUBPIECE(v8, v9); \
                 v11 = INT_ADD(v0, v1); other0(v8)"
            ]
        );
    }

    #[test]
    fn the_halves_of_one_wide_difference_are_that_difference() {
        let mut function = joined(Joined {
            wide: INT_SUB,
            low: INT_SUB,
            ..SUM_JOINED
        });
        assert_eq!(settle(&mut function), Ok(true));
        assert!(text(&function)[0].ends_with("other0(v8)"));
    }

    /// The product of two words widened as `widened` says, whose top half is
    /// joined to the product of the words: `a` by `b`, or by the constant 10
    /// when `by_ten`, whose low halves are `low` by `b` or by `ten`.
    fn product(widened: Kind, by_ten: bool, ten: u64, exchanged: bool) -> Function {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD, WORD]);
        let (a, b) = (build.argument(entry, 0), build.argument(entry, 1));
        let left = build.op(entry, widened, &[a], TWO_WORDS);
        let (right, factor) = if by_ten {
            let wide = build.constant(entry, 10, TWO_WORDS);
            (wide, build.constant(entry, ten, WORD))
        } else {
            (build.op(entry, widened, &[b], TWO_WORDS), b)
        };
        let whole = build.op(entry, INT_MULT, &[left, right], TWO_WORDS);
        let skipped = build.constant(entry, 8, COUNT);
        let top = build.op(entry, SUBPIECE, &[whole, skipped], WORD);
        let sides = if exchanged { [factor, a] } else { [a, factor] };
        let low = build.op(entry, INT_MULT, &sides, WORD);
        let joined = build.op(entry, PIECE, &[top, low], TWO_WORDS);
        build.other(entry, &[joined], &[]);
        build.done()
    }

    #[test]
    fn the_halves_of_one_wide_product_are_that_product() {
        for widened in [INT_ZEXT, INT_SEXT] {
            for by_ten in [false, true] {
                let mut function = product(widened, by_ten, 10, false);
                let joins = |function: &Function| text(function)[0].matches(" PIECE(").count();
                assert_eq!(joins(&function), 1);
                assert_eq!(settle(&mut function), Ok(true));
                assert_eq!(joins(&function), 0);
            }
        }
        // The low halves are of other numbers, or not each at its place.
        assert!(is_left_alone(product(INT_ZEXT, true, 11, false)));
        assert!(is_left_alone(product(INT_ZEXT, false, 10, true)));
        // A word is widened, and not turned over.
        assert!(is_left_alone(product(INT_XOR, false, 10, false)));
    }

    #[test]
    fn a_join_of_anything_else_is_left_alone() {
        for written in [
            // The top is no part cut from anything.
            Joined {
                top_is_cut: false,
                ..SUM_JOINED
            },
            // It skips more or fewer bytes than the low half has, or nobody
            // knows how many.
            Joined {
                skipped: Some(4),
                ..SUM_JOINED
            },
            Joined {
                skipped: None,
                ..SUM_JOINED
            },
            // The join is not as wide as what the top was cut from.
            Joined {
                whole: WORD,
                ..SUM_JOINED
            },
            // The wide numbers are added and their low halves are not, and
            // the other way about.
            Joined {
                low: INT_SUB,
                ..SUM_JOINED
            },
            Joined {
                wide: INT_SUB,
                ..SUM_JOINED
            },
            // The low halves are not the ones the wide numbers were joined
            // of, each at its place.
            Joined {
                exchanged: true,
                ..SUM_JOINED
            },
            Joined {
                second_of_halves: false,
                ..SUM_JOINED
            },
        ] {
            assert!(is_left_alone(joined(written)));
        }
    }

    #[test]
    fn sides_that_do_not_pair_up_are_left_to_the_python() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD, WORD, WORD, WORD]);
        let [a, b, c, d] = [0, 1, 2, 3].map(|index| build.argument(entry, index));
        let first = build.op(entry, PIECE, &[c, a], TWO_WORDS);
        let second = build.op(entry, PIECE, &[d, b], TWO_WORDS);
        build.other(entry, &[first, second], &[]);
        let function = build.done();
        let pairs =
            |whole: &[ValueId], low: &[ValueId]| each_side_has_its_low_half(&function, whole, low);

        assert_eq!(pairs(&[first, second], &[a, b]), Ok(true));
        // A pair that does not agree says no before anybody counts.
        assert_eq!(pairs(&[first, second], &[b]), Ok(false));
        // Once every pair agreed, one side too many is the Python's to fail on.
        assert!(pairs(&[first, second], &[a]).is_err());
        assert!(pairs(&[first], &[a, b]).is_err());
    }

    #[test]
    fn asking_whether_a_rule_fits_leaves_the_function_as_it_was() {
        for mut function in [high_half(SUM), high_half(DIFFERENCE), joined(SUM_JOINED)] {
            let before = text(&function);
            let read_by: Vec<_> = (0..function.values.len())
                .map(|value| readers(&function, ValueId(value as u32)))
                .collect();
            assert_eq!(fits(&mut function), Ok(true));
            assert_eq!(text(&function), before);
            // What a rule built on the way to its answer reads nothing any more.
            let read_now: Vec<_> = (0..read_by.len())
                .map(|value| readers(&function, ValueId(value as u32)))
                .collect();
            assert_eq!(read_now, read_by);
        }
    }
}
