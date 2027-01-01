//! The rules of the group `known_bits`, and how the bits of a value are worked
//! out.
//!
//! A bit of a value is known when it is the same whatever the function is
//! given: those above a widened byte are zero, and so is the lowest of
//! `x * (x + 1)`. A value all of whose bits are known is a constant, however
//! much is computed to hide it.
//!
//! Nothing is known here of the bits of a value wider than a [`Number`].

use ruint::Uint;
use rustc_hash::FxHashMap;
use smallvec::{SmallVec, smallvec};

use crate::Stop;
use crate::answer::{Answer, Builder, Rule};
use crate::function::{Function, OpId, ValueId};
use crate::inputs::{at, inputs_of};
use crate::kinds::{Kind, Pcode, is_truth};
use crate::same_sum::a_sum_and_itself;
use ouro_core::Opcode::{
    self, Copy, IntAdd, IntAnd, IntEqual, IntLeft, IntMult, IntNot, IntNotEqual, IntOr, IntRight,
    IntSExt, IntSub, IntXor, IntZExt, Piece, SubPiece,
};
use ouro_core::evaluate;
use ouro_core::number::{Number, ONE, below, low_ones, mask};

/// How far back through the computations of a value its bits are followed.
const DEPTH: usize = 8;

/// The bits of a value known to be zero and those known to be one, as two
/// masks.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct Bits<const BITS: usize = 512, const LIMBS: usize = 8> {
    zeros: Uint<BITS, LIMBS>,
    ones: Uint<BITS, LIMBS>,
}

/// The same of a value of 128 bits at most, as nearly all are. It takes much less
/// time and memory.
type Short = Bits<128, 2>;

impl Short {
    /// What stands for the bits of a wider value, and of one worked out from it: none
    /// is ever known to be zero and to be one.
    const TOO_WIDE: Self = Self {
        zeros: Uint::MAX,
        ones: Uint::MAX,
    };

    fn wide(self) -> Bits {
        Bits {
            zeros: Number::from(self.zeros),
            ones: Number::from(self.ones),
        }
    }
}

impl<const BITS: usize, const LIMBS: usize> Bits<BITS, LIMBS> {
    /// Nothing is known.
    const NOTHING: Self = Self {
        zeros: Uint::ZERO,
        ones: Uint::ZERO,
    };

    /// The bits known to be the one or the other.
    fn known(self) -> Uint<BITS, LIMBS> {
        self.zeros | self.ones
    }

    fn not(self) -> Self {
        Self {
            zeros: self.ones,
            ones: self.zeros,
        }
    }

    fn and(self, other: Self) -> Self {
        Self {
            zeros: self.zeros | other.zeros,
            ones: self.ones & other.ones,
        }
    }

    fn or(self, other: Self) -> Self {
        Self {
            zeros: self.zeros & other.zeros,
            ones: self.ones | other.ones,
        }
    }

    fn xor(self, other: Self) -> Self {
        let known = self.known() & other.known();
        let differ = self.ones ^ other.ones;
        Self {
            zeros: !differ & known,
            ones: differ & known,
        }
    }

    /// The bits of the value once `change` was done to each half of them.
    fn each(self, change: impl Fn(Uint<BITS, LIMBS>) -> Uint<BITS, LIMBS>) -> Self {
        Self {
            zeros: change(self.zeros),
            ones: change(self.ones),
        }
    }

    /// The same bits, with these known to be zero as well.
    fn and_zero(self, zeros: Uint<BITS, LIMBS>) -> Self {
        Self {
            zeros: self.zeros | zeros,
            ones: self.ones,
        }
    }
}

/// What is known of one value when it is followed back through no
/// computation, through one, through two and so on.
///
/// That is the same at most depths. So only those are kept where it is something
/// else than at the one before.
#[derive(Default, PartialEq, Eq, Debug)]
struct Row {
    /// How deep it was asked: it says nothing of what is beyond.
    asked: usize,
    /// What is known, and from which depth on. Before the first it is nothing.
    steps: SmallVec<[(usize, Bits); 1]>,
}

impl Row {
    /// The same is known from one depth on, however deep it is asked.
    fn since(depth: usize, bits: Bits) -> Self {
        let mut row = Self {
            asked: DEPTH,
            ..Self::default()
        };
        row.go_on(depth, bits);
        row
    }

    /// This is known from a depth on that is beyond all it has.
    fn go_on(&mut self, depth: usize, bits: Bits) {
        if self.at(depth) != bits {
            self.steps.push((depth, bits));
        }
    }

    /// What is known at a depth.
    fn at(&self, depth: usize) -> Bits {
        let known = self.steps.iter().rev().find(|(from, _)| *from <= depth);
        known.map_or(Bits::NOTHING, |(_, bits)| *bits)
    }

    /// Whether something else is known at a depth than at the one before.
    fn turns_at(&self, depth: usize) -> bool {
        self.steps.iter().any(|(from, _)| *from == depth)
    }
}

/// What was found of the function as it stands.
#[derive(Default)]
pub(crate) struct Kept {
    rows: FxHashMap<ValueId, Row>,
    /// What is known of each value that was followed back with no end, by the
    /// value's number.
    with_no_end: Vec<Option<Short>>,
}

impl Kept {
    /// Forget everything: the function is another now.
    pub(crate) fn clear(&mut self) {
        self.rows.clear();
        self.with_no_end.clear();
    }

    /// Forget what is known of a value, and with it all that was worked out from
    /// that.
    pub(crate) fn forget(&mut self, function: &Function, value: ValueId) {
        let mut waiting: SmallVec<[ValueId; 16]> = smallvec![value];
        while let Some(value) = waiting.pop() {
            let bits = self.with_no_end.get_mut(value.index());
            let was_followed = bits.is_some_and(|bits| bits.take().is_some());
            // Whatever was worked out from it is kept only while it is.
            if self.rows.remove(&value).is_some() || was_followed {
                let readers = function.readers(value);
                waiting.extend(readers.flat_map(|reader| function.results(reader.op)));
            }
        }
    }

    /// What is known of a value that was followed back with no end, if it was.
    fn with_no_end(&self, value: ValueId) -> Option<&Short> {
        self.with_no_end.get(value.index())?.as_ref()
    }

    /// What is known of a computation's input at a depth. An input it does not have
    /// is one that nothing is known of.
    fn of_input(&self, input: Option<&ValueId>, depth: usize) -> Bits {
        input.map_or(Bits::NOTHING, |input| self.rows[input].at(depth))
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
/// `most`.
fn width_of(function: &Function, value: ValueId, most: usize) -> Result<Option<u32>, Stop> {
    let bits = function.size_of(value)?.checked_mul(8);
    Ok(bits.filter(|bits| *bits as usize <= most))
}

/// How many bits, counted from the lowest, are set without a gap.
fn trailing<const BITS: usize, const LIMBS: usize>(known: Uint<BITS, LIMBS>) -> u32 {
    known.trailing_ones() as u32
}

/// Whether one of two values is the other with an odd number added to it or
/// taken from it.
fn apart_by_odd(function: &Function, a: ValueId, b: ValueId) -> Result<bool, Stop> {
    Ok(function.is_odd_step_from(a, b)? || function.is_odd_step_from(b, a)?)
}

impl Function {
    /// Whether `value` is `other` with an odd number added to it or taken from it.
    fn is_odd_step_from(&self, value: ValueId, other: ValueId) -> Result<bool, Stop> {
        let sum = inputs_of(self, value, IntAdd);
        let Some(sides) = sum.or_else(|| inputs_of(self, value, IntSub)) else {
            return Ok(false);
        };
        let is_odd = |number: Number| number.bit(0);
        Ok(at(&sides, 0)? == other && self.constant(at(&sides, 1)?).is_some_and(is_odd))
    }
}

/// The bits of `value` known to be zero and those known to be one.
fn known_bits(b: &mut Builder<'_>, value: ValueId) -> Result<Bits, Stop> {
    let kept = &mut b.kept.bits;
    let function = &*b.function;
    Search { function, kept }.by_depth(value, DEPTH)?;
    Ok(kept.rows[&value].at(DEPTH))
}

/// The same where `says` holds of them, and None where it does not.
///
/// It has to be something that stays true when more is known. For it is asked
/// of what is known with no end to how far the value is followed back before it
/// is asked of the bits themselves. That is as much at least and takes much less
/// to find, and nearly always it says no already.
fn known_if(
    b: &mut Builder<'_>,
    value: ValueId,
    says: impl Fn(&Bits) -> bool,
) -> Result<Option<Bits>, Stop> {
    let kept = &mut b.kept.bits;
    let function = &*b.function;
    let most = Search { function, kept }.with_no_end(value)?;
    if most != Short::TOO_WIDE && !says(&most.wide()) {
        return Ok(None);
    }
    Ok(Some(known_bits(b, value)?).filter(says))
}

/// Whether no bit may be set in both of two values. Then `|` and `^` add them up.
pub(crate) fn share_no_bit(b: &mut Builder<'_>, x: ValueId, y: ValueId) -> Result<bool, Stop> {
    let clear = known_bits(b, x)?.zeros | known_bits(b, y)?.zeros;
    Ok(Some(clear) == mask(b.function.size_of(x)?))
}

/// A function, and what was found so far of the bits of its values.
struct Search<'f> {
    function: &'f Function,
    kept: &'f mut Kept,
}

impl Search<'_> {
    /// What is known of a value that is followed back with no end. Each value is
    /// worked out once from its inputs, which are looked at before it.
    fn with_no_end(&mut self, value: ValueId) -> Result<Short, Stop> {
        if let Some(bits) = self.kept.with_no_end(value) {
            return Ok(*bits);
        }
        let mut waiting: SmallVec<[ValueId; 8]> = smallvec![value];
        while let Some(next) = waiting.last().copied() {
            let maker = self.function.maker(next);
            let followed = maker.map_or(Ok(None), |maker| Followed::of(self.function, maker))?;
            let inputs = followed.as_ref().map_or(&[][..], |one| one.inputs);
            let is_missing = |input: &ValueId| self.kept.with_no_end(*input).is_none();
            let before = waiting.len();
            waiting.extend(inputs.iter().copied().filter(is_missing));
            if waiting.len() > before {
                // Code that never runs may work out a value from itself, and then
                // nothing is known of it meanwhile.
                self.keep(next, Short::NOTHING);
                continue;
            }
            waiting.pop();
            let bits = match &followed {
                Some(followed) => self.through(followed)?,
                None => self.at_once(next)?,
            };
            self.keep(next, bits);
        }
        Ok(self.input(&[value], 0))
    }

    fn keep(&mut self, value: ValueId, bits: Short) {
        let kept = &mut self.kept.with_no_end;
        if kept.len() <= value.index() {
            // There is room for all at once, or it would grow with every few values.
            kept.resize(self.function.values.len(), None);
        }
        kept[value.index()] = Some(bits);
    }

    /// What is known of one of some values that were followed back with no end.
    fn input(&self, inputs: &[ValueId], index: usize) -> Short {
        let input = inputs.get(index);
        let known = input.and_then(|input| self.kept.with_no_end(*input));
        *known.unwrap_or(&Short::NOTHING)
    }

    /// What is known of the result of a computation whose inputs were looked at.
    fn through(&self, followed: &Followed<'_, 128, 2>) -> Result<Short, Stop> {
        let [first, second] = [0, 1].map(|index| self.input(followed.inputs, index));
        if [first, second].contains(&Short::TOO_WIDE) {
            return Ok(Short::TOO_WIDE);
        }
        followed.result(first, second)
    }

    /// What is known of a value without a look at any other.
    fn at_once(&self, value: ValueId) -> Result<Short, Stop> {
        let Some(width) = width_of(self.function, value, 128)? else {
            return Ok(Short::TOO_WIDE);
        };
        let all = low_ones(width);
        let maker = self.function.maker(value);
        Ok(match maker.map(|maker| &self.function[maker].kind) {
            Some(Kind::Pcode(Pcode::Const { value })) => {
                let ones = Uint::wrapping_from(*value);
                let zeros = !ones & all;
                Short { zeros, ones }
            }
            Some(Kind::Compute(opcode)) if is_truth(*opcode) => {
                Short::NOTHING.and_zero(all & !Uint::ONE)
            }
            // It is followed, but for an input that is wider.
            Some(Kind::Compute(opcode)) if is_followed(*opcode) => Short::TOO_WIDE,
            _ => Short::NOTHING,
        })
    }

    /// See to it that the row kept for `value` says what is known of it at each
    /// depth from none to `depth`.
    ///
    /// The answer at one depth comes from the inputs' answers at the depth
    /// before, so a row is made from the inputs' rows, and a value is looked at
    /// once however many values are worked out from it.
    fn by_depth(&mut self, value: ValueId, depth: usize) -> Result<(), Stop> {
        let row = self.kept.rows.get(&value);
        if row.is_some_and(|row| row.asked >= depth) {
            return Ok(());
        }
        let row = self.row(value, depth)?;
        self.kept.rows.insert(value, row);
        Ok(())
    }

    /// What is known of a value at each depth from none to `depth` at least.
    fn row(&mut self, value: ValueId, depth: usize) -> Result<Row, Stop> {
        let mask = mask(self.function.size_of(value)?);
        let (Some(maker), Some(mask)) = (self.function.maker(value), mask) else {
            return Ok(Row::since(0, Bits::NOTHING));
        };
        match self.function[maker].kind {
            Kind::Pcode(Pcode::Const { value: ones }) => {
                let zeros = !ones & mask;
                Ok(Row::since(0, Bits { zeros, ones }))
            }
            Kind::Compute(opcode) if is_truth(opcode) => {
                Ok(Row::since(1, Bits::NOTHING.and_zero(mask & !ONE)))
            }
            _ => self.computed(maker, depth),
        }
    }

    /// The same of what an operation makes that may be followed.
    fn computed(&mut self, maker: OpId, depth: usize) -> Result<Row, Stop> {
        let Some(before) = depth.checked_sub(1) else {
            return Ok(Row::default());
        };
        let Some(followed) = Followed::of(self.function, maker)? else {
            return Ok(Row::since(0, Bits::NOTHING));
        };
        for input in followed.inputs {
            self.by_depth(*input, before)?;
        }
        followed.row(self.kept, depth)
    }
}

/// A computation whose bits are followed back through its inputs, in numbers of so
/// many bits.
struct Followed<'f, const BITS: usize = 512, const LIMBS: usize = 8> {
    function: &'f Function,
    opcode: Opcode,
    inputs: &'f [ValueId],
    /// All ones as wide as the result.
    mask: Uint<BITS, LIMBS>,
    /// How many bits wide the first input is.
    width: u32,
}

impl Followed<'_> {
    /// What is known of the result at each depth from none to `depth`, which is
    /// one at least. The rows of the inputs are kept already.
    fn row(&self, kept: &Kept, depth: usize) -> Result<Row, Stop> {
        let mut row = Row {
            asked: depth,
            ..Row::default()
        };
        for before in 0..depth {
            let turns = |input| kept.rows[input].turns_at(before);
            // Where nothing else is known of the inputs than at the depth before,
            // nothing else is of the result.
            if before == 0 || self.inputs.iter().any(turns) {
                let [first, second] =
                    [0, 1].map(|index| kept.of_input(self.inputs.get(index), before));
                row.go_on(before + 1, self.result(first, second)?);
            }
        }
        Ok(row)
    }
}

impl<'f, const BITS: usize, const LIMBS: usize> Followed<'f, BITS, LIMBS> {
    /// The computation an operation is. None where it is none that is followed,
    /// and where the numbers do not hold what it works with.
    fn of(function: &'f Function, maker: OpId) -> Result<Option<Self>, Stop> {
        let opcode = function[maker].kind.opcode();
        let Some(opcode) = opcode.filter(|opcode| is_followed(*opcode)) else {
            return Ok(None);
        };
        let inputs = &function[maker].operands;
        let made = width_of(function, function.result(maker), BITS)?;
        let width = width_of(function, at(inputs, 0)?, BITS)?;
        Ok(made.zip(width).map(|(made, width)| Self {
            function,
            opcode,
            inputs,
            mask: low_ones(made),
            width,
        }))
    }

    /// What is known of the result, from what is known of the inputs.
    fn result(
        &self,
        first: Bits<BITS, LIMBS>,
        second: Bits<BITS, LIMBS>,
    ) -> Result<Bits<BITS, LIMBS>, Stop> {
        match self.opcode {
            Copy | IntAnd | IntOr | IntXor | IntNot => Ok(self.bitwise(first, second)),
            IntAdd | IntSub | IntMult => self.low_bits(first, second),
            _ => self.moved(first, second),
        }
    }

    /// The same where each bit comes from the bits in its own place.
    fn bitwise(&self, first: Bits<BITS, LIMBS>, second: Bits<BITS, LIMBS>) -> Bits<BITS, LIMBS> {
        match self.opcode {
            IntAnd => first.and(second),
            IntOr => first.or(second),
            IntXor => first.xor(second),
            IntNot => first.not(),
            _ => first,
        }
    }

    /// The same where the bits are only put in another place.
    fn moved(
        &self,
        first: Bits<BITS, LIMBS>,
        second: Bits<BITS, LIMBS>,
    ) -> Result<Bits<BITS, LIMBS>, Stop> {
        match self.opcode {
            IntZExt | IntSExt => Ok(self.widened(first)),
            SubPiece => self.part(first),
            Piece => self.joined(first, second),
            IntLeft | IntRight => self.shifted(first),
            _ => Ok(Bits::NOTHING),
        }
    }

    fn widened(&self, known: Bits<BITS, LIMBS>) -> Bits<BITS, LIMBS> {
        let high = self.mask & !low_ones(self.width);
        if self.opcode == IntZExt {
            return known.and_zero(high);
        }
        // The bits above the input are copies of its highest.
        let sign = self.width as usize - 1;
        known.each(|bits| if bits.bit(sign) { bits | high } else { bits })
    }

    fn part(&self, known: Bits<BITS, LIMBS>) -> Result<Bits<BITS, LIMBS>, Stop> {
        // With more bytes skipped, every bit a number has is shifted out.
        let Some(bytes) = self.second_below(BITS as u32 / 8)? else {
            return Ok(Bits::NOTHING);
        };
        Ok(known.each(|bits| (bits >> (8 * bytes)) & self.mask))
    }

    fn joined(
        &self,
        high: Bits<BITS, LIMBS>,
        low: Bits<BITS, LIMBS>,
    ) -> Result<Bits<BITS, LIMBS>, Stop> {
        let Some(width) = width_of(self.function, at(self.inputs, 1)?, BITS)? else {
            return Ok(Bits::NOTHING);
        };
        let high = high.each(|bits| bits << width as usize);
        Ok(Bits {
            zeros: high.zeros | low.zeros,
            ones: high.ones | low.ones,
        })
    }

    fn shifted(&self, known: Bits<BITS, LIMBS>) -> Result<Bits<BITS, LIMBS>, Stop> {
        let Some(by) = self.second_below(self.width)? else {
            return Ok(Bits::NOTHING);
        };
        Ok(if self.opcode == IntLeft {
            let moved = known.each(|bits| (bits << by) & self.mask);
            moved.and_zero(low_ones::<BITS, LIMBS>(by as u32) & self.mask)
        } else {
            let moved = known.each(|bits| bits >> by);
            moved.and_zero(self.mask & !(self.mask >> by))
        })
    }

    /// The second input, where it is a constant below `limit`.
    fn second_below(&self, limit: u32) -> Result<Option<usize>, Stop> {
        let number = self.function.constant(at(self.inputs, 1)?);
        let count = number.and_then(|number| below(number, limit));
        Ok(count.map(|count| count as usize))
    }

    /// The low bits of a sum, a difference or a product, which depend only on
    /// the low bits of the inputs.
    fn low_bits(
        &self,
        first: Bits<BITS, LIMBS>,
        second: Bits<BITS, LIMBS>,
    ) -> Result<Bits<BITS, LIMBS>, Stop> {
        let settled = low_ones(trailing(first.known()).min(trailing(second.known())));
        let size = self.width / 8;
        let inputs = [first.ones & settled, second.ones & settled];
        let Some(low) = evaluate(self.opcode, &inputs, &[size, size], size) else {
            return Ok(Bits::NOTHING);
        };
        let (zeros, ones) = (!low & settled, low & settled);
        let known = Bits { zeros, ones };
        if self.opcode == IntMult {
            return Ok(known.and_zero(self.zeros_of_product(first, second)?));
        }
        Ok(known)
    }

    /// The low bits that are zero in a product whatever its inputs' ones are.
    fn zeros_of_product(
        &self,
        first: Bits<BITS, LIMBS>,
        second: Bits<BITS, LIMBS>,
    ) -> Result<Uint<BITS, LIMBS>, Stop> {
        let zeros = trailing(first.zeros) + trailing(second.zeros);
        let zeros = low_ones(self.width.min(zeros));
        let (x, y) = (at(self.inputs, 0)?, at(self.inputs, 1)?);
        Ok(if apart_by_odd(self.function, x, y)? {
            // Of two numbers an odd step apart one is even, and so is the product.
            zeros | Uint::ONE
        } else if x == y {
            // A square is 0 or 1 modulo 4.
            zeros | Uint::from(2_u32)
        } else {
            zeros
        })
    }
}

fn every_bit_is_known(b: &mut Builder<'_>, op: OpId) -> Answer {
    let (result, all) = (b.function.result(op), mask(b.size));
    let known = known_if(b, result, |known| Some(known.known()) == all)?;
    Ok(known.map(|known| b.constant(known.ones)))
}

fn mask_that_clears_nothing(b: &mut Builder<'_>, op: OpId) -> Answer {
    let inputs = &b.function[op].operands;
    let (x, y) = (at(inputs, 0)?, at(inputs, 1)?);
    let Some(kept) = b.function.constant(y) else {
        return Ok(None);
    };
    let all = mask(b.size);
    let known = known_if(b, x, |known| Some(kept | known.zeros) == all)?;
    Ok(known.map(|_| x))
}

fn equal_to_what_it_cannot_be(b: &mut Builder<'_>, op: OpId) -> Answer {
    let inputs = &b.function[op].operands;
    let (x, y) = (at(inputs, 0)?, at(inputs, 1)?);
    let Some(wanted) = b.function.constant(y) else {
        return Ok(None);
    };
    // A bit wanted set that is known clear, or wanted clear that is known set.
    let known = known_if(b, x, |known| {
        !(wanted & known.zeros | !wanted & known.ones).is_zero()
    })?;
    let differs = b.opcode == IntNotEqual;
    Ok(known.map(|_| b.constant(Number::from(differs))))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::{Build, text};
    use crate::rewrite::{Apply, run_rules};
    use ouro_core::Opcode::{IntLess, IntSLess};
    use ouro_core::number::ZERO;
    use proptest::prelude::*;

    const NOTHING: Bits = Bits::NOTHING;

    fn number(value: u64) -> Number {
        Number::from(value)
    }

    fn bits(zeros: u64, ones: u64) -> Bits {
        Bits {
            zeros: number(zeros),
            ones: number(ones),
        }
    }

    fn search<'f>(function: &'f Function, kept: &'f mut Kept) -> Search<'f> {
        Search { function, kept }
    }

    fn short(bits: Bits) -> Short {
        Short {
            zeros: Uint::wrapping_from(bits.zeros),
            ones: Uint::wrapping_from(bits.ones),
        }
    }

    /// What a value's computation makes known of it, from what is known of its
    /// two inputs. That is the same in short numbers, where these hold the values.
    fn through(function: &Function, value: ValueId, first: Bits, second: Bits) -> Bits {
        let maker = function.maker(value).unwrap();
        let followed = Followed::of(function, maker).unwrap().unwrap();
        let known = followed.result(first, second).unwrap();
        if let Some(followed) = Followed::of(function, maker).unwrap() {
            let found = followed.result(short(first), short(second)).unwrap();
            assert_eq!(found.wide(), known);
        }
        known
    }

    /// What is known of a value, asked as a rule asks it.
    fn known(function: &Function, value: ValueId) -> Result<Bits, Stop> {
        let mut kept = Kept::default();
        search(function, &mut kept).by_depth(value, DEPTH)?;
        Ok(kept.rows[&value].at(DEPTH))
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
        search(&function, &mut kept).by_depth(less, DEPTH).unwrap();
        let row = &kept.rows[&less];
        assert_eq!(row.asked, DEPTH);
        assert_eq!(row.at(0), NOTHING);
        assert!((1..=DEPTH).all(|depth| row.at(depth) == bits(0xfe, 0)));
        // What is the same at most depths is kept once.
        assert_eq!(row.steps.len(), 1);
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
        search(&function, &mut kept).by_depth(copy, 1).unwrap();
        let said = |kept: &Kept, value| -> Vec<Bits> {
            let row = &kept.rows[&value];
            (0..=row.asked).map(|depth| row.at(depth)).collect()
        };
        // The copy is followed through itself, and what it copies not at all.
        assert_eq!(said(&kept, copy), [NOTHING, NOTHING]);
        assert_eq!(said(&kept, masked), [NOTHING]);
        search(&function, &mut kept).by_depth(copy, 2).unwrap();
        assert_eq!(said(&kept, copy), [NOTHING, NOTHING, bits(0xffff_ff00, 0)]);
        assert_eq!(said(&kept, masked), [NOTHING, bits(0xffff_ff00, 0)]);
    }

    #[test]
    fn more_is_known_one_computation_after_it_is_of_either_input() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, byte) = (build.argument(entry, 0), build.argument(entry, 1));
        let wide = build.op(entry, IntZExt, &[byte], 0);
        let copy = build.op(entry, Copy, &[wide], 0);
        let both = [[copy, x], [x, copy]].map(|inputs| build.op(entry, IntAnd, &inputs, 0));
        build.other(entry, &both, &[]);
        let function = build.done();

        let mut kept = Kept::default();
        for made in both {
            search(&function, &mut kept).by_depth(made, DEPTH).unwrap();
            assert_eq!(kept.rows[&made].steps[..], [(3, bits(0xffff_ff00, 0))]);
        }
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
                search(&function, &mut kept).by_depth(value, depth).unwrap();
                let found = kept.rows[&value].at(depth);
                let mut alone = Kept::default();
                search(&function, &mut alone).by_depth(value, depth).unwrap();
                prop_assert_eq!(found, alone.rows[&value].at(depth));
                let most = search(&function, &mut kept).with_no_end(value).unwrap().wide();
                prop_assert_eq!(found.zeros & most.zeros, found.zeros);
                prop_assert_eq!(found.ones & most.ones, found.ones);
                if let Some(worth) = worth {
                    prop_assert_eq!(worth & most.zeros, ZERO);
                    prop_assert_eq!(worth & most.ones, most.ones);
                }
            }
        }
    }

    proptest! {
        #[test]
        fn what_is_kept_after_a_change_is_what_would_be_found_then(
            made in prop::collection::vec(
                (prop::sample::select(Opcode::ALL), 0..6_usize, any::<usize>()), 1..40),
            changes in prop::collection::vec(any::<(usize, usize)>(), 1..6),
        ) {
            let (mut function, values) = computed([1, 2], &made);
            let values: Vec<ValueId> = values.into_iter().map(|(value, _)| value).collect();
            let [mut kept, mut with_no_end] = [Kept::default(), Kept::default()];
            for (place, other) in changes {
                for value in &values {
                    search(&function, &mut kept).by_depth(*value, DEPTH).unwrap();
                    search(&function, &mut with_no_end).with_no_end(*value).unwrap();
                }
                // Whoever reads one of them reads one that comes before it.
                let place = 1 + place % (values.len() - 1);
                kept.forget(&function, values[place]);
                with_no_end.forget(&function, values[place]);
                function.replace_all_uses_with(values[place], values[other % place]);
                for value in &values[..place] {
                    prop_assert!(kept.rows.contains_key(value));
                    prop_assert!(with_no_end.with_no_end(*value).is_some());
                }
                for (value, row) in &kept.rows {
                    let mut alone = Kept::default();
                    search(&function, &mut alone).by_depth(*value, DEPTH).unwrap();
                    prop_assert_eq!(row, &alone.rows[value]);
                }
                for value in &values {
                    let found = search(&function, &mut Kept::default()).with_no_end(*value);
                    prop_assert_eq!(search(&function, &mut with_no_end).with_no_end(*value), found);
                }
            }
        }
    }

    /// A byte made wider and copied so many times, and a mask that clears nothing
    /// of it.
    fn masked_after(copies: usize) -> Function {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[1]);
        let mut value = build.op(entry, IntZExt, &[build.argument(entry, 0)], 0);
        for _ in 0..copies {
            value = build.op(entry, Copy, &[value], 0);
        }
        let low = build.constant(entry, 0xff, 0);
        let masked = build.op(entry, IntAnd, &[value, low], 0);
        build.other(entry, &[masked], &[]);
        build.done()
    }

    #[test]
    fn a_rule_goes_by_what_is_known_so_many_computations_back_and_no_more() {
        assert_eq!(settle(&mut masked_after(DEPTH - 1)), Ok(true));
        assert_eq!(settle(&mut masked_after(DEPTH)), Ok(false));
    }

    #[test]
    fn a_value_is_followed_back_with_no_end_however_far_that_is() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let low = build.constant(entry, 0xff, 0);
        let mut copy = build.op(entry, IntAnd, &[build.argument(entry, 0), low], 0);
        for _ in 0..100_000 {
            copy = build.op(entry, Copy, &[copy], 0);
        }
        build.other(entry, &[copy], &[]);
        let function = build.done();

        let found = search(&function, &mut Kept::default()).with_no_end(copy);
        assert_eq!(found, Ok(short(bits(0xffff_ff00, 0))));
    }

    #[test]
    fn what_takes_wider_numbers_is_looked_at_by_depth() {
        // Nothing but zeros is above the low half of a byte that was made so wide.
        let mut build = Build::new(&[8, 256, 32]);
        let entry = build.block(&[0]);
        let wide = build.op(entry, IntZExt, &[build.argument(entry, 0)], 1);
        let half = build.constant(entry, 16, 2);
        let high = build.op(entry, SubPiece, &[wide, half], 2);
        let sum = build.op(entry, IntAdd, &[high, half], 2);
        build.other(entry, &[sum], &[]);
        let mut function = build.done();

        for value in [wide, high, sum] {
            let found = search(&function, &mut Kept::default()).with_no_end(value);
            assert_eq!(found, Ok(Short::TOO_WIDE));
        }
        assert_eq!(settle(&mut function), Ok(true));
        let left = text(&function).concat();
        assert!(left.ends_with("const 16; other0(v6)"), "{left}");
    }

    #[test]
    fn nothing_is_known_of_a_value_that_is_worked_out_from_itself() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let first = build.op(entry, Copy, &[x], 0);
        let second = build.op(entry, Copy, &[first], 0);
        build.other(entry, &[second], &[]);
        let mut function = build.done();
        // Only in code that never runs is there such a circle.
        function.replace_all_uses_with(x, second);

        let found = search(&function, &mut Kept::default()).with_no_end(second);
        assert_eq!(found, Ok(Short::NOTHING));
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
        through(&function, made, first, second)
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
        through(&function, made, first, NOTHING)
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
        let top = Bits {
            zeros: ONE,
            ones: ZERO,
        };
        assert_eq!(through(&function, made, top, NOTHING), NOTHING);
        assert_eq!(through(&function, made, NOTHING, top), top);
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
    fn a_value_with_a_bit_set_is_never_equal_to_a_number_without_it() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let one = build.constant(entry, 1, 0);
        let odd = build.op(entry, IntOr, &[x, one], 0);
        let four = build.constant(entry, 4, 0);
        let is_four = build.op(entry, IntEqual, &[odd, four], 1);
        build.other(entry, &[is_four], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            ["^0(v0): v1 = const 1; v2 = INT_OR(v0, v1); v3 = const 4; v5 = const 0; other0(v5)"]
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
