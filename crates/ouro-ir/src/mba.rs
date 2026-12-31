//! The rule of the group `mba`.
//!
//! An obfuscator hides `x + y` as `(x ^ y) + 2 * (x & y)`: arithmetic over
//! bitwise operations, true for every input and hard to read. The one rule of
//! the group undoes the whole linear family at once. A sum of bitwise
//! expressions of a few variables, each times a constant, is settled by its
//! values where every variable is all zeros or all ones. Those values give
//! its coefficients over the products `x`, `y`, `x & y` and so on; from them
//! a short expression with the same coefficients is built, and it stands in
//! for the original when it is shorter.
//!
//! What an expression comes to is only ever kept under a mask as wide as the
//! expression, and sums, differences and products that wrap at 512 bits say
//! the same under any such mask. The multipliers of the answer are found with
//! numbers that have a sign, which are `BigInt`s and have no widest.

use std::sync::LazyLock;

use num_bigint::{BigInt, BigUint, Sign};
use num_integer::Integer;
use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;

use crate::Stop;
use crate::answer::{Answer, Builder, Rule};
use crate::function::{Function, OpId, ValueId};
use crate::inputs::at;
use ouro_core::Opcode::{
    self, IntAdd, IntAnd, IntLeft, IntMult, IntNegative, IntNot, IntOr, IntSub, IntXor,
};
use ouro_core::number::{Number, ONE, WIDEST, ZERO, below, low_ones, mask};

/// The most variables an expression may have, whatever is asked for: the work
/// doubles with each.
const MOST: usize = 4;

/// How deep an expression is followed. What lies deeper is taken for a
/// variable, which is true of any value, so that no expression is nested too
/// deep for the functions here that call themselves.
const DEEPEST: usize = 500;

/// The rules for a kind of operation, in the order they are asked.
pub(crate) fn of(kind: Opcode) -> &'static [Rule] {
    if inputs_of(kind).is_some() {
        &[linear_combination]
    } else {
        &[]
    }
}

/// How many inputs a kind of operation has that expressions are made of.
const fn inputs_of(kind: Opcode) -> Option<usize> {
    match kind {
        IntNot | IntNegative => Some(1),
        IntAnd | IntOr | IntXor | IntAdd | IntSub | IntMult | IntLeft => Some(2),
        _ => None,
    }
}

/// Whether an operation treats each bit by itself.
const fn is_bitwise(kind: Opcode) -> bool {
    matches!(kind, IntAnd | IntOr | IntXor | IntNot)
}

/// What a value is in an expression of one width.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum What {
    /// A number.
    Const,
    /// A variable: whatever the expression is not followed through.
    Leaf,
    /// Bitwise operations over variables.
    Bits,
    /// A sum of those, each times a number.
    Linear,
}

/// What each value is, in an expression so many bytes wide.
type Kinds = FxHashMap<(u32, ValueId), What>;

/// An input of a single operation: a variable by its place among the
/// variables, or a number.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
enum Input {
    Variable(usize),
    Number(Number),
}

/// A single operation, its width in bytes, and its inputs.
type Single = (Opcode, u32, SmallVec<[Input; 2]>);

/// What the rule keeps from one computation to the next.
#[derive(Default)]
pub(crate) struct Kept {
    /// What each value was found to be, in the function as it stands.
    kinds: Kinds,
    /// What [`Shape::needs_none`] answered. It is of no function, so nothing
    /// forgets it.
    // ponytail: kept for one run of `simplify`. One table for all runs, if a
    // profile shows the first asks.
    needs_none: FxHashMap<Single, bool>,
}

impl Kept {
    /// Forget what is of the function: it is another now.
    pub(crate) fn clear(&mut self) {
        self.kinds.clear();
    }

    /// Read the expression that is asked about.
    fn read<'a>(&'a mut self, function: &'a Function, asked: Asked) -> Result<Shape<'a>, Stop> {
        let mut shape = Shape {
            function,
            kept: self,
            asked,
            leaves: SmallVec::new(),
            seen: FxHashSet::default(),
            cost: 0,
        };
        if shape.kind(asked.root, 0)? != What::Leaf {
            shape.collect(asked.root, 0)?;
        }
        Ok(shape)
    }
}

/// The expression the rule is asked about.
#[derive(Clone, Copy)]
struct Asked {
    /// The value it comes to.
    root: ValueId,
    /// How many bytes wide it is, and all ones of that width.
    size: u32,
    mask: Number,
    /// More variables than this and it is given up, so the count stops there.
    most: usize,
}

/// The computation that made a value of an expression.
fn made_by(function: &Function, value: ValueId) -> Result<(OpId, Opcode), Stop> {
    function
        .maker(value)
        .and_then(|maker| Some((maker, function[maker].kind.opcode()?)))
        .ok_or(Stop::NotRepeated(
            "part of an expression that no computation made",
        ))
}

/// An expression read as a linear combination of bitwise expressions.
struct Shape<'a> {
    function: &'a Function,
    kept: &'a mut Kept,
    asked: Asked,
    /// The variables, in the order they are met.
    leaves: SmallVec<[ValueId; MOST + 1]>,
    /// The values met so far.
    seen: FxHashSet<ValueId>,
    /// How many operations the expression is made of.
    cost: usize,
}

impl Shape<'_> {
    /// What a value is in this expression, `nesting` operations into it.
    fn kind(&mut self, value: ValueId, nesting: usize) -> Result<What, Stop> {
        let place = (self.asked.size, value);
        if let Some(found) = self.kept.kinds.get(&place) {
            return Ok(*found);
        }
        let function = self.function;
        let mut found = What::Leaf;
        if function.constant(value).is_some() {
            found = What::Const;
        } else if let Some((maker, opcode)) = self.followed(value)?
            && nesting < DEEPEST
        {
            let inputs = function[maker].operands.iter();
            let inputs = inputs.map(|input| Ok((*input, self.kind(*input, nesting + 1)?)));
            let inputs: Result<SmallVec<[(ValueId, What); 2]>, Stop> = inputs.collect();
            found = self.of_computation(opcode, &inputs?);
        }
        self.kept.kinds.insert(place, found);
        Ok(found)
    }

    /// The computation that made a value, when it is one that expressions are
    /// made of and as wide as this one.
    fn followed(&self, value: ValueId) -> Result<Option<(OpId, Opcode)>, Stop> {
        let Ok((maker, opcode)) = made_by(self.function, value) else {
            return Ok(None);
        };
        let has_all = inputs_of(opcode) == Some(self.function[maker].operands.len());
        let fits = has_all && self.function.size_of(value)? == self.asked.size;
        Ok(fits.then_some((maker, opcode)))
    }

    /// What a computation as wide as the expression is, from what each of its
    /// inputs is.
    fn of_computation(&self, kind: Opcode, inputs: &[(ValueId, What)]) -> What {
        if is_bitwise(kind) {
            let is_plain = inputs.iter().all(|(input, what)| match what {
                What::Leaf | What::Bits => true,
                What::Const => self.is_all_or_none(*input),
                What::Linear => false,
            });
            return match kind {
                _ if is_plain => What::Bits,
                // Not e is minus e minus one.
                IntNot => What::Linear,
                _ => What::Leaf,
            };
        }
        let is_number = |(_, what): &(ValueId, What)| *what == What::Const;
        let is_linear = match kind {
            IntMult => inputs.iter().any(is_number),
            IntLeft => is_number(&inputs[1]),
            _ => true,
        };
        if is_linear { What::Linear } else { What::Leaf }
    }

    /// Whether a value is the number of no bits or of all: only those two are
    /// bitwise.
    fn is_all_or_none(&self, value: ValueId) -> bool {
        let number = self.function.constant(value);
        number.is_some_and(|number| number.is_zero() || number == self.asked.mask)
    }

    /// Count the operations of the expression and list its variables, from
    /// `value` down, which is `nesting` operations into it.
    fn collect(&mut self, value: ValueId, nesting: usize) -> Result<(), Stop> {
        if !self.seen.insert(value) {
            return Ok(());
        }
        let kind = self.kept.kinds.get(&(self.asked.size, value));
        match kind.ok_or(Stop::NotRepeated("a value the expression was not read to"))? {
            What::Const => {}
            // What a value is may be known from another expression, where it
            // was nested less deep.
            What::Bits | What::Linear if nesting < DEEPEST => {
                self.cost += 1;
                self.collect_inputs(value, nesting + 1)?;
            }
            What::Leaf | What::Bits | What::Linear => self.leaves.push(value),
        }
        Ok(())
    }

    /// The same for what a value was computed from, until there are too many
    /// variables.
    fn collect_inputs(&mut self, value: ValueId, nesting: usize) -> Result<(), Stop> {
        let function = self.function;
        let (maker, _) = made_by(function, value)?;
        for input in &function[maker].operands {
            if self.leaves.len() > self.asked.most {
                break;
            }
            self.collect(*input, nesting)?;
        }
        Ok(())
    }

    /// What `value` comes to where the variables are as `given`. It is followed
    /// as [`Self::collect`] followed it, and so no deeper.
    fn value_at(
        &self,
        value: ValueId,
        given: &mut FxHashMap<ValueId, Number>,
    ) -> Result<Number, Stop> {
        if let Some(found) = given.get(&value) {
            return Ok(*found);
        }
        if let Some(number) = self.function.constant(value) {
            return Ok(number);
        }
        let (maker, opcode) = made_by(self.function, value)?;
        let operands = &self.function[maker].operands;
        let first = self.value_at(at(operands, 0)?, given)?;
        let second = match operands.get(1) {
            Some(second) => self.value_at(*second, given)?,
            None => ZERO,
        };
        let found = operate(opcode, [first, second])? & self.asked.mask;
        given.insert(value, found);
        Ok(found)
    }

    /// What the expression comes to where every variable is all zeros or all
    /// ones. Entry `p` is its value where those are all ones whose bits are set
    /// in `p`.
    fn table(&self) -> Result<Vec<Number>, Stop> {
        let Asked { root, mask, .. } = self.asked;
        (0..1_usize << self.leaves.len())
            .map(|point| {
                let leaves = self.leaves.iter().enumerate();
                let given = leaves.map(|(place, leaf)| (*leaf, all_ones_at(point, place, mask)));
                self.value_at(root, &mut given.collect())
            })
            .collect()
    }

    /// The inputs of the one operation `op` that the expression is.
    fn inputs_of(&self, op: OpId) -> Result<SmallVec<[Input; 2]>, Stop> {
        let inputs = self.function[op].operands.iter();
        let input = |value: &ValueId| {
            if let Some(number) = self.function.constant(*value) {
                return Ok(Input::Number(number));
            }
            let place = self.leaves.iter().position(|leaf| leaf == value);
            let place = place.map(Input::Variable);
            place.ok_or(Stop::NotRepeated("an input that is no variable"))
        };
        inputs.map(input).collect()
    }

    /// Whether the one operation that the expression is can be written with
    /// none.
    ///
    /// Nearly every expression the rule is asked about is a single operation,
    /// `x + 8` or `x & y`, and next to none of those is a variable or a number
    /// in disguise. The answer hangs only on the operation, the width and which
    /// input is what, so it is worked out from those and kept.
    fn needs_none(&mut self) -> Result<bool, Stop> {
        let (op, opcode) = made_by(self.function, self.asked.root)?;
        let single = (opcode, self.asked.size, self.inputs_of(op)?);
        if let Some(known) = self.kept.needs_none.get(&single) {
            return Ok(*known);
        }
        let mask = self.asked.mask;
        let known = form(&table_of(&single, mask)?, mask)?.cost < 1;
        self.kept.needs_none.insert(single, known);
        Ok(known)
    }

    /// The shortest sum that has the expression's values, where that is shorter
    /// than the expression.
    fn shorter(&mut self) -> Result<Option<Form>, Stop> {
        if self.leaves.is_empty() || self.leaves.len() > self.asked.most {
            return Ok(None);
        }
        if self.cost == 1 && !self.needs_none()? {
            return Ok(None);
        }
        // Nearly every expression is as short as it can be already. That is told
        // from the terms, before anything is built that would only be taken
        // apart again.
        let form = form(&self.table()?, self.asked.mask)?;
        Ok((form.cost < self.cost).then_some(form))
    }
}

/// What the variable at a place is where those are all ones, as `mask` says,
/// whose bits are set in `point`, and the others all zeros.
const fn all_ones_at(point: usize, place: usize, mask: Number) -> Number {
    if point >> place & 1 == 1 { mask } else { ZERO }
}

/// What a single operation comes to where every variable is all zeros or all
/// ones, in the order of [`Shape::table`]. `mask` is all ones of its width.
fn table_of(single: &Single, mask: Number) -> Result<Vec<Number>, Stop> {
    let (kind, _, inputs) = single;
    let places = inputs.iter().filter_map(|input| match input {
        Input::Variable(place) => Some(*place),
        Input::Number(_) => None,
    });
    let last = places.max();
    let last = last.ok_or(Stop::NotRepeated("a single operation of no variable"))?;
    let value_at = |point: usize| {
        let given = |input: &Input| match input {
            Input::Variable(place) => all_ones_at(point, *place, mask),
            Input::Number(number) => *number,
        };
        let second = inputs.get(1).map_or(ZERO, given);
        Ok(operate(*kind, [given(&inputs[0]), second])? & mask)
    };
    (0..1_usize << (last + 1)).map(value_at).collect()
}

/// What an operation makes of two numbers, to be taken under a mask as wide as
/// the expression.
fn operate(kind: Opcode, [first, second]: [Number; 2]) -> Result<Number, Stop> {
    Ok(match kind {
        IntAnd => first & second,
        IntOr => first | second,
        IntXor => first ^ second,
        IntNot => !first,
        IntAdd => first.wrapping_add(second),
        IntSub => first.wrapping_sub(second),
        IntMult => first.wrapping_mul(second),
        IntNegative => first.wrapping_neg(),
        // A shift by 512 or more leaves nothing.
        IntLeft => below(second, WIDEST).map_or(ZERO, |shift| first << shift as usize),
        _ => {
            return Err(Stop::NotRepeated(
                "an operation that expressions are not made of",
            ));
        }
    })
}

/// From an expression's values on all-zeros and all-ones inputs, its
/// coefficients.
///
/// `table[p]` is the value where the variables whose bits are set in `p` are
/// all ones. Entry `s` of the answer is the coefficient of the product of the
/// variables in `s`, and entry 0 is the constant.
fn coefficients(table: &[Number], mask: Number) -> Vec<Number> {
    // All ones is minus one, so each product counts once, negated.
    let mut found: Vec<Number> = table
        .iter()
        .map(|value| table[0].wrapping_sub(*value) & mask)
        .collect();
    let mut bit = 1;
    while bit < found.len() {
        for point in 0..found.len() {
            if point & bit != 0 {
                found[point] = found[point].wrapping_sub(found[point ^ bit]) & mask;
            }
        }
        bit <<= 1;
    }
    found[0] = table[0] & mask;
    found
}

/// A way of combining some variables, and its coefficients over their
/// products.
#[derive(Debug)]
struct Part {
    /// How the variables are joined: `IntAnd`, `IntOr` or `IntXor`.
    kind: Opcode,
    /// Which variables, by their places.
    chosen: Vec<usize>,
    /// The coefficient of each product of variables.
    coefficients: Vec<i64>,
    /// The last place where a coefficient is not zero.
    top: usize,
}

/// What joins two values into one.
type Join = fn(Number, Number) -> Number;

/// The three ways a part joins its variables.
const JOINS: [(Opcode, Join); 3] = [
    (IntAnd, |joined, value| joined & value),
    (IntOr, |joined, value| joined | value),
    (IntXor, |joined, value| joined ^ value),
];

/// What the answer may be built from: variables, and bitwise joins of two or
/// more.
fn parts(count: usize) -> Vec<Part> {
    let mask = low_ones(64);
    // The variables chosen: the fewest first, and those of one size in the
    // order of their places.
    let mut choices: Vec<Vec<usize>> = (1..1_usize << count)
        .map(|subset| {
            (0..count)
                .filter(|place| subset >> place & 1 == 1)
                .collect()
        })
        .collect();
    choices.sort_by_key(|chosen| (chosen.len(), chosen.clone()));
    let mut found = Vec::new();
    for chosen in choices {
        // One variable alone is joined by nothing, and is listed once.
        let joins = if chosen.len() > 1 {
            &JOINS[..]
        } else {
            &JOINS[..1]
        };
        for (kind, join) in joins {
            let table: Vec<Number> = (0..1_usize << count)
                .map(|point| {
                    let value = |place: &usize| if point >> place & 1 == 1 { mask } else { ZERO };
                    chosen[1..].iter().map(value).fold(value(&chosen[0]), join)
                })
                .collect();
            // A coefficient is read as a number of 64 bits with a sign.
            let coefficients: Vec<i64> = coefficients(&table, mask)
                .iter()
                .map(|found| found.as_limbs()[0] as i64)
                .collect();
            let top = coefficients
                .iter()
                .rposition(|found| *found != 0)
                .unwrap_or(0);
            found.push(Part {
                kind: *kind,
                chosen: chosen.clone(),
                coefficients,
                top,
            });
        }
    }
    found
}

/// The parts for one variable, for two, three and four.
static PARTS: LazyLock<[Vec<Part>; MOST]> =
    LazyLock::new(|| std::array::from_fn(|fewer| parts(fewer + 1)));

/// A number as one that may have a sign and has no widest.
fn big(number: Number) -> BigInt {
    BigInt::from_bytes_le(Sign::Plus, &number.to_le_bytes::<{ Number::BYTES }>())
}

/// A number under a mask, read as one with a sign.
fn signed(value: BigInt, mask: &BigInt) -> BigInt {
    if value > (mask >> 1_u32) {
        value - mask - 1_u32
    } else {
        value
    }
}

/// How many times a part is taken, as a number. It is no more than a mask
/// holds, so 512 bits hold it.
fn number_of(size: &BigUint) -> Result<Number, Stop> {
    Number::try_from_le_slice(&size.to_bytes_le())
        .ok_or(Stop::NotRepeated("a multiplier that 512 bits do not hold"))
}

/// A part of the answer and how many times it is taken.
struct Term {
    /// Whether the part is taken away.
    negative: bool,
    /// How many times it is taken, either way.
    times: Number,
    part: &'static Part,
}

impl Term {
    fn of(part: &'static Part, times: BigInt) -> Result<Self, Stop> {
        let (sign, size) = times.into_parts();
        Ok(Self {
            negative: sign == Sign::Minus,
            times: number_of(&size)?,
            part,
        })
    }
}

/// The coefficients that the terms found so far leave to take away.
struct Left {
    coefficients: Vec<BigInt>,
    /// All ones of the expression's width.
    mask: BigInt,
}

impl Left {
    /// All coefficients but the constant.
    fn of(vector: &[Number], mask: Number) -> Self {
        let mask = big(mask);
        let vector = vector.iter().map(|found| signed(big(*found), &mask));
        let mut coefficients: Vec<BigInt> = vector.collect();
        coefficients[0] = BigInt::ZERO;
        Self { coefficients, mask }
    }

    fn is_nothing(&self) -> bool {
        self.coefficients.iter().all(|have| *have == BigInt::ZERO)
    }

    /// How many times a part has to be taken away for the last coefficient it
    /// has to go. None where no whole number of times does it.
    fn times(&self, part: &Part) -> Option<BigInt> {
        let by = BigInt::from(part.coefficients[part.top]);
        let (times, rest) = self.coefficients[part.top].div_mod_floor(&by);
        (rest == BigInt::ZERO && times != BigInt::ZERO).then_some(times)
    }

    /// How many coefficients are left once a part is taken away so many times.
    fn after(&self, part: &Part, times: &BigInt) -> usize {
        let both = self.coefficients.iter().zip(&part.coefficients);
        both.filter(|(have, by)| **have != times * **by).count()
    }

    /// The part that leaves the fewest coefficients, and of those that leave as
    /// few, the first; and how many times it is taken.
    fn best(&self, parts: &'static [Part]) -> Option<(&'static Part, BigInt)> {
        let fitting = parts.iter();
        let fitting = fitting.filter_map(|part| Some((part, self.times(part)?)));
        fitting.min_by_key(|(part, times)| self.after(part, times))
    }

    /// Take a part away so many times.
    fn take(&mut self, part: &Part, times: &BigInt) {
        for (have, by) in self.coefficients.iter_mut().zip(&part.coefficients) {
            *have = signed((&*have - times * *by) & &self.mask, &self.mask);
        }
    }
}

/// How many variables a table is of: it has an entry for each choice of them.
const fn count_of<T>(table: &[T]) -> usize {
    table.len().ilog2() as usize
}

/// Parts and multipliers that add up to the coefficients in `vector`, but for
/// the constant.
fn shortest(vector: &[Number], mask: Number) -> Result<Vec<Term>, Stop> {
    let parts = count_of(vector)
        .checked_sub(1)
        .and_then(|fewer| PARTS.get(fewer))
        .ok_or(Stop::NotRepeated(
            "an expression of no variable, or of more than four",
        ))?;
    let mut left = Left::of(vector, mask);
    let mut terms = Vec::new();
    while !left.is_nothing() {
        // A single product always takes one coefficient away, so there is a best.
        let best = left.best(parts);
        let (part, times) =
            best.ok_or(Stop::NotRepeated("coefficients that no part takes away"))?;
        left.take(part, &times);
        terms.push(Term::of(part, times)?);
    }
    Ok(terms)
}

/// The shortest sum that has an expression's values.
struct Form {
    /// Its terms, the added ones first.
    terms: Vec<Term>,
    /// Its constant.
    constant: Number,
    /// Whether it is the negation of one term.
    negation: bool,
    /// How many operations it takes to write.
    cost: usize,
}

/// The shortest sum that has the values in `table`.
fn form(table: &[Number], mask: Number) -> Result<Form, Stop> {
    let vector = coefficients(table, mask);
    let mut terms = shortest(&vector, mask)?;
    let constant = vector[0];
    let negation = constant == mask
        && matches!(terms.as_slice(), [only] if only.negative && only.times == ONE);
    // Added parts first, so that the rest can be taken away from them.
    terms.sort_by_key(|term| term.negative);
    let cost = if negation {
        terms[0].part.chosen.len()
    } else {
        cost_of(&terms, constant)
    };
    Ok(Form {
        terms,
        constant,
        negation,
        cost,
    })
}

/// How many operations the sum of `terms` and the constant takes, constants
/// aside.
fn cost_of(terms: &[Term], constant: Number) -> usize {
    let Some(first) = terms.first() else {
        return 0;
    };
    // Joining some variables takes one operation fewer than there are of
    // them, and a multiplier other than one takes one more.
    let joins: usize = terms
        .iter()
        .map(|term| term.part.chosen.len() - 1 + usize::from(term.times != ONE))
        .sum();
    // Every term after the first is added or taken away. A first term that is
    // taken away is negated, and only when all are, since the added ones go
    // first.
    joins + terms.len() - 1 + usize::from(first.negative) + usize::from(!constant.is_zero())
}

fn linear_combination(b: &mut Builder<'_>, op: OpId) -> Answer {
    // Nothing is worked out of an expression wider than a number.
    let Some(mask) = mask(b.size) else {
        return Ok(None);
    };
    let asked = Asked {
        root: b.function.result(op),
        size: b.size,
        mask,
        most: b.variables.min(MOST),
    };
    let mut shape = b.kept.shapes.read(b.function, asked)?;
    let Some(form) = shape.shorter()? else {
        return Ok(None);
    };
    let (leaves, cost) = (shape.leaves, shape.cost);
    let answer = b.write_out(&leaves, &form);
    b.check_fewer(cost)?;
    Ok(Some(answer))
}

impl Builder<'_> {
    /// Make the sum that `form` says, of the variables in `leaves`.
    fn write_out(&mut self, leaves: &[ValueId], form: &Form) -> ValueId {
        if form.negation {
            let joined = self.join(leaves, form.terms[0].part);
            return self.op(IntNot, &[joined]);
        }
        let Some(total) = self.sum_of(leaves, &form.terms) else {
            return self.constant(form.constant);
        };
        if form.constant.is_zero() {
            return total;
        }
        let constant = self.constant(form.constant);
        self.op(IntAdd, &[total, constant])
    }

    /// The sum of the terms, when there are any.
    fn sum_of(&mut self, leaves: &[ValueId], terms: &[Term]) -> Option<ValueId> {
        let (first, others) = terms.split_first()?;
        let mut total = self.product(leaves, first);
        if first.negative {
            total = self.op(IntNegative, &[total]);
        }
        for term in others {
            let product = self.product(leaves, term);
            let kind = if term.negative { IntSub } else { IntAdd };
            total = self.op(kind, &[total, product]);
        }
        Some(total)
    }

    /// The part of a term, so many times as it is taken.
    fn product(&mut self, leaves: &[ValueId], term: &Term) -> ValueId {
        let joined = self.join(leaves, term.part);
        if term.times == ONE {
            return joined;
        }
        let times = self.constant(term.times);
        self.op(IntMult, &[joined, times])
    }

    /// The variables of a part, joined its way.
    fn join(&mut self, leaves: &[ValueId], part: &Part) -> ValueId {
        let mut joined = leaves[part.chosen[0]];
        for place in &part.chosen[1..] {
            joined = self.op(part.kind, &[joined, leaves[*place]]);
        }
        joined
    }

    /// Fail unless what was made takes fewer operations than the `cost` of what
    /// it replaces. It was found to beforehand; one that does not would be
    /// replaced again for ever.
    fn check_fewer(&self, cost: usize) -> Result<(), Stop> {
        let made = self.made.iter();
        let operations = made.filter(|made| self.function[**made].kind.opcode().is_some());
        if operations.count() < cost {
            return Ok(());
        }
        Err(Stop::NotRepeated(
            "an answer no shorter than what it replaces",
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::{Build, text};
    use crate::rewrite::{Apply, run_rules};
    use ouro_core::Opcode::{Copy, IntEqual, IntRight};

    /// Run the rule alone over a function, for expressions of up to so many
    /// variables.
    fn settle(function: &mut Function, variables: usize) -> Result<bool, Stop> {
        let mut apply = Apply::new(&[Group::Mba { variables }]);
        run_rules(function, &mut apply)
    }

    fn number(value: u64) -> Number {
        Number::from(value)
    }

    /// An expression four bytes wide, of up to three variables.
    fn asked(root: ValueId) -> Asked {
        Asked {
            root,
            size: 4,
            mask: low_ones(32),
            most: 3,
        }
    }

    #[test]
    fn the_rule_is_asked_of_bitwise_and_arithmetic_computations() {
        for kind in [
            IntAnd,
            IntOr,
            IntXor,
            IntNot,
            IntAdd,
            IntSub,
            IntMult,
            IntNegative,
            IntLeft,
        ] {
            assert_eq!(of(kind).len(), 1);
        }
        for kind in [IntEqual, IntRight, Copy] {
            assert!(of(kind).is_empty());
        }
    }

    #[test]
    fn the_parts_are_the_variables_and_their_joins_the_fewest_first() {
        let counts: Vec<usize> = PARTS.iter().map(Vec::len).collect();
        assert_eq!(counts, [1, 5, 15, 37]);
        let two: Vec<_> = PARTS[1]
            .iter()
            .map(|part| {
                (
                    part.kind,
                    part.chosen.as_slice(),
                    part.coefficients.as_slice(),
                )
            })
            .collect();
        assert_eq!(
            two,
            [
                (IntAnd, &[0][..], &[0, 1, 0, 0][..]),
                (IntAnd, &[1][..], &[0, 0, 1, 0][..]),
                (IntAnd, &[0, 1][..], &[0, 0, 0, 1][..]),
                (IntOr, &[0, 1][..], &[0, 1, 1, -1][..]),
                (IntXor, &[0, 1][..], &[0, 1, 1, -2][..]),
            ]
        );
        // Of three variables, the pairs come in the order of their places.
        let pairs: Vec<_> = PARTS[2]
            .iter()
            .filter(|part| part.kind == IntOr && part.chosen.len() == 2)
            .map(|part| part.chosen.as_slice())
            .collect();
        assert_eq!(pairs, [[0, 1], [0, 2], [1, 2]]);
        for part in PARTS.iter().flatten() {
            assert_ne!(part.coefficients[part.top], 0, "{part:?}");
            assert!(
                part.coefficients[part.top + 1..]
                    .iter()
                    .all(|found| *found == 0)
            );
        }
    }

    #[test]
    fn coefficients_are_read_off_the_values_at_all_zeros_and_all_ones() {
        // x + y of one byte: nothing, x, y, and both, which wraps.
        let table = [number(0), number(0xff), number(0xff), number(0xfe)];
        assert_eq!(
            coefficients(&table, number(0xff)),
            [number(0), number(1), number(1), number(0)]
        );
        // x ^ y is x + y - 2 * (x & y).
        let table = [number(0), number(0xff), number(0xff), number(0)];
        assert_eq!(
            coefficients(&table, number(0xff)),
            [number(0), number(1), number(1), number(0xfe)]
        );
        // The bits of x turned over are -x - 1.
        let table = [number(0xff), number(0)];
        assert_eq!(coefficients(&table, number(0xff)), [number(0xff); 2]);
        // x | y is x + y - (x & y), and 7 more is a constant of 7.
        let table = [number(7), number(6), number(6), number(6)];
        assert_eq!(
            coefficients(&table, number(0xff)),
            [number(7), number(1), number(1), number(0xff)]
        );
    }

    #[test]
    fn the_shortest_sum_takes_the_part_that_leaves_the_fewest_coefficients() {
        let mask = number(0xff);
        let terms = |vector: [u64; 4]| -> Vec<(bool, Number, Opcode, Vec<usize>)> {
            shortest(&vector.map(number), mask)
                .unwrap()
                .iter()
                .map(|term| {
                    (
                        term.negative,
                        term.times,
                        term.part.kind,
                        term.part.chosen.clone(),
                    )
                })
                .collect()
        };
        // x + y - 2 * (x & y) is x ^ y, in one part.
        assert_eq!(terms([0, 1, 1, 0xfe]), [(false, ONE, IntXor, vec![0, 1])]);
        // Of parts that leave as few, the first: x before y.
        assert_eq!(
            terms([0, 1, 2, 0]),
            [
                (false, ONE, IntAnd, vec![0]),
                (false, number(2), IntAnd, vec![1])
            ]
        );
        // A coefficient above half the mask is one below zero.
        assert_eq!(
            terms([0, 0, 0, 0xfd]),
            [(true, number(3), IntAnd, vec![0, 1])]
        );
        // The constant is no part's to take away.
        assert!(terms([9, 0, 0, 0]).is_empty());
        assert!(shortest(&[ZERO; 32], mask).is_err());
        assert!(shortest(&[ZERO], mask).is_err());
    }

    #[test]
    fn a_sum_costs_its_joins_its_multipliers_and_what_adds_them_up() {
        let cost = |table: [u64; 4]| {
            let form = form(&table.map(number), number(0xff)).unwrap();
            (form.cost, form.negation)
        };
        // Nothing, and a constant alone, take no operation.
        assert_eq!(cost([0, 0, 0, 0]), (0, false));
        assert_eq!(cost([5, 5, 5, 5]), (0, false));
        // x, then x + y, then x + y + 1.
        assert_eq!(cost([0, 0xff, 0, 0xff]), (0, false));
        assert_eq!(cost([0, 0xff, 0xff, 0xfe]), (1, false));
        assert_eq!(cost([1, 0, 0, 0xff]), (2, false));
        // -x is one operation, and so is ~x, which is -x - 1.
        assert_eq!(cost([0, 1, 0, 1]), (1, false));
        assert_eq!(cost([0xff, 0, 0xff, 0]), (1, true));
        // ~(x | y) is the join and the negation.
        assert_eq!(cost([0xff, 0, 0, 0]), (2, true));
        // y - x: the added one goes first, so nothing is negated.
        assert_eq!(cost([0, 1, 0xff, 0]), (1, false));
    }

    #[test]
    fn an_operation_goes_round_at_the_width_of_a_number() {
        let (three, five) = (number(3), number(5));
        assert_eq!(operate(IntSub, [three, five]), Ok(Number::MAX - ONE));
        assert_eq!(operate(IntNegative, [ONE, five]), Ok(Number::MAX));
        assert_eq!(operate(IntNot, [ZERO, five]), Ok(Number::MAX));
        assert_eq!(
            operate(IntMult, [Number::MAX, three]),
            Ok(Number::MAX - number(2))
        );
        assert_eq!(operate(IntLeft, [three, number(4)]), Ok(number(48)));
        assert_eq!(operate(IntLeft, [three, number(511)]), Ok(ONE << 511));
        // Shifted out of every bit there is.
        assert_eq!(operate(IntLeft, [three, number(512)]), Ok(ZERO));
        assert_eq!(operate(IntLeft, [three, number(1024)]), Ok(ZERO));
        assert_eq!(operate(IntLeft, [three, ONE << 64]), Ok(ZERO));
        assert!(operate(IntRight, [three, five]).is_err());
    }

    #[test]
    fn a_sum_hidden_in_bitwise_operations_is_written_as_the_sum() {
        // (x ^ y) + 2 * (x & y) is x + y.
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let two = build.constant(entry, 2, 0);
        let either = build.op(entry, IntXor, &[x, y], 0);
        let both = build.op(entry, IntAnd, &[x, y], 0);
        let twice = build.op(entry, IntMult, &[both, two], 0);
        let sum = build.op(entry, IntAdd, &[either, twice], 0);
        build.other(entry, &[sum], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function, 3), Ok(true));
        // What the sum was made of is dead, and no rule takes the dead away.
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1): v2 = const 2; v3 = INT_XOR(v0, v1); v4 = INT_AND(v0, v1); \
                 v5 = INT_MULT(v4, v2); v7 = INT_ADD(v0, v1); other0(v7)"
            ]
        );
        assert_eq!(settle(&mut function, 3), Ok(false));
    }

    #[test]
    fn multipliers_and_the_constant_are_made_before_what_reads_them() {
        // ((x + y) + y + 2) + 3 is x + 2 * y + 5, one operation shorter.
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let mut sum = build.op(entry, IntAdd, &[x, y], 0);
        sum = build.op(entry, IntAdd, &[sum, y], 0);
        for more in [2, 3] {
            let more = build.constant(entry, more, 0);
            sum = build.op(entry, IntAdd, &[sum, more], 0);
        }
        build.other(entry, &[sum], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function, 3), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1): v2 = INT_ADD(v0, v1); v3 = INT_ADD(v2, v1); v4 = const 2; \
                 v5 = INT_ADD(v3, v4); v6 = const 3; v8 = const 2; v9 = INT_MULT(v1, v8); \
                 v10 = INT_ADD(v0, v9); v11 = const 5; v12 = INT_ADD(v10, v11); other0(v12)"
            ]
        );
    }

    #[test]
    fn minus_x_minus_one_is_not_x_at_any_width() {
        for width in [8, 32, 512] {
            let mut build = Build::new(&[width]);
            let entry = build.block(&[0]);
            let x = build.argument(entry, 0);
            let minus = build.op(entry, IntNegative, &[x], 0);
            let one = build.constant(entry, 1, 0);
            let less = build.op(entry, IntSub, &[minus, one], 0);
            build.other(entry, &[less], &[]);
            let mut function = build.done();

            assert_eq!(settle(&mut function, 3), Ok(true), "{width}");
            assert_eq!(
                text(&function),
                ["^0(v0): v1 = INT_2COMP(v0); v2 = const 1; v4 = INT_NEGATE(v0); other0(v4)"],
                "{width}"
            );
        }
    }

    #[test]
    fn a_single_operation_is_rewritten_only_when_it_is_no_operation_at_all() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let nothing = build.op(entry, IntXor, &[x, x], 0);
        let itself = build.op(entry, IntAnd, &[x, x], 0);
        let both = build.op(entry, IntAnd, &[x, y], 0);
        let eight = build.constant(entry, 8, 0);
        let above = build.op(entry, IntAdd, &[x, eight], 0);
        build.other(entry, &[nothing, itself, both, above], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function, 3), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1): v7 = const 0; v4 = INT_AND(v0, v1); v5 = const 8; \
                 v6 = INT_ADD(v0, v5); other0(v7, v0, v4, v6)"
            ]
        );
    }

    /// Single operations of a variable, with itself, with another and with some
    /// numbers.
    fn singles() -> (Function, Vec<ValueId>) {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let mut seconds = vec![x, y];
        seconds.extend([0, 1, 8, 0xffff_ffff].map(|number| build.constant(entry, number, 0)));
        let mut singles = vec![
            build.op(entry, IntNot, &[x], 0),
            build.op(entry, IntNegative, &[x], 0),
        ];
        for opcode in [IntAdd, IntSub, IntMult, IntAnd, IntOr, IntXor, IntLeft] {
            singles.extend(
                seconds
                    .iter()
                    .map(|second| build.op(entry, opcode, &[x, *second], 0)),
            );
        }
        build.other(entry, &singles, &[]);
        (build.done(), singles)
    }

    /// Whether a single operation is worth another form, told from its kind and
    /// its inputs and told from its table. None of what is a variable itself: a
    /// product of two variables, or a shift by one.
    fn told_both_ways(function: &Function, single: ValueId) -> Option<[bool; 2]> {
        let mut kept = Kept::default();
        let mut shape = kept.read(function, asked(single)).unwrap();
        if shape.cost == 0 {
            return None;
        }
        let table = shape.table().unwrap();
        let by_table = form(&table, low_ones(32)).unwrap().cost < shape.cost;
        Some([shape.needs_none().unwrap(), by_table])
    }

    /// A single operation is told from its kind and its inputs, and an
    /// expression from its table. Both say the same of one operation.
    #[test]
    fn a_single_operation_is_told_as_an_expression_is() {
        let (function, singles) = singles();
        let mut nothing_at_all = 0;
        for single in singles {
            if let Some([by_kind, by_table]) = told_both_ways(&function, single) {
                assert_eq!(by_kind, by_table, "{:?}", made_by(&function, single));
                nothing_at_all += usize::from(by_kind);
            }
        }
        // `x & x`, `x | 0` and more like them are `x`, and `x ^ x` is nothing.
        assert!(nothing_at_all > 8, "{nothing_at_all}");
    }

    #[test]
    fn an_expression_of_more_variables_than_asked_for_is_left_alone() {
        let hidden_sum = || {
            let mut build = Build::new(&[32]);
            let entry = build.block(&[0, 0]);
            let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
            let two = build.constant(entry, 2, 0);
            let either = build.op(entry, IntXor, &[x, y], 0);
            let both = build.op(entry, IntAnd, &[x, y], 0);
            let twice = build.op(entry, IntMult, &[both, two], 0);
            let sum = build.op(entry, IntAdd, &[either, twice], 0);
            build.other(entry, &[sum], &[]);
            build.done()
        };
        for variables in [0, 1] {
            assert_eq!(
                settle(&mut hidden_sum(), variables),
                Ok(false),
                "{variables}"
            );
        }
        // Two is enough, and more than four is four.
        for variables in [2, 4, 1 << 40] {
            assert_eq!(
                settle(&mut hidden_sum(), variables),
                Ok(true),
                "{variables}"
            );
        }
    }

    #[test]
    fn what_a_value_is_hangs_on_its_width_and_its_inputs() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 0, 1]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let narrow = build.argument(entry, 2);
        let all = build.constant(entry, 0xffff_ffff, 0);
        let some = build.constant(entry, 0xff, 0);
        let flipped = build.op(entry, IntXor, &[x, all], 0);
        let masked = build.op(entry, IntAnd, &[x, some], 0);
        let sum = build.op(entry, IntAdd, &[x, y], 0);
        let over = build.op(entry, IntOr, &[sum, y], 0);
        let not = build.op(entry, IntNot, &[sum], 0);
        let product = build.op(entry, IntMult, &[x, y], 0);
        let scaled = build.op(entry, IntMult, &[x, some], 0);
        let shifted = build.op(entry, IntLeft, &[x, some], 0);
        let shifted_by = build.op(entry, IntLeft, &[x, y], 0);
        let small = build.op(entry, IntAdd, &[narrow, narrow], 1);
        let equal = build.op(entry, IntEqual, &[x, y], 0);
        build.other(entry, &[], &[]);
        let function = build.done();

        let mut kept = Kept::default();
        let mut shape = kept.read(&function, asked(x)).unwrap();
        let mut what = |value| shape.kind(value, 0).unwrap();
        assert_eq!(what(x), What::Leaf);
        assert_eq!(what(all), What::Const);
        // A number is bitwise as all ones, and as anything else it is not.
        assert_eq!(what(flipped), What::Bits);
        assert_eq!(what(masked), What::Leaf);
        assert_eq!(what(sum), What::Linear);
        // Bitwise over a sum is a variable, but for the one that is linear itself.
        assert_eq!(what(over), What::Leaf);
        assert_eq!(what(not), What::Linear);
        // A product and a shift are linear by a number, and by nothing else.
        assert_eq!(what(product), What::Leaf);
        assert_eq!(what(scaled), What::Linear);
        assert_eq!(what(shifted), What::Linear);
        assert_eq!(what(shifted_by), What::Leaf);
        // Of another width, and of a kind the expressions are not made of.
        assert_eq!(what(small), What::Leaf);
        assert_eq!(what(equal), What::Leaf);
    }

    #[test]
    fn a_computation_without_its_inputs_is_a_variable() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let shifted = build.op(entry, IntLeft, &[x], 0);
        let added = build.op(entry, IntAdd, &[x, x, x], 0);
        build.other(entry, &[shifted, added], &[]);
        assert_eq!(settle(&mut build.done(), 3), Ok(false));
    }

    /// So many values added up, each to the sum of those before it.
    fn chain(values: usize) -> Function {
        let mut build = Build::new(&[32]);
        let entry = build.block(&vec![0; values]);
        let mut sum = build.argument(entry, 0);
        for place in 1..values {
            let next = build.argument(entry, place);
            sum = build.op(entry, IntAdd, &[sum, next], 0);
        }
        build.other(entry, &[sum], &[]);
        build.done()
    }

    #[test]
    fn a_long_sum_of_different_values_is_given_up() {
        for values in [3, DEEPEST + 1, DEEPEST + 2, 20 * DEEPEST] {
            assert_eq!(settle(&mut chain(values), 3), Ok(false), "{values}");
        }
    }

    /// One added to x so many times: x and every sum.
    fn ones_added(times: usize) -> (Function, Vec<ValueId>) {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let one = build.constant(entry, 1, 0);
        let mut sums = vec![build.argument(entry, 0)];
        for place in 0..times {
            sums.push(build.op(entry, IntAdd, &[sums[place], one], 0));
        }
        build.other(entry, &[], &[]);
        (build.done(), sums)
    }

    #[test]
    fn what_is_nested_too_deep_is_taken_for_a_variable() {
        let (function, sums) = ones_added(DEEPEST + 5);
        let mut kept = Kept::default();
        // Read from the last, and then again when what each sum is was found
        // from the first on, as the rules ask it.
        for _ in 0..2 {
            let shape = kept.read(&function, asked(sums[DEEPEST + 5])).unwrap();
            assert_eq!(
                (shape.leaves.as_slice(), shape.cost),
                (&sums[5..6], DEEPEST)
            );
            let table = [DEEPEST, DEEPEST - 1].map(|found| number(found as u64));
            assert_eq!(shape.table().unwrap(), table);
            kept.clear();
            for sum in &sums {
                kept.read(&function, asked(*sum)).unwrap();
            }
        }
    }

    #[test]
    fn an_expression_of_any_length_is_read() {
        let (function, sums) = ones_added(100_000);
        let mut kept = Kept::default();
        let shape = kept.read(&function, asked(sums[100_000])).unwrap();
        assert_eq!(shape.cost, DEEPEST);
    }

    #[test]
    fn what_is_kept_is_forgotten_when_a_rule_changes_the_function() {
        // The last block is listed before the one that makes what it reads.
        // So `masked` is read while it masks a sum, which makes it a variable
        // of `joined`. Then the sum turns out to be x, and `masked` is bitwise
        // over x and q: x | (x & q), which is x.
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0, 0]);
        let late = build.block(&[]);
        let early = build.block(&[]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let q = build.argument(entry, 2);
        build.branch(entry, early, &[]);
        let sum = build.op(early, IntAdd, &[x, y], 0);
        let back = build.op(early, IntSub, &[sum, y], 0);
        build.branch(early, late, &[]);
        let masked = build.op(late, IntAnd, &[back, q], 0);
        let joined = build.op(late, IntOr, &[masked, x], 0);
        build.other(late, &[joined], &[]);
        let mut function = build.done();

        assert_eq!(settle(&mut function, 3), Ok(true));
        let late = &text(&function)[1];
        assert!(late.ends_with("other0(v0)"), "{late}");
    }
}
