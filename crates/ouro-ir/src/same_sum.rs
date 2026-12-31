//! A question whether two sums are equal that have the same terms.
//!
//! Such sums differ by a number at most, so the answer is known whatever the
//! terms are. Code that hides which way it goes is full of such questions:
//! `f(x) == f(x) + 1` never holds, and only by taking both sides apart does one
//! see that `f` has no say in it.

use smallvec::{SmallVec, smallvec};

use crate::Stop;
use crate::answer::{Answer, Builder};
use crate::function::{OpId, ValueId};
use crate::inputs::two;
use crate::kinds::Kind;
use crate::known_bits::share_no_bit;
use crate::rules::{less, sum};
use ouro_core::Opcode::{IntAdd, IntEqual, IntOr, IntSub, IntXor};
use ouro_core::number::{Number, ONE, ZERO};

/// How many values are looked at before a question is taken for too long.
const MOST: usize = 24;

/// Values that are added up, each with whether it is taken away instead.
type Terms = SmallVec<[(ValueId, bool); 8]>;

impl Builder<'_> {
    /// By what number `left` is more than `right`, where that is one number whatever
    /// they are.
    fn how_far_apart(&mut self, left: ValueId, right: ValueId) -> Result<Option<Number>, Stop> {
        let size = self.function.size_of(left)?;
        let mut number = Some(ZERO);
        let mut terms = Terms::new();
        let mut waiting: Terms = smallvec![(left, false), (right, true)];
        for _ in 0..MOST {
            let Some((term, is_less)) = waiting.pop() else {
                return Ok(number.filter(|_| terms.is_empty()));
            };
            if let Some(known) = self.function.constant(term) {
                let add = if is_less { less } else { sum };
                number = number.and_then(|number| add(number, known, size));
            } else if let Some(parts) = added_up(self, term)? {
                waiting.extend(parts.map(|(one, is_taken)| (one, is_less != is_taken)));
            } else {
                count(&mut terms, (term, is_less));
            }
        }
        Ok(None)
    }
}

/// Count one more, which goes away with its like of the other sign.
fn count(terms: &mut Terms, (term, is_less): (ValueId, bool)) {
    if let Some(twin) = terms.iter().position(|other| *other == (term, !is_less)) {
        terms.swap_remove(twin);
    } else {
        terms.push((term, is_less));
    }
}

/// The two that a value is the sum of or, where the second is taken away, the
/// difference. Two that share no bit are added up by `|` and `^` as well.
fn added_up(b: &mut Builder<'_>, value: ValueId) -> Result<Option<[(ValueId, bool); 2]>, Stop> {
    let Some(maker) = b.function.maker(value) else {
        return Ok(None);
    };
    let Kind::Compute(opcode @ (IntAdd | IntSub | IntOr | IntXor)) = b.function[maker].kind else {
        return Ok(None);
    };
    let (x, y) = two(&b.function[maker].operands)?;
    if matches!(opcode, IntOr | IntXor) && !share_no_bit(b, x, y)? {
        return Ok(None);
    }
    Ok(Some([(x, false), (y, opcode == IntSub)]))
}

/// `x + a == x + b` holds always or never, where `a` and `b` are numbers.
pub(crate) fn a_sum_and_itself(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (left, right) = two(&b.function[op].operands)?;
    // Nearly always one side is a constant, which has no terms to compare.
    if b.function.constant(right).is_some() {
        return Ok(None);
    }
    let Some(number) = b.how_far_apart(left, right)? else {
        return Ok(None);
    };
    let holds = (number == ZERO) == (b.opcode == IntEqual);
    Ok(Some(b.constant(if holds { ONE } else { ZERO })))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::{Build, text};
    use crate::function::{BlockId, Function};
    use crate::regions::clean_regions;
    use crate::rewrite::{Apply, run_rules};
    use ouro_core::Opcode::{self, IntAnd, IntEqual, IntLeft, IntMult, IntNotEqual, IntRight};
    use ouro_core::evaluate;
    use proptest::prelude::*;

    /// The types of these functions, by their place: a word, and a byte or a truth.
    const WIDTHS: &[i32] = &[32, 8];
    const WORD: usize = 0;
    const BYTE: usize = 1;

    fn rules() -> Apply {
        Apply::new(&[Group::Simplify, Group::KnownBits])
    }

    /// The two sides of a question about three words.
    type Sides = fn(&mut Build, BlockId, [ValueId; 3]) -> [ValueId; 2];

    /// What the rules leave of a question.
    fn asked(opcode: Opcode, sides: Sides) -> String {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD, WORD, WORD]);
        let words = [0, 1, 2].map(|index| build.argument(entry, index));
        let sides = sides(&mut build, entry, words);
        let question = build.op(entry, opcode, &sides, BYTE);
        build.other(entry, &[question], &[]);
        let mut function = build.done();
        run_rules(&mut function, &mut rules()).unwrap();
        clean_regions(&mut function).unwrap();
        text(&function).concat()
    }

    #[test]
    fn a_sum_is_never_itself_and_a_number() {
        // x + 1 == x + 2, and x + 3 != x.
        let never = asked(IntEqual, |build, block, [x, ..]| {
            [1, 2].map(|number| {
                let number = build.constant(block, number, WORD);
                build.op(block, IntAdd, &[x, number], WORD)
            })
        });
        assert!(never.contains("const 0; other0("), "{never}");
        let differs = asked(IntNotEqual, |build, block, [x, ..]| {
            let three = build.constant(block, 3, WORD);
            [build.op(block, IntAdd, &[x, three], WORD), x]
        });
        assert!(differs.contains("const 1; other0("), "{differs}");
    }

    #[test]
    fn a_sum_is_always_itself_however_it_is_added_up() {
        // x + 1 - (y - z) == z - (y - x) + 1.
        let always = asked(IntEqual, |build, block, [x, y, z]| {
            let one = build.constant(block, 1, WORD);
            let more = build.op(block, IntAdd, &[x, one], WORD);
            let [rest, other] = [z, x].map(|less| build.op(block, IntSub, &[y, less], WORD));
            let last = build.op(block, IntSub, &[z, other], WORD);
            let left = build.op(block, IntSub, &[more, rest], WORD);
            [left, build.op(block, IntAdd, &[last, one], WORD)]
        });
        assert!(always.contains("const 1; other0("), "{always}");
    }

    #[test]
    fn two_that_share_no_bit_are_added_up_by_or() {
        // One word turned by seven bits, and the same worked out as a sum and one more.
        let turned = asked(IntEqual, |build, block, [x, ..]| {
            let [up, down, one] = [7, 25, 1].map(|by| build.constant(block, by, WORD));
            let high = build.op(block, IntLeft, &[x, up], WORD);
            let low = build.op(block, IntRight, &[x, down], WORD);
            let sum = build.op(block, IntAdd, &[high, low], WORD);
            let more = build.op(block, IntAdd, &[sum, one], WORD);
            [build.op(block, IntOr, &[high, low], WORD), more]
        });
        assert!(turned.contains("const 0; other0("), "{turned}");
    }

    #[test]
    fn what_may_go_either_way_is_left_as_it_is() {
        // x + y == x + z asks whether y == z, but a program that reads the sums
        // elsewhere as well is no shorter for it.
        let shared = asked(IntEqual, |build, block, [x, y, z]| {
            [y, z].map(|other| build.op(block, IntAdd, &[x, other], WORD))
        });
        assert!(shared.contains("INT_ADD(v0, v1)"), "{shared}");
        // One bit may be set in both, so the two are not added up.
        let either = asked(IntEqual, |build, block, [x, y, _]| {
            let one = build.constant(block, 1, WORD);
            let sum = build.op(block, IntAdd, &[x, y], WORD);
            let more = build.op(block, IntAdd, &[sum, one], WORD);
            [build.op(block, IntOr, &[x, y], WORD), more]
        });
        assert!(either.contains("INT_OR(v0, v1)"), "{either}");
        // What is added on one side is taken away on the other.
        let apart = asked(IntEqual, |build, block, [x, y, _]| {
            [IntAdd, IntSub].map(|opcode| build.op(block, opcode, &[x, y], WORD))
        });
        assert!(apart.contains("INT_SUB(v0, v1)"), "{apart}");
        // The same term twice on one side.
        let twice = asked(IntEqual, |build, block, [x, y, _]| {
            let product = build.op(block, IntMult, &[x, y], WORD);
            let sum = build.op(block, IntAdd, &[product, y], WORD);
            [build.op(block, IntAdd, &[sum, product], WORD), y]
        });
        assert!(twice.contains("INT_MULT(v0, v1)"), "{twice}");
    }

    /// One computation: of what kind, and which of the values before it it reads.
    type Made = (Opcode, usize, usize);

    /// Whether the last two of `made` are equal, or whether they are not, which are
    /// worked out of three bytes and a few constants.
    fn question(made: &[Made], opcode: Opcode) -> Function {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[BYTE, BYTE, BYTE]);
        let mut values: Vec<ValueId> = (0..3).map(|index| build.argument(entry, index)).collect();
        values.extend([1, 3, 0x0f, 0xf0].map(|number| build.constant(entry, number, BYTE)));
        for (opcode, x, y) in made {
            let inputs = [x, y].map(|at| values[at % values.len()]);
            values.push(build.op(entry, *opcode, &inputs, BYTE));
        }
        let sides = [values[values.len() - 2], values[values.len() - 1]];
        let asked = build.op(entry, opcode, &sides, BYTE);
        build.other(entry, &[asked], &[]);
        build.done()
    }

    /// What a value is where the three bytes are `given`.
    fn worth(function: &Function, value: ValueId, given: [u8; 3]) -> Number {
        if let Some(number) = function.constant(value) {
            return number;
        }
        let Some(maker) = function.maker(value) else {
            let entry = function.entry().unwrap();
            let at = function[entry].args.iter().position(|one| *one == value);
            return Number::from(given[at.unwrap()]);
        };
        let inputs = function[maker].operands.iter();
        let numbers: Vec<Number> = inputs.map(|input| worth(function, *input, given)).collect();
        evaluate(function[maker].kind.opcode().unwrap(), &numbers, &[1, 1], 1).unwrap()
    }

    /// The answer of the only question of a function.
    fn answer(function: &Function, given: [u8; 3]) -> Number {
        let last = function[function.entry().unwrap()].last_op.unwrap();
        worth(function, function[last].operands[0], given)
    }

    fn made() -> impl Strategy<Value = Vec<Made>> {
        let kinds = vec![IntAdd, IntAdd, IntSub, IntOr, IntXor, IntAnd];
        let opcode = prop::sample::select(kinds);
        prop::collection::vec((opcode, 0..64_usize, 0..64_usize), 2..9)
    }

    proptest! {
        /// Asked of every byte there is, with two others.
        #[test]
        fn a_question_keeps_its_answer(
            made in made(),
            equal in any::<bool>(),
            y in any::<u8>(),
            z in any::<u8>(),
        ) {
            let opcode = if equal { IntEqual } else { IntNotEqual };
            let (before, mut after) = (question(&made, opcode), question(&made, opcode));
            run_rules(&mut after, &mut rules()).unwrap();
            for x in 0..=u8::MAX {
                prop_assert_eq!(answer(&before, [x, y, z]), answer(&after, [x, y, z]));
            }
        }
    }
}
