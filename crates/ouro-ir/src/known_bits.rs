//! The rules of the group `known_bits`, and how the bits of a value are worked
//! out.
//!
//! A bit of a value is known when it is the same whatever the function is
//! given: those above a widened byte are zero, and so is the lowest of
//! `x * (x + 1)`. A value all of whose bits are known is a constant, however
//! much is computed to hide it.
//!
//! Nothing is known here of the bits of a value wider than a [`Number`].

use rustc_hash::FxHashMap;
use smallvec::{SmallVec, smallvec};

use crate::Stop;
use crate::function::{Function, OpId, ValueId};
use crate::inputs::{at, inputs_of};
use crate::kinds::{Kind, Pcode, is_truth};
use crate::rewrite::{Answer, Builder, Rule};
use crate::same_sum::a_sum_and_itself;
use ouro_core::Opcode::{
    self, Copy, IntAdd, IntAnd, IntEqual, IntLeft, IntMult, IntNot, IntNotEqual, IntOr, IntRight,
    IntSExt, IntSub, IntXor, IntZExt, Piece, SubPiece,
};
use ouro_core::evaluate;
use ouro_core::number::{Number, ONE, WIDEST, ZERO, below, low_ones, mask};

/// How far back through the computations of a value its bits are followed.
const DEPTH: usize = 8;

/// The bits of a value known to be zero and those known to be one, as two
/// masks.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct Bits {
    zeros: Number,
    ones: Number,
}

/// Nothing is known.
const NOTHING: Bits = Bits {
    zeros: ZERO,
    ones: ZERO,
};

/// What is known of one value when it is followed back through no
/// computation, through one, through two and so on. Entry `d` is the answer at
/// depth `d`.
type Row = SmallVec<[Bits; DEPTH + 1]>;

/// A row that says the same at every depth.
fn flat(bits: Bits) -> Row {
    smallvec![bits; DEPTH + 1]
}

/// What was found of the function as it stands.
#[derive(Default)]
pub(crate) struct Kept {
    rows: FxHashMap<ValueId, Row>,
}

impl Kept {
    /// Forget everything: the function is another now.
    pub(crate) fn clear(&mut self) {
        self.rows.clear();
    }
}

/// The rules for a kind of operation, in the order they are asked.
pub(crate) fn of(opcode: Opcode) -> &'static [Rule] {
    match opcode {
        IntAnd => &[every_bit_is_known, mask_that_clears_nothing],
        IntEqual | IntNotEqual => &[
            every_bit_is_known,
            equal_to_what_it_cannot_be,
            a_sum_and_itself,
        ],
        _ => &[every_bit_is_known],
    }
}

/// The computations whose bits are followed back through their inputs.
const fn is_followed(opcode: Opcode) -> bool {
    matches!(
        opcode,
        Copy | IntAnd
            | IntOr
            | IntXor
            | IntNot
            | IntZExt
            | IntSExt
            | SubPiece
            | Piece
            | IntLeft
            | IntRight
            | IntAdd
            | IntSub
            | IntMult
    )
}

/// How many bits wide a value is, in whole bytes. None for a value wider than
/// a number.
fn width_of(function: &Function, value: ValueId) -> Result<Option<u32>, Stop> {
    let bits = function.size_of(value)?.checked_mul(8);
    Ok(bits.filter(|bits| *bits <= WIDEST))
}

/// How many bits, counted from the lowest, are set without a gap.
fn trailing(known: Number) -> u32 {
    known.trailing_ones() as u32
}

/// Whether one of two values is the other with an odd number added to it or
/// taken from it.
fn apart_by_odd(function: &Function, a: ValueId, b: ValueId) -> Result<bool, Stop> {
    for (one, other) in [(a, b), (b, a)] {
        let sum = inputs_of(function, one, IntAdd);
        let Some(sides) = sum.or_else(|| inputs_of(function, one, IntSub)) else {
            continue;
        };
        if at(&sides, 0)? == other
            && function
                .constant(at(&sides, 1)?)
                .is_some_and(|step| step.bit(0))
        {
            return Ok(true);
        }
    }
    Ok(false)
}

/// The bits of `value` known to be zero and those known to be one.
fn known_bits(b: &mut Builder<'_>, value: ValueId) -> Result<Bits, Stop> {
    let kept = &mut b.kept.bits;
    by_depth(b.function, kept, value, DEPTH)?;
    Ok(kept.rows[&value][DEPTH])
}

/// Whether no bit may be set in both of two values. Then `|` and `^` add them up.
pub(crate) fn share_no_bit(b: &mut Builder<'_>, x: ValueId, y: ValueId) -> Result<bool, Stop> {
    let clear = known_bits(b, x)?.zeros | known_bits(b, y)?.zeros;
    Ok(Some(clear) == mask(b.function.size_of(x)?))
}

/// See to it that the row kept for `value` says what is known of it at each
/// depth from none to `depth`.
///
/// The answer at one depth comes from the inputs' answers at the depth
/// before, so a row is made from the inputs' rows, and a value is looked at
/// once however many values are worked out from it.
fn by_depth(
    function: &Function,
    kept: &mut Kept,
    value: ValueId,
    depth: usize,
) -> Result<(), Stop> {
    if kept.rows.get(&value).is_some_and(|row| row.len() > depth) {
        return Ok(());
    }
    let mask = mask(function.size_of(value)?);
    let mut found = flat(NOTHING);
    if let (Some(maker), Some(mask)) = (function.maker(value), mask) {
        match function[maker].kind {
            Kind::Pcode(Pcode::Const { value: number }) => {
                found = flat(Bits {
                    zeros: !number & mask,
                    ones: number,
                });
            }
            Kind::Compute(opcode) if is_truth(opcode) => {
                found = flat(Bits {
                    zeros: mask & !ONE,
                    ones: ZERO,
                });
                found[0] = NOTHING;
            }
            Kind::Compute(opcode) if is_followed(opcode) => {
                found = row(function, kept, maker, mask, depth)?;
            }
            _ => {}
        }
    }
    kept.rows.insert(value, found);
    Ok(())
}

/// What is known of a followed computation's result at each depth from none to
/// `depth`.
fn row(
    function: &Function,
    kept: &mut Kept,
    maker: OpId,
    mask: Number,
    depth: usize,
) -> Result<Row, Stop> {
    let mut row = Row::new();
    row.push(NOTHING);
    if depth == 0 {
        return Ok(row);
    }
    let inputs = &function[maker].operands;
    let first = at(inputs, 0)?;
    by_depth(function, kept, first, depth - 1)?;
    let second = inputs.get(1).copied();
    if let Some(second) = second {
        by_depth(function, kept, second, depth - 1)?;
    }
    // Most rows say the same at every depth, and that is worked out once.
    let mut last: Option<((Bits, Bits), Bits)> = None;
    for before in 0..depth {
        let pair = (
            kept.rows[&first][before],
            second.map_or(NOTHING, |second| kept.rows[&second][before]),
        );
        let known = match last {
            Some((seen, known)) if seen == pair => known,
            _ => through(function, maker, mask, pair.0, pair.1)?,
        };
        last = Some((pair, known));
        row.push(known);
    }
    Ok(row)
}

/// What `through` is asked of an operation that works out no value.
const NO_COMPUTATION: Stop = Stop::NotRepeated("the bits of what no computation makes");

/// What a computation makes known of its result, from what is known of its
/// inputs. `mask` is all ones as wide as the result.
fn through(
    function: &Function,
    maker: OpId,
    mask: Number,
    first: Bits,
    second: Bits,
) -> Result<Bits, Stop> {
    let opcode = function[maker].kind.opcode().ok_or(NO_COMPUTATION)?;
    let inputs = &function[maker].operands;
    let (za, oa) = (first.zeros, first.ones);
    let (zb, ob) = (second.zeros, second.ones);
    let Some(width) = width_of(function, at(inputs, 0)?)? else {
        return Ok(NOTHING);
    };
    Ok(match opcode {
        Copy => first,
        IntAnd => Bits {
            zeros: za | zb,
            ones: oa & ob,
        },
        IntOr => Bits {
            zeros: za & zb,
            ones: oa | ob,
        },
        IntXor => {
            let known = (za | oa) & (zb | ob);
            Bits {
                zeros: !(oa ^ ob) & known,
                ones: (oa ^ ob) & known,
            }
        }
        IntNot => Bits {
            zeros: oa,
            ones: za,
        },
        IntZExt => Bits {
            zeros: za | (mask & !low_ones(width)),
            ones: oa,
        },
        IntSExt => {
            // The bits above the input are copies of its highest.
            let high = mask & !low_ones(width);
            let sign = width as usize - 1;
            Bits {
                zeros: if za.bit(sign) { za | high } else { za },
                ones: if oa.bit(sign) { oa | high } else { oa },
            }
        }
        SubPiece => {
            let skipped = function.constant(at(inputs, 1)?);
            match skipped.and_then(|skipped| below(skipped, WIDEST / 8)) {
                Some(bytes) => {
                    let shift = 8 * bytes as usize;
                    Bits {
                        zeros: (za >> shift) & mask,
                        ones: (oa >> shift) & mask,
                    }
                }
                // Every bit a number has is shifted out.
                None => NOTHING,
            }
        }
        Piece => {
            let Some(low) = width_of(function, at(inputs, 1)?)? else {
                return Ok(NOTHING);
            };
            Bits {
                zeros: (za << low as usize) | zb,
                ones: (oa << low as usize) | ob,
            }
        }
        IntLeft | IntRight => {
            let by = function.constant(at(inputs, 1)?);
            let Some(shift) = by.and_then(|by| below(by, width)) else {
                return Ok(NOTHING);
            };
            if opcode == IntLeft {
                Bits {
                    zeros: ((za << shift as usize) | low_ones(shift)) & mask,
                    ones: (oa << shift as usize) & mask,
                }
            } else {
                Bits {
                    zeros: (za >> shift as usize) | (mask & !(mask >> shift as usize)),
                    ones: oa >> shift as usize,
                }
            }
        }
        IntAdd | IntSub | IntMult => low_bits(function, maker, width, first, second)?,
        _ => NOTHING,
    })
}

/// The low bits of a sum, a difference or a product, which depend only on the
/// low bits of the inputs. `width` is that of the first input, in bits.
fn low_bits(
    function: &Function,
    maker: OpId,
    width: u32,
    first: Bits,
    second: Bits,
) -> Result<Bits, Stop> {
    let opcode = function[maker].kind.opcode().ok_or(NO_COMPUTATION)?;
    let (za, oa) = (first.zeros, first.ones);
    let (zb, ob) = (second.zeros, second.ones);
    let settled = low_ones(trailing(za | oa).min(trailing(zb | ob)));
    let size = width / 8;
    let Some(low) = evaluate(opcode, &[oa & settled, ob & settled], &[size, size], size) else {
        return Ok(NOTHING);
    };
    let (mut zeros, ones) = (!low & settled, low & settled);
    if opcode == IntMult {
        zeros |= low_ones(width.min(trailing(za) + trailing(zb)));
        let inputs = &function[maker].operands;
        let (x, y) = (at(inputs, 0)?, at(inputs, 1)?);
        if apart_by_odd(function, x, y)? {
            // Of two numbers an odd step apart one is even, and so is the product.
            zeros |= ONE;
        } else if x == y {
            // A square is 0 or 1 modulo 4.
            zeros |= Number::from(2_u32);
        }
    }
    Ok(Bits { zeros, ones })
}

fn every_bit_is_known(b: &mut Builder<'_>, op: OpId) -> Answer {
    let result = b.function.result(op);
    let known = known_bits(b, result)?;
    if Some(known.zeros | known.ones) != mask(b.size) {
        return Ok(None);
    }
    Ok(Some(b.constant(known.ones)))
}

fn mask_that_clears_nothing(b: &mut Builder<'_>, op: OpId) -> Answer {
    let inputs = &b.function[op].operands;
    let (x, y) = (at(inputs, 0)?, at(inputs, 1)?);
    let Some(kept) = b.function.constant(y) else {
        return Ok(None);
    };
    let known = known_bits(b, x)?;
    Ok((Some(kept | known.zeros) == mask(b.size)).then_some(x))
}

fn equal_to_what_it_cannot_be(b: &mut Builder<'_>, op: OpId) -> Answer {
    let inputs = &b.function[op].operands;
    let (x, y) = (at(inputs, 0)?, at(inputs, 1)?);
    let Some(wanted) = b.function.constant(y) else {
        return Ok(None);
    };
    let known = known_bits(b, x)?;
    // A bit wanted set that is known clear, or wanted clear that is known set.
    if (wanted & known.zeros).is_zero() && (!wanted & known.ones).is_zero() {
        return Ok(None);
    }
    let differs = b.opcode == IntNotEqual;
    Ok(Some(b.constant(Number::from(differs))))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::{Build, text};
    use crate::rewrite::{Apply, run_rules};
    use ouro_core::Opcode::{IntLess, IntSLess};
    use proptest::prelude::*;

    fn number(value: u64) -> Number {
        Number::from(value)
    }

    fn bits(zeros: u64, ones: u64) -> Bits {
        Bits {
            zeros: number(zeros),
            ones: number(ones),
        }
    }

    /// What is known of a value, asked as a rule asks it.
    fn known(function: &Function, value: ValueId) -> Result<Bits, Stop> {
        let mut kept = Kept::default();
        by_depth(function, &mut kept, value, DEPTH)?;
        Ok(kept.rows[&value][DEPTH])
    }

    /// Run the rules of this group alone over a function.
    fn settle(function: &mut Function) -> Result<bool, Stop> {
        run_rules(function, &mut Apply::new(&[Group::KnownBits]))
    }

    #[test]
    fn every_computation_is_asked_whether_all_its_bits_are_known() {
        let [plain, more, most] = [1, 2, 3];
        for opcode in Opcode::ALL {
            let asked = match opcode {
                IntAnd => more,
                IntEqual | IntNotEqual => most,
                _ => plain,
            };
            assert_eq!(of(*opcode).len(), asked, "{opcode:?}");
        }
    }

    /// What a computation makes of two known numbers, and what is known of that
    /// when it is worked out bit by bit. None where it makes no number.
    fn settled(opcode: Opcode, inputs: [u64; 2]) -> Option<(Number, Bits)> {
        // A join is as wide as both of what it joins.
        let (ty, size) = if opcode == Piece { (1, 8) } else { (0, 4) };
        let number = evaluate(opcode, &inputs.map(number), &[4, 4], size)?;
        let mut build = Build::new(&[32, 64]);
        let entry = build.block(&[]);
        let inputs = inputs.map(|input| build.constant(entry, input, 0));
        let made = build.op(entry, opcode, &inputs, ty);
        build.other(entry, &[made], &[]);
        Some((number, known(&build.done(), made).unwrap()))
    }

    #[test]
    fn the_bits_of_known_numbers_make_the_number() {
        let inputs = [[0x8765_4321, 3], [12, 7], [1, 31], [0xffff_ffff, 2]];
        let followed = Opcode::ALL.iter().filter(|opcode| is_followed(**opcode));
        let mut tried = 0;
        for (opcode, inputs) in followed.flat_map(|opcode| inputs.map(|inputs| (opcode, inputs))) {
            if let Some((number, known)) = settled(*opcode, inputs) {
                assert_eq!(known.ones, number, "{opcode:?} {inputs:?}");
                tried += 1;
            }
        }
        assert!(tried > 30, "{tried}");
    }

    #[test]
    fn a_constant_is_known_and_an_argument_is_not() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let five = build.constant(entry, 5, 0);
        build.other(entry, &[x, five], &[]);
        let function = build.done();

        assert_eq!(known(&function, x), Ok(NOTHING));
        assert_eq!(known(&function, five), Ok(bits(0xffff_fffa, 5)));
    }

    #[test]
    fn a_truth_is_one_bit_once_it_is_followed_at_all() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let less = build.op(entry, IntLess, &[x, x], 1);
        build.other(entry, &[less], &[]);
        let function = build.done();

        let mut kept = Kept::default();
        by_depth(&function, &mut kept, less, DEPTH).unwrap();
        let row = &kept.rows[&less];
        assert_eq!(row.len(), DEPTH + 1);
        assert_eq!(row[0], NOTHING);
        assert!(row[1..].iter().all(|known| *known == bits(0xfe, 0)));
    }

    #[test]
    fn a_row_is_as_deep_as_it_was_asked_and_is_made_again_when_asked_deeper() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let low = build.constant(entry, 0xff, 0);
        let masked = build.op(entry, IntAnd, &[x, low], 0);
        let copy = build.op(entry, Copy, &[masked], 0);
        build.other(entry, &[copy], &[]);
        let function = build.done();

        let mut kept = Kept::default();
        by_depth(&function, &mut kept, copy, 1).unwrap();
        // The copy is followed through itself, and what it copies not at all.
        assert_eq!(kept.rows[&copy].as_slice(), [NOTHING, NOTHING]);
        assert_eq!(kept.rows[&masked].as_slice(), [NOTHING]);
        by_depth(&function, &mut kept, copy, 2).unwrap();
        assert_eq!(
            kept.rows[&copy].as_slice(),
            [NOTHING, NOTHING, bits(0xffff_ff00, 0)]
        );
        assert_eq!(
            kept.rows[&masked].as_slice(),
            [NOTHING, bits(0xffff_ff00, 0)]
        );
    }

    /// A computation: of what kind, and which of the values before it it reads.
    /// The first is one of the last few, by how far back it is.
    type Made = (Opcode, usize, usize);

    /// What a computation makes of its two inputs, or of the first alone where
    /// it reads just one. None where it comes to no number.
    fn worth(opcode: Opcode, inputs: [Option<Number>; 2]) -> Option<Number> {
        let numbers = [inputs[0]?, inputs[1]?];
        let of_one = evaluate(opcode, &numbers[..1], &[4], 4);
        of_one.or_else(|| evaluate(opcode, &numbers, &[4, 4], 4))
    }

    /// A function that computes `made` of two numbers and some constants. Gives
    /// each of its values with what that is where the two numbers are `given`,
    /// and with nothing where it comes to no number.
    fn computed(given: [u32; 2], made: &[Made]) -> (Function, Vec<(ValueId, Option<Number>)>) {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let mut values = vec![
            (build.argument(entry, 0), Some(Number::from(given[0]))),
            (build.argument(entry, 1), Some(Number::from(given[1]))),
        ];
        for settled in [0, 1, 3, 0xf0, 0x8000_0000] {
            values.push((build.constant(entry, settled, 0), Some(number(settled))));
        }
        // A join is wider than what it joins, and every value here is as wide.
        for (opcode, back, any) in made.iter().filter(|made| made.0 != Piece) {
            let one = values[values.len() - 1 - back];
            let other = values[any % values.len()];
            let made = build.op(entry, *opcode, &[one.0, other.0], 0);
            values.push((made, worth(*opcode, [one.1, other.1])));
        }
        build.other(entry, &[], &[]);
        (build.done(), values)
    }

    proptest! {
        /// Chains grow longer here than a value is followed back.
        #[test]
        fn what_is_known_of_a_value_is_so_and_is_the_same_whatever_was_asked_before(
            given in any::<[u32; 2]>(),
            made in prop::collection::vec(
                (prop::sample::select(Opcode::ALL), 0..6_usize, any::<usize>()), 1..80),
            asked in prop::collection::vec((any::<usize>(), 0..=DEPTH), 1..80),
        ) {
            let (function, values) = computed(given, &made);
            let mut kept = Kept::default();
            for (any, depth) in asked {
                let (value, worth) = values[any % values.len()];
                by_depth(&function, &mut kept, value, depth).unwrap();
                let found = kept.rows[&value][depth];
                let mut alone = Kept::default();
                by_depth(&function, &mut alone, value, depth).unwrap();
                prop_assert_eq!(found, alone.rows[&value][depth]);
                if let Some(worth) = worth {
                    prop_assert_eq!(worth & found.zeros, ZERO);
                    prop_assert_eq!(worth & found.ones, found.ones);
                }
            }
        }
    }

    /// What one computation of two inputs makes known, the first input being
    /// known as `first` and the second as `second`. Types 0, 1 and 2 are 32,
    /// 8 and 64 bits wide; the inputs are of type `input` and the result of
    /// type `result`.
    fn one(opcode: Opcode, (input, result): (usize, usize), first: Bits, second: Bits) -> Bits {
        let mut build = Build::new(&[32, 8, 64]);
        let entry = build.block(&[input, input]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let made = build.op(entry, opcode, &[x, y], result);
        build.other(entry, &[made], &[]);
        let function = build.done();
        let maker = function.maker(made).unwrap();
        let mask = mask(function.size_of(made).unwrap()).unwrap();
        through(&function, maker, mask, first, second).unwrap()
    }

    #[test]
    fn bitwise_computations_keep_what_both_sides_settle() {
        let (a, b) = (bits(0xf0, 0x03), bits(0x0c, 0x30));
        assert_eq!(one(Copy, (0, 0), a, b), a);
        assert_eq!(one(IntAnd, (0, 0), a, b), bits(0xfc, 0));
        assert_eq!(one(IntOr, (0, 0), a, b), bits(0, 0x33));
        // Bits 4 and 5 are known on both sides: clear on the first, set on the second.
        assert_eq!(one(IntXor, (0, 0), a, b), bits(0, 0x30));
        assert_eq!(one(IntNot, (0, 0), a, b), bits(0x03, 0xf0));
    }

    #[test]
    fn widening_knows_the_bits_it_adds() {
        // A byte with its top bit clear, made 32 bits wide either way.
        let low = bits(0x80, 0x01);
        assert_eq!(one(IntZExt, (1, 0), low, NOTHING), bits(0xffff_ff80, 1));
        assert_eq!(one(IntSExt, (1, 0), low, NOTHING), bits(0xffff_ff80, 1));
        // With its top bit set, the sign fills the rest; with it unknown, nothing does.
        let high = bits(0x01, 0x80);
        assert_eq!(one(IntZExt, (1, 0), high, NOTHING), bits(0xffff_ff01, 0x80));
        assert_eq!(one(IntSExt, (1, 0), high, NOTHING), bits(1, 0xffff_ff80));
        assert_eq!(one(IntSExt, (1, 0), bits(1, 0), NOTHING), bits(1, 0));
    }

    /// What a computation makes known whose second input is the constant
    /// `by`, 32 bits wide, the first being a value of type `input` known as
    /// `first`.
    fn one_by(opcode: Opcode, (input, result): (usize, usize), first: Bits, by: u64) -> Bits {
        let mut build = Build::new(&[32, 8, 64]);
        let entry = build.block(&[input]);
        let x = build.argument(entry, 0);
        let by = build.constant(entry, by, 0);
        let made = build.op(entry, opcode, &[x, by], result);
        build.other(entry, &[made], &[]);
        let function = build.done();
        let maker = function.maker(made).unwrap();
        let mask = mask(function.size_of(made).unwrap()).unwrap();
        through(&function, maker, mask, first, NOTHING).unwrap()
    }

    #[test]
    fn shifts_move_what_is_known_and_know_what_they_shift_in() {
        let known = bits(0xff00_0000, 0x0000_00f0);
        assert_eq!(one_by(IntLeft, (0, 0), known, 4), bits(0xf000_000f, 0xf00));
        assert_eq!(one_by(IntRight, (0, 0), known, 4), bits(0xfff0_0000, 0x0f));
        // A shift by the width or more is not followed.
        assert_eq!(one_by(IntLeft, (0, 0), known, 32), NOTHING);
        assert_eq!(one_by(IntRight, (0, 0), known, 33), NOTHING);
        // The second byte of a value, and a part from beyond every bit there is.
        assert_eq!(
            one_by(SubPiece, (0, 1), bits(0xf000, 0x0f00), 1),
            bits(0xf0, 0x0f)
        );
        assert_eq!(one_by(SubPiece, (0, 1), known, 64), NOTHING);
        // Nor where nobody knows how many are.
        assert_eq!(one(SubPiece, (0, 1), known, NOTHING), NOTHING);
    }

    #[test]
    fn two_parts_joined_know_what_each_knew() {
        // The high part goes above the eight bits of the low one.
        assert_eq!(
            one(Piece, (1, 0), bits(0xf0, 0x01), bits(0x0f, 0x80)),
            bits(0xf00f, 0x0180)
        );
    }

    #[test]
    fn a_part_joined_above_a_number_is_forgotten() {
        let mut build = Build::new(&[512]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let made = build.op(entry, Piece, &[x, y], 0);
        build.other(entry, &[made], &[]);
        let function = build.done();
        let maker = function.maker(made).unwrap();
        let top = Bits {
            zeros: ONE,
            ones: ZERO,
        };
        assert_eq!(
            through(&function, maker, Number::MAX, top, NOTHING),
            Ok(NOTHING)
        );
        assert_eq!(
            through(&function, maker, Number::MAX, NOTHING, top),
            Ok(top)
        );
    }

    #[test]
    fn a_sum_knows_the_low_bits_its_inputs_settle() {
        // Both inputs end in two known bits, 01 and 10: the sum ends in 11.
        let (a, b) = (bits(0x2, 0x1), bits(0x1, 0x2));
        assert_eq!(one(IntAdd, (0, 0), a, b), bits(0, 3));
        // With the lowest bit of one input unknown, nothing is.
        assert_eq!(one(IntAdd, (0, 0), bits(0x2, 0), b), NOTHING);
        // A product has as many low zeros as its inputs have together.
        assert_eq!(one(IntMult, (0, 0), bits(0x3, 0), bits(0x1, 0)), bits(7, 0));
    }

    #[test]
    fn a_square_and_a_product_of_neighbours_have_a_known_bit() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let step = build.constant(entry, 3, 0);
        let next = build.op(entry, IntAdd, &[x, step], 0);
        let even = build.constant(entry, 2, 0);
        let other = build.op(entry, IntSub, &[x, even], 0);
        let square = build.op(entry, IntMult, &[x, x], 0);
        let neighbours = build.op(entry, IntMult, &[next, x], 0);
        let apart_by_even = build.op(entry, IntMult, &[x, other], 0);
        build.other(entry, &[square, neighbours, apart_by_even], &[]);
        let function = build.done();

        assert_eq!(known(&function, square), Ok(bits(2, 0)));
        assert_eq!(known(&function, neighbours), Ok(bits(1, 0)));
        assert_eq!(known(&function, apart_by_even), Ok(NOTHING));
        assert_eq!(apart_by_odd(&function, x, next), Ok(true));
        assert_eq!(apart_by_odd(&function, x, other), Ok(false));
    }

    #[test]
    fn a_computation_whose_bits_are_all_known_is_its_constant() {
        // Of x and x + 1 one is even, so the lowest bit of their product is clear.
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let one = build.constant(entry, 1, 0);
        let next = build.op(entry, IntAdd, &[x, one], 0);
        let product = build.op(entry, IntMult, &[x, next], 0);
        let lowest = build.op(entry, IntAnd, &[product, one], 0);
        build.other(entry, &[lowest], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0): v1 = const 1; v2 = INT_ADD(v0, v1); v3 = INT_MULT(v0, v2); \
                 v5 = const 0; other0(v5)"
            ]
        );
    }

    #[test]
    fn a_mask_that_clears_nothing_is_dropped() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[1]);
        let x = build.argument(entry, 0);
        let wide = build.op(entry, IntZExt, &[x], 0);
        let low = build.constant(entry, 0xff, 0);
        let masked = build.op(entry, IntAnd, &[wide, low], 0);
        let lower = build.constant(entry, 0x7f, 0);
        let cut = build.op(entry, IntAnd, &[wide, lower], 0);
        build.other(entry, &[masked, cut], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function), Ok(true));
        // The first mask kept every bit the byte could set; the second did not.
        assert_eq!(
            text(&function),
            [
                "^0(v0): v1 = INT_ZEXT(v0); v2 = const 255; v4 = const 127; \
                 v5 = INT_AND(v1, v4); other0(v1, v5)"
            ]
        );
    }

    #[test]
    fn a_value_is_never_equal_to_what_its_bits_rule_out() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let four = build.constant(entry, 4, 0);
        let times_four = build.op(entry, IntMult, &[x, four], 0);
        let odd = build.constant(entry, 7, 0);
        let same = build.op(entry, IntEqual, &[times_four, odd], 1);
        let differs = build.op(entry, IntNotEqual, &[times_four, odd], 1);
        let eight = build.constant(entry, 8, 0);
        let may_be = build.op(entry, IntEqual, &[times_four, eight], 1);
        let signed = build.op(entry, IntSLess, &[x, four], 1);
        build.other(entry, &[same, differs, may_be, signed], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0): v1 = const 4; v2 = INT_MULT(v0, v1); v3 = const 7; v9 = const 0; \
                 v10 = const 1; v6 = const 8; v7 = INT_EQUAL(v2, v6); v8 = INT_SLESS(v0, v1); \
                 other0(v9, v10, v7, v8)"
            ]
        );
    }

    #[test]
    fn what_is_kept_is_forgotten_when_a_rule_changes_the_function() {
        // The last block is listed before the one that makes what it reads,
        // so its rows are kept before the mask it reads through is dropped.
        // The mask stood nine computations back, one too far to see the byte
        // behind it; with the mask gone the byte is in sight, and the rules,
        // asked again, must not be told what was kept before.
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[1]);
        let late = build.block(&[]);
        let early = build.block(&[]);
        let x = build.argument(entry, 0);
        build.branch(entry, early, &[]);
        let wide = build.op(early, IntZExt, &[x], 0);
        let all = build.constant(early, 0xffff_ffff, 0);
        let masked = build.op(early, IntAnd, &[wide, all], 0);
        build.branch(early, late, &[]);
        let zero = build.constant(late, 0, 0);
        let mut chain = masked;
        for _ in 0..6 {
            chain = build.op(late, IntOr, &[chain, zero], 0);
        }
        let high = build.constant(late, 0xff00, 0);
        let none = build.op(late, IntAnd, &[chain, high], 0);
        build.other(late, &[none], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function), Ok(true));
        let late = &text(&function)[1];
        assert!(
            late.ends_with("v11 = const 65280; v13 = const 0; other0(v13)"),
            "{late}"
        );
    }
}
