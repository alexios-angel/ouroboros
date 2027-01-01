//! What a function does when it is run with made-up numbers.
//!
//! The rules can leave one thing in two forms: a part of a sum, or a sum of parts. Two
//! functions are the same if they call, write, jump by and give back the same numbers,
//! whatever their operations look like.

use std::hash::{DefaultHasher, Hash, Hasher};

use rustc_hash::FxHashMap;

use crate::function::{BlockId, Function, OpId, ValueId};
use crate::kinds::{Cf, Does, Kind, Pcode};
use ouro_core::evaluate;
use ouro_core::number::{Number, ZERO};

/// Something that others see of a run: what is done, where, and with which numbers.
pub(crate) type Deed = (Kind, Option<u64>, Vec<Number>);

/// A run is left after so many deeds, or so many blocks.
const DEEDS: usize = 60;
const BLOCKS: usize = 600;

/// The first thing that two functions do differently in a run with the same numbers.
pub(crate) fn difference(functions: [&Function; 2], seed: u64) -> Option<(Deed, Deed)> {
    let [one, other] = functions.map(|function| deeds(function, seed).into_iter());
    one.zip(other).find(|(one, other)| one != other)
}

/// The first things a function does.
fn deeds(function: &Function, seed: u64) -> Vec<Deed> {
    let mut next = function.entry();
    let given = next.into_iter().flat_map(|first| &function[first].args);
    let numbers = given.map(|value| {
        let size = function.size_of(*value).unwrap();
        (*value, number(size, |at| any((seed, value.0, at))))
    });
    let mut run = Run {
        function,
        seed,
        numbers: numbers.collect(),
        deeds: Vec::new(),
    };
    for _ in 0..BLOCKS {
        let Some(block) = next.filter(|_| run.deeds.len() < DEEDS) else {
            break;
        };
        next = run.block(block);
    }
    run.deeds
}

/// A run of a function.
struct Run<'a> {
    function: &'a Function,
    /// Tells the made-up numbers of this run from those of another.
    seed: u64,
    numbers: FxHashMap<ValueId, Number>,
    deeds: Vec<Deed>,
}

impl Run<'_> {
    /// Run a block. Gives the one to go on with.
    fn block(&mut self, block: BlockId) -> Option<BlockId> {
        let function = self.function;
        function.ops_of(block).for_each(|op| self.op(op));
        let end = function[block].last_op?;
        let (given, ways) = (self.given(end), &function[end].successors);
        let way = match function[end].kind {
            Kind::Cf(Cf::CondBranch { .. }) => usize::from(given[0] == ZERO),
            _ => (hashed(&given) as usize).checked_rem(ways.len())?,
        };
        if let Some(spans) = function.spans(end) {
            let handed = given.into_iter().skip(spans[way].0);
            let taken = function[ways[way]].args.iter().copied();
            self.numbers.extend(taken.zip(handed));
        }
        Some(ways[way])
    }

    /// The numbers an operation reads.
    fn given(&self, op: OpId) -> Vec<Number> {
        let operands = self.function[op].operands.iter();
        operands.map(|value| self.numbers[value]).collect()
    }

    /// Run an operation. Which way a block goes, and what is only read from memory,
    /// is seen by what comes of it.
    fn op(&mut self, op: OpId) {
        let (function, given) = (self.function, self.given(op));
        let held = &function[op];
        let is_seen = held.kind.does() != Does::Computes && held.kind != Pcode::Load;
        if is_seen && !matches!(held.kind, Kind::Cf(_)) {
            let deed = (held.kind.clone(), held.at, given.clone());
            self.deeds.push(deed);
        }
        for result in function.results(op) {
            let made = self.makes(op, result, &given);
            self.numbers.insert(result, made);
        }
    }

    /// The number that an operation makes of those it is given.
    fn makes(&self, op: OpId, result: ValueId, given: &[Number]) -> Number {
        let held = &self.function[op];
        let size = |value: ValueId| self.function.size_of(value).unwrap();
        let bytes = |byte: &dyn Fn(u64) -> u64| number(size(result), byte);
        match &held.kind {
            Kind::Pcode(Pcode::Const { value }) => *value,
            Kind::Pcode(Pcode::Bool) => Number::from(given[0] != ZERO),
            // Any part of what nobody knows is what nobody knows.
            Kind::Pcode(Pcode::Undef) => bytes(&|_| 0x5A),
            Kind::Pcode(Pcode::Input { varnode }) => {
                bytes(&|at| any((self.seed, varnode.space, varnode.offset + at)))
            }
            kind => {
                let sizes: Vec<u32> = held.operands.iter().map(|value| size(*value)).collect();
                let known = kind.opcode();
                let known = known.and_then(|known| evaluate(known, given, &sizes, size(result)));
                let made = (
                    self.seed,
                    kind,
                    given,
                    self.deeds.len(),
                    result.0 - held.first_result.0,
                );
                known.unwrap_or_else(|| bytes(&|at| any((&made, at))))
            }
        }
    }
}

/// The number that has these bytes, the lowest at 0.
fn number(size: u32, byte: impl Fn(u64) -> u64) -> Number {
    let bytes = (0..u64::from(size)).rev().map(byte);
    bytes.fold(ZERO, |number, byte| (number << 8) | Number::from(byte))
}

/// A made-up byte that goes with something. Every other one is zero, as a flag is.
fn any(what: impl Hash) -> u64 {
    let made = hashed(what);
    if made.is_multiple_of(2) {
        0
    } else {
        made >> 56
    }
}

fn hashed(what: impl Hash) -> u64 {
    let mut hasher = DefaultHasher::new();
    what.hash(&mut hasher);
    hasher.finish()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::Build;
    use ouro_core::Opcode::{IntAdd, SubPiece};

    /// Gives back the second byte of an argument plus a number: of all of the sum, or of
    /// a sum of the low halves.
    fn second_byte(number: u64, of_all: bool) -> Function {
        let mut build = Build::new(&[64, 32, 8]);
        let entry = build.block(&[]);
        let next = build.block(&[0]);
        let given = build.op(entry, Pcode::Undef, &[], 0);
        build.branch(entry, next, &[given]);
        let [none, one] = [0, 1].map(|skipped| build.constant(next, skipped, 1));
        let mut value = build.argument(next, 0);
        let ty = usize::from(!of_all);
        if !of_all {
            value = build.op(next, SubPiece, &[value, none], ty);
        }
        let sum = [value, build.constant(next, number, ty)];
        let sum = build.op(next, IntAdd, &sum, ty);
        let byte = build.op(next, SubPiece, &[sum, one], 2);
        build.other(next, &[byte], &[]);
        build.done()
    }

    #[test]
    fn two_forms_of_a_number_are_the_same_and_two_numbers_are_not() {
        let whole = second_byte(0x1234, true);
        assert_eq!(difference([&whole, &second_byte(0x1234, false)], 0), None);
        let found = difference([&whole, &second_byte(0x1334, false)], 0);
        let (one, other) = found.unwrap();
        assert_eq!(
            (one.2, other.2),
            (vec![Number::from(0x6C)], vec![Number::from(0x6D)])
        );
    }
}
