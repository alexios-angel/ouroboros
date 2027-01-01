//! Whether a function may have a value that is one number, or a branch that goes one way.
//!
//! [`propagate_constants`](super::propagate_constants) asks all operations of a function for
//! that, and finds something in one function of 30 of Chromium, of 90 of z3. Once the rules are
//! at rest, no computation is of constants alone. So the first value that is one number has that
//! from a branch that hands on a constant. Here only the arguments are followed that are handed
//! one somewhere, and what is worked out from them and constants. All else is no number.

use std::collections::hash_map::Entry;
use std::mem::replace;

use rustc_hash::FxHashMap;

use super::{Seen, comes_of, ways_from};
use crate::Stop;
use crate::function::{BlockId, Function, OpId, Use, ValueId};
use crate::kinds::{Cf, Kind, Pcode};
use crate::rewrite::not_asked_yet;
use ouro_core::number::{Number, ONE, ZERO};

/// Whether [`propagate_constants`](super::propagate_constants) may find something. The rules
/// of `simplify` were at rest, and since then only folds changed something.
pub(crate) fn may_be_a_number(function: &Function) -> Result<bool, Stop> {
    let is_number = |value: &ValueId| number_of(function, *value).is_some();
    let mut new = not_asked_yet(function);
    if new.any(|op| function[op].operands.iter().all(is_number)) {
        return Ok(true);
    }
    let (Some(handed), Some(entry)) = (handed_numbers(function), function.entry()) else {
        return Ok(true);
    };
    if handed.is_empty() {
        return Ok(false);
    }
    let seen = Followed::of(function, entry, handed)?.seen;
    Ok(seen.values().any(|seen| matches!(seen, Seen::One(_))))
}

/// The number that is written for a value: itself, or the one that it is the flag of.
fn number_of(function: &Function, value: ValueId) -> Option<Number> {
    let made = &function[function.maker(value)?];
    match made.kind {
        Kind::Pcode(Pcode::Const { value }) => Some(value),
        Kind::Pcode(Pcode::Bool) => {
            let number = function.constant(*made.operands.first()?)?;
            Some(if number == ZERO { ZERO } else { ONE })
        }
        _ => None,
    }
}

/// What a branch goes by, if it is one that a number would have go one way.
fn goes_by(function: &Function, branch: OpId) -> Option<ValueId> {
    let held = &function[branch];
    let is_told = matches!(
        held.kind,
        Kind::Cf(Cf::CondBranch { .. } | Cf::Switch { .. })
    );
    held.operands.first().copied().filter(|_| is_told)
}

/// The arguments that some branch hands a number. None if a branch goes by one.
fn handed_numbers(function: &Function) -> Option<Vec<ValueId>> {
    let is_number = |value: ValueId| number_of(function, value).is_some();
    let mut found = Vec::new();
    let blocks = function.blocks_in_order();
    for end in blocks.filter_map(|block| function[block].last_op) {
        if goes_by(function, end).is_some_and(is_number) {
            return None;
        }
        for (block, handed) in function.ways_out(end) {
            let both = function[block].args.iter().zip(handed.unwrap_or_default());
            let numbers = both.filter(|(_, value)| is_number(**value));
            found.extend(numbers.map(|(argument, _)| *argument));
        }
    }
    Some(found)
}

/// What may be one number in a function, and what is known of it.
struct Followed<'a> {
    function: &'a Function,
    /// What is known of each value that may be one.
    seen: FxHashMap<ValueId, Seen>,
    /// Whether a block can run, by the block's number.
    runs: Vec<bool>,
    /// What has to be asked: branches that can run, and what reads these values.
    waiting: Vec<OpId>,
}

impl<'a> Followed<'a> {
    /// All that may be a number because these values are.
    fn of(function: &'a Function, entry: BlockId, handed: Vec<ValueId>) -> Result<Self, Stop> {
        // Nobody knows what the first block is entered with.
        let unknown = function[entry].args.iter();
        let mut found = Self {
            function,
            seen: unknown.map(|value| (*value, Seen::Many)).collect(),
            runs: vec![false; function.blocks.len()],
            waiting: Vec::new(),
        };
        found.follow(handed);
        found.enter(entry);
        while let Some(op) = found.waiting.pop() {
            found.ask(op)?;
        }
        Ok(found)
    }

    /// Nothing is known yet of these values, and of what follows from them.
    fn follow(&mut self, mut new: Vec<ValueId>) {
        while let Some(value) = new.pop() {
            if let Entry::Vacant(free) = self.seen.entry(value) {
                free.insert(Seen::Nothing);
                let readers = self.function.readers(value);
                new.extend(readers.filter_map(|reader| self.follows(reader)));
            }
        }
    }

    /// What may be a number because one of these values is, which `reader` reads: what it is
    /// handed on as, or what is worked out from nothing but such values and numbers.
    fn follows(&self, reader: Use) -> Option<ValueId> {
        let function = self.function;
        let held = &function[reader.op];
        let is_computed = matches!(held.kind, Kind::Compute(_) | Kind::Pcode(Pcode::Bool));
        if !is_computed {
            return function.handed_on_as(reader);
        }
        let mut reads = held.operands.iter();
        let is_it = reads.all(|value| self.known(*value) != Seen::Many);
        is_it.then(|| function.result(reader.op))
    }

    fn known(&self, value: ValueId) -> Seen {
        let written = || number_of(self.function, value).map_or(Seen::Many, Seen::One);
        self.seen.get(&value).copied().unwrap_or_else(written)
    }

    /// Something leads to a block.
    fn enter(&mut self, block: BlockId) {
        if !replace(&mut self.runs[block.index()], true) {
            self.waiting.extend(self.function[block].last_op);
        }
    }

    /// Take in what a value is given. What is given to one that is not followed says nothing.
    fn learn(&mut self, value: ValueId, given: Seen) {
        let seen = self.seen.get_mut(&value);
        if seen.is_some_and(|seen| seen.join(given)) {
            let (function, runs) = (self.function, &self.runs);
            let can_run = |block: BlockId| runs[block.index()];
            let readers = function.readers(value).map(|reader| reader.op);
            let asked = readers.filter(|op| {
                let held = &function[*op];
                held.successors.is_empty() || held.block.is_some_and(can_run)
            });
            self.waiting.extend(asked);
        }
    }

    /// What an operation makes, or where it leads and what it hands on, once something is known
    /// of all that it reads. Two ways to one block are both taken, or none is.
    fn ask(&mut self, op: OpId) -> Result<(), Stop> {
        let function = self.function;
        let made = comes_of(function, op, |value| self.known(value))?;
        if made == Seen::Nothing {
            return Ok(());
        }
        for result in function.results(op) {
            self.learn(result, made);
        }
        let ways = ways_from(function, op, |value| self.known(value))?;
        for (block, handed) in function.ways_out(op) {
            if ways.len() != 1 || ways[0] == block {
                self.enter(block);
                self.take_over(handed, &function[block].args);
            }
        }
        Ok(())
    }

    /// Take in what a way hands the block that has these arguments.
    fn take_over(&mut self, handed: Option<&[ValueId]>, arguments: &[ValueId]) {
        for (index, argument) in arguments.iter().enumerate() {
            let value = handed.and_then(|handed| handed.get(index));
            self.learn(
                *argument,
                value.map_or(Seen::Many, |value| self.known(*value)),
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use ouro_core::Opcode::{IntAdd, IntLess};
    use proptest::prelude::*;
    use proptest::sample::Index;
    use proptest::test_runner::TestRunner;

    use super::*;
    use crate::Group;
    use crate::constants::propagate_constants;
    use crate::function::testing::Build;
    use crate::make::constant_of;
    use crate::rewrite::Apply;
    use crate::simplify::simplify;
    use crate::testing::made_up::{Chances, chances, made_up};

    /// The types of the loops: a number and a flag.
    const WIDTHS: &[i32] = &[32, 1];
    const WORD: usize = 0;
    const FLAG: usize = 1;

    /// Whether a number may be in a loop that is entered with 0. `turn` gives what its next
    /// turn is entered with, by what this one was, and what says whether there is one.
    fn is_told(turn: impl Fn(&mut Build, BlockId, [ValueId; 2]) -> [ValueId; 2]) -> bool {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let (around, after) = (build.block(&[WORD]), build.block(&[]));
        let x = build.argument(entry, 0);
        let zero = build.constant(entry, 0, WORD);
        build.branch(entry, around, &[zero]);
        let count = build.argument(around, 0);
        let [next, by] = turn(&mut build, around, [count, x]);
        let flag = build.op(around, Pcode::Bool, &[by], FLAG);
        build.split(around, flag, (around, &[next]), (after, &[]));
        build.other(after, &[], &[]);
        may_be_a_number(&build.done()).unwrap()
    }

    #[test]
    fn what_a_loop_counts_is_no_number() {
        let next = |build: &mut Build, block, count| {
            let one = build.constant(block, 1, WORD);
            build.op(block, IntAdd, &[count, one], WORD)
        };
        // It goes on by what nobody knows, and then by what it counts.
        assert!(!is_told(|build, block, [count, x]| [
            next(build, block, count),
            x
        ]));
        assert!(!is_told(|build, block, [count, _]| {
            let most = build.constant(block, 10, WORD);
            [
                next(build, block, count),
                build.op(block, IntLess, &[count, most], WORD),
            ]
        }));
        // There is no second turn, so nothing is ever counted.
        assert!(is_told(|build, block, [count, _]| [
            next(build, block, count),
            count
        ]));
        // It stays what it was.
        assert!(is_told(|_, _, [count, x]| [count, x]));
    }

    /// Have some operation of a function be a number instead, as a load of what the program
    /// never changes is.
    fn put_a_number(function: &mut Function, (which, number): (Index, u8)) {
        let made = function.ops_in_order().into_iter();
        let made: Vec<OpId> = made.filter(|op| function[*op].results == 1).collect();
        if !made.is_empty() {
            let op = *which.get(&made);
            let size = function.size_of(function.result(op)).unwrap();
            let number = constant_of(function, Number::from(number), size).unwrap();
            function.replace_op(op, number).unwrap();
        }
    }

    /// A made-up function that the rules are at rest in, but for these numbers.
    fn at_rest(chances: &Chances, numbers: Vec<(Index, u8)>) -> Function {
        let mut function = made_up(chances);
        let mut apply = Apply::new(&[Group::Simplify]);
        assert!((0..9).any(|_| simplify(&mut function, &mut apply).unwrap()));
        for number in numbers {
            put_a_number(&mut function, number);
        }
        function
    }

    #[test]
    fn whatever_is_found_is_told_before() {
        let mut runner = TestRunner::default();
        let seen = RefCell::new(Vec::new());
        let numbers = prop::collection::vec(any::<(Index, u8)>(), 0..3);
        let ran = runner.run(&(chances(), numbers), |(chances, numbers)| {
            let mut function = at_rest(&chances, numbers);
            let is_told = may_be_a_number(&function).unwrap();
            let is_found = propagate_constants(&mut function).unwrap();
            prop_assert!(is_told || !is_found);
            seen.borrow_mut().push((is_told, is_found));
            Ok(())
        });
        ran.unwrap();
        // Chance makes up enough of both, and it is seldom told in vain.
        let seen = seen.into_inner();
        let count = |what| seen.iter().filter(|one| **one == what).count();
        let few = seen.len() / 10;
        assert!(count((false, false)) > few && count((true, true)) > few);
        assert!(count((true, false)) < few);
    }
}
