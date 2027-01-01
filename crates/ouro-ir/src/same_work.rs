//! What every way to a block works out alike, and then hands that.
//!
//! Compilers do small things where they are needed. Each case of a switch
//! makes the same byte as wide as a register, and each block that reads an
//! object of the stack works out where that lies. The block where such ways
//! meet is handed as many values, and nothing says that they are one. The C
//! gets a variable then that every way sets to the same, and for an address it
//! looks as if somebody kept that, so that [`crate::frame`] leaves the object
//! in memory.

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::Stop;
use crate::function::{Function, OpId, TypeId, ValueId};
use crate::kinds::Kind;
use crate::regions::{each_is_its_own, handed_on, one_value};
use ouro_core::number::Number;

/// What an operation reads, a number by what it is: each block makes its own.
#[derive(PartialEq, Eq, Hash, Clone, Copy)]
enum Input {
    Value(ValueId),
    Number(Number, TypeId),
}

/// How a value is worked out.
type Work = (Kind, TypeId, SmallVec<[Input; 2]>);

/// Have a block work out itself what every way to it works out alike. True if
/// one does now.
///
/// What it reads is there: each way comes past all that its own operation read.
pub(crate) fn join_same_work(function: &mut Function) -> Result<bool, Stop> {
    if each_is_its_own(function, |one, other| function.are_alike(one, other)) {
        return Ok(false);
    }
    let mut fed = handed_on(function)?;
    // Of the values that are worked out alike, the first stands for all.
    let mut firsts = FxHashMap::default();
    for value in fed.iter_mut().flat_map(|(_, handed)| handed) {
        if let Some(work) = function.work_of(*value) {
            *value = *firsts.entry(work).or_insert(*value);
        }
    }
    let same = one_value(&fed);
    let mut changed = false;
    for (argument, _) in fed {
        let one = same.get(&argument).filter(|one| **one != argument);
        let maker = one.and_then(|one| function.maker(*one));
        if let Some(maker) = maker.filter(|_| function.is_read(argument)) {
            function.work_out(argument, maker)?;
            changed = true;
        }
    }
    Ok(changed)
}

impl Function {
    fn input(&self, value: ValueId) -> Input {
        match self.constant(value) {
            Some(number) => Input::Number(number, self[value].ty),
            None => Input::Value(value),
        }
    }

    /// How a value is worked out, if it is by something that does nothing else.
    fn work_of(&self, value: ValueId) -> Option<Work> {
        let made = &self[self.maker(value)?];
        let reads = made.operands.iter().map(|read| self.input(*read));
        let may = made.kind.may_repeat();
        may.then(|| (made.kind.clone(), self[value].ty, reads.collect()))
    }

    /// Whether two values are one, or are worked out alike.
    fn are_alike(&self, one: ValueId, other: ValueId) -> bool {
        let kind = |value| self.maker(value).map(|maker| &self[maker].kind);
        let may = |kind: Option<&Kind>| kind.is_some_and(Kind::may_repeat);
        let is_same_kind = || may(kind(one)) && kind(one) == kind(other);
        one == other || (is_same_kind() && self.work_of(one) == self.work_of(other))
    }

    /// Have the block of an argument do what `maker` does, and read that for the
    /// argument.
    fn work_out(&mut self, argument: ValueId, maker: OpId) -> Result<(), Stop> {
        let first = self.home(argument).and_then(|block| self[block].first_op);
        let first = first.ok_or(Stop::NotRepeated("a block that holds nothing"))?;
        let made = self.do_again(maker, first)?;
        self.replace_all_uses_with(argument, made);
        Ok(())
    }

    /// Do before `next` what `maker` does, and make the numbers that it reads
    /// anew. Gives the result.
    fn do_again(&mut self, maker: OpId, next: OpId) -> Result<ValueId, Stop> {
        let mut reads = self[maker].operands.clone();
        for read in &mut reads {
            if let Some(number) = self.constant(*read) {
                let made = self.make_constant(self[*read].ty, number);
                self.insert_before(made, next)?;
                *read = self.result(made);
            }
        }
        let (kind, ty) = (self[maker].kind.clone(), self[self.result(maker)].ty);
        let made = self.make(kind, &reads, ty);
        self.insert_before(made, next)?;
        Ok(self.result(made))
    }
}

#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    use super::*;
    use crate::regions::erase_unreachable_blocks;
    use crate::testing::made_up::{chances, made_up};
    use crate::testing::runs::difference;
    use crate::testing::{back, x86_function};

    /// How many values its blocks still have a use for of those they are handed, once
    /// they work out themselves what they can.
    fn still_taken(body: &str) -> usize {
        let mut function = x86_function(body);
        join_same_work(&mut function).unwrap();
        assert_eq!(function.check(), Ok(()));
        let blocks = function.blocks_in_order().skip(1);
        let taken = blocks.flat_map(|block| &function[block].args);
        taken.filter(|value| function.is_read(**value)).count()
    }

    /// `name = by + number`.
    fn sum(name: &str, by: &str, number: u32) -> String {
        format!(
            "%{name}_by = \"pcode.const\"() <{{value = {number} : i64}}> : () -> i64\n\
             %{name} = \"pcode.int_add\"(%{by}, %{name}_by) : (i64, i64) -> i64\n"
        )
    }

    const TEST: &str = "%t = \"pcode.bool\"(%rdi) : (i64) -> i1\n";

    #[test]
    fn what_two_ways_work_out_alike_is_worked_out_where_they_meet() {
        // The second value that the ways hand on is alike each time.
        let taken = |one: &str, other: &str| {
            let [near, far] = ["near", "far"].map(|name| sum(name, "rsp", 8));
            still_taken(&format!(
                "{TEST}cf.cond_br %t, ^one, ^other\n\
                 ^one:\n{one}{near}cf.br ^end(%one, %near : i64, i64)\n\
                 ^other:\n{other}{far}cf.br ^end(%other, %far : i64, i64)\n\
                 ^end(%r: i64, %s: i64):\n\"pcode.store\"(%s, %rdi) : (i64, i64) -> ()\n{}",
                back(&["r"])
            ))
        };
        let one = sum("one", "rsp", 24);
        assert_eq!(taken(&one, &sum("other", "rsp", 24)), 0);
        assert_eq!(taken(&one, &sum("other", "rsp", 32)), 1);
        assert_eq!(taken(&one, &sum("other", "rsi", 24)), 1);
        // What memory holds may be something else by then.
        let load = |name| format!("%{name} = \"pcode.load\"(%rsi) : (i64) -> i64\n");
        assert_eq!(taken(&load("one"), &load("other")), 1);
    }

    #[test]
    fn what_goes_round_a_loop_alike_is_handed_on_no_more() {
        let (first, again) = (sum("first", "rsp", 24), sum("again", "rsp", 24));
        // One way round hands on a new one, the other what it was handed.
        let taken = still_taken(&format!(
            "{first}cf.br ^head(%first : i64)\n\
             ^head(%h: i64):\n{again}{TEST}cf.cond_br %t, ^tail(%again : i64), ^tail(%h : i64)\n\
             ^tail(%r: i64):\n\"pcode.store\"(%r, %rdi) : (i64, i64) -> ()\n\
             cf.br ^head(%r : i64)\n"
        ));
        assert_eq!(taken, 0);
    }

    /// Have each block work out anew what it hands on, right before it does.
    fn take_apart(function: &mut Function) {
        let blocks = function.blocks_in_order();
        let ends = blocks.filter_map(|block| function[block].last_op);
        let reads = ends.flat_map(|end| (0..function[end].operands.len()).map(move |at| (end, at)));
        for (end, at) in reads.collect::<Vec<_>>() {
            let maker = function.maker(function[end].operands[at]);
            if let Some(maker) = maker.filter(|maker| function[*maker].kind.may_repeat()) {
                let made = function.do_again(maker, end).unwrap();
                function.set_operand(end, at, made);
            }
        }
    }

    proptest! {
        #[test]
        fn a_function_does_the_same_after_it(chances in chances(), seed in any::<u64>()) {
            let mut before = made_up(&chances);
            erase_unreachable_blocks(&mut before).unwrap();
            take_apart(&mut before);
            let mut function = before.clone();
            join_same_work(&mut function).unwrap();
            prop_assert_eq!(function.check(), Ok(()));
            prop_assert_eq!(difference([&before, &function], seed), None);
        }
    }
}
