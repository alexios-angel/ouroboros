//! The arguments of blocks that hold one value, whichever way the block is entered, made
//! that value: `drop_redundant_arguments` of `passes/graph/simplify_regions.py`.
//!
//! Every way hands such an argument that value, or the argument itself, or another that
//! holds the same. So some arguments and one value hold nothing but each other. If there
//! were none of these before, each has one now whose block is handed something else since,
//! and the others are what that one is handed on as. Nothing else has to be asked.
//!
//! An argument is taken to hold the first value that is found to come to it. All that hold
//! one value get it from there, so they are taken to hold the same. One that is handed two
//! different ones is therefore a value of its own. That may change what others were taken
//! to hold, so it goes on until there is no more such argument.

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::Stop;
use crate::function::{BlockId, Def, Function, Operands, Use, ValueId};
use crate::regions::{handed_on, one_value};

/// Drop each argument that holds one value only, and read that value for it. True if one
/// went.
pub(crate) fn drop_redundant_arguments(function: &mut Function) -> Result<bool, Stop> {
    let noted = function.due.handed.replace(Vec::new());
    let redundant = redundant_arguments(function, noted);
    if redundant.is_empty() {
        return Ok(false);
    }
    let all_are_wanted = function.maybe_unwanted.is_empty();
    let values = that_go_now(function, &redundant)?;
    take_away(function, &values)?;
    // What else is left holds several values each.
    let later = redundant.iter().map(|(argument, _)| argument);
    let later = later.filter(|argument| !values.contains_key(argument));
    function.due.handed = Some(later.filter_map(|one| function.home(*one)).collect());
    if all_are_wanted {
        // The one value is read now for all that the arguments were.
        function.maybe_unwanted.clear();
    }
    Ok(!values.is_empty())
}

/// Those of the redundant arguments that go now, each with what is read for it.
///
/// The Python asks all arguments in turns, and takes each for the first value that comes
/// to it until another one does. Where a loop changes the one value, what holds it may be
/// handed the old and the new for a turn. It counts as a value of its own then, and goes
/// in a later round. The C depends on that, so such a loop is looked at in the same way.
fn that_go_now(
    function: &Function,
    redundant: &[(ValueId, ValueId)],
) -> Result<FxHashMap<ValueId, ValueId>, Stop> {
    let may_change = |(_, value): &(ValueId, ValueId)| {
        function.maker(*value).is_none() && function.home(*value) != function.entry()
    };
    if !redundant.iter().any(may_change) {
        return Ok(redundant.iter().copied().collect());
    }
    let mut found = one_value(&handed_on(function)?);
    found.retain(|argument, value| argument != value);
    Ok(found)
}

/// Read the value that each of these arguments holds, and have no block take them.
fn take_away(function: &mut Function, values: &FxHashMap<ValueId, ValueId>) -> Result<(), Stop> {
    let mut blocks: Vec<BlockId> = function.blocks_in_order().collect();
    let goes = |argument: &ValueId| values.contains_key(argument);
    blocks.retain(|block| function[*block].args.iter().any(goes));
    for block in &blocks {
        for argument in function[*block].args.clone() {
            let value = values.get(&argument).copied();
            function.replace_all_uses_with(argument, value.unwrap_or(argument));
        }
    }
    for block in blocks {
        function.take_none_of(values, block)?;
    }
    Ok(())
}

impl Function {
    /// Have a block take none of these arguments, which nothing reads, and every branch to
    /// it hand on only the others.
    fn take_none_of(
        &mut self,
        gone: &FxHashMap<ValueId, ValueId>,
        block: BlockId,
    ) -> Result<(), Stop> {
        let arguments = self[block].args.clone();
        for edge in self.predecessors(block)? {
            let handed = self.edge_operands(edge)?;
            let taken = handed.iter().zip(&arguments);
            let kept = taken.filter(|(_, argument)| !gone.contains_key(argument));
            let kept: Operands = kept.map(|(value, _)| *value).collect();
            self.assign(edge, &kept)?;
        }
        for argument in arguments.iter().rev().filter(|one| gone.contains_key(one)) {
            self.erase_arg(*argument, true)?;
        }
        Ok(())
    }
}

/// An argument that may hold one value only.
struct Asked {
    argument: ValueId,
    /// What it is handed, each once, without the argument itself.
    handed: SmallVec<[ValueId; 4]>,
    /// What it is taken to hold. That is the argument itself where it is known to be a
    /// value of its own, and None as long as nothing was found to come to it.
    holds: Option<ValueId>,
}

/// The arguments that hold one value only, each with that value, in no order. There was
/// none before the blocks that are `noted` were handed something else. Nothing is known
/// of before if none are given.
fn redundant_arguments(
    function: &Function,
    noted: Option<Vec<BlockId>>,
) -> Vec<(ValueId, ValueId)> {
    let mut search = Search {
        function,
        asked: Vec::new(),
        places: Vec::new(),
    };
    match noted {
        None => function
            .blocks_in_order()
            .for_each(|block| search.ask_those_of(block)),
        Some(mut blocks) => {
            blocks.sort_unstable();
            blocks.dedup();
            for block in blocks {
                search.ask_those_of(block);
            }
            search.follow();
        }
    }
    search.settle()
}

struct Search<'a> {
    function: &'a Function,
    asked: Vec<Asked>,
    /// Where an argument is in that list, counted from one, by the number of its value.
    /// [`OWN`] is no place there.
    places: Vec<u32>,
}

/// For an argument that is plainly a value of its own.
const OWN: u32 = u32::MAX;

impl Function {
    /// What each way hands a block. None if one of them is no branch, or there is none.
    fn handed_to(&self, block: BlockId) -> Option<SmallVec<[&[ValueId]; 4]>> {
        self.branches_to(block).next()?;
        let by = |branch: Use| {
            let (first, count) = *self.handed(branch.op)?.get(branch.index as usize)?;
            self[branch.op].operands.get(first..first + count)
        };
        self.branches_to(block).map(by).collect()
    }
}

impl Search<'_> {
    /// Ask all that a block takes.
    fn ask_those_of(&mut self, block: BlockId) {
        let function = self.function;
        let arguments = &function[block].args;
        if arguments.is_empty() {
            return;
        }
        if let Some(ways) = function.handed_to(block) {
            for (index, argument) in arguments.iter().enumerate() {
                self.ask(*argument, ways.iter().filter_map(|way| way.get(index)));
            }
        }
    }

    /// Ask an argument that is handed these values. Two results are plainly two values.
    fn ask<'b>(&mut self, argument: ValueId, values: impl Iterator<Item = &'b ValueId>) {
        if self.places.is_empty() {
            self.places = vec![0; self.function.values.len()];
        }
        self.places[argument.index()] = OWN;
        let mut handed = SmallVec::new();
        let mut is_a_result_met = false;
        for value in values.filter(|value| **value != argument) {
            if handed.contains(value) {
                continue;
            }
            let is_a_result = self.function.maker(*value).is_some();
            if is_a_result && std::mem::replace(&mut is_a_result_met, true) {
                return;
            }
            handed.push(*value);
        }
        self.asked.push(Asked {
            argument,
            handed,
            holds: None,
        });
        self.places[argument.index()] = self.asked.len() as u32;
    }

    /// Ask all that those asked are handed on as as well.
    fn follow(&mut self) {
        let function = self.function;
        let mut at = 0;
        while let Some(asked) = self.asked.get(at) {
            let readers = function.readers(asked.argument);
            let branches = readers.filter(|reader| function.is_branch(Some(reader.op)));
            for next in branches.filter_map(|branch| function.handed_on_as(branch)) {
                self.come_to(next);
            }
            at += 1;
        }
    }

    /// Ask an argument that was not asked before.
    fn come_to(&mut self, argument: ValueId) {
        let Def::Argument { block, index } = self.function[argument].def else {
            return;
        };
        if self.places[argument.index()] != 0 {
            return;
        }
        if let Some(ways) = self.function.handed_to(block) {
            let index = index as usize;
            self.ask(argument, ways.iter().filter_map(|way| way.get(index)));
        }
    }

    /// Tell which hold one value only.
    fn settle(mut self) -> Vec<(ValueId, ValueId)> {
        loop {
            self.take_the_first();
            let own = self.handed_two();
            if own.is_empty() {
                break;
            }
            for at in own {
                let asked = &mut self.asked[at];
                asked.holds = Some(asked.argument);
            }
        }
        let held = self.asked.iter();
        held.filter_map(|asked| Some((asked.argument, asked.holds?)))
            .filter(|(argument, value)| argument != value)
            .collect()
    }

    /// What a value is taken to be: itself, if it is no argument that is asked.
    fn held(&self, value: ValueId) -> Option<ValueId> {
        let place = self.places[value.index()] as usize;
        match place.checked_sub(1).and_then(|at| self.asked.get(at)) {
            Some(asked) => asked.holds,
            None => Some(value),
        }
    }

    /// Take each argument to hold the first value that is found to come to it.
    fn take_the_first(&mut self) {
        for asked in &mut self.asked {
            asked.holds = asked.holds.filter(|value| *value == asked.argument);
        }
        while self.pass_on() {}
    }

    /// Have each that holds nothing yet hold the first value it is handed. True if one
    /// does now.
    fn pass_on(&mut self) -> bool {
        let mut does_any = false;
        for at in 0..self.asked.len() {
            if self.asked[at].holds.is_some() {
                continue;
            }
            let mut handed = self.asked[at].handed.iter();
            let found = handed.find_map(|value| self.held(*value));
            does_any |= found.is_some();
            self.asked[at].holds = found;
        }
        does_any
    }

    /// The places of those that are handed two different values, as far as is known.
    fn handed_two(&self) -> Vec<usize> {
        let is_handed_two = |asked: &Asked| {
            let mut handed = asked.handed.iter().filter_map(|value| self.held(*value));
            asked.holds != Some(asked.argument) && handed.any(|value| Some(value) != asked.holds)
        };
        let asked = self.asked.iter().enumerate();
        asked
            .filter(|(_, asked)| is_handed_two(asked))
            .map(|(at, _)| at)
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    use super::*;
    use crate::function::testing::Build;
    use crate::function::{NewOp, OpId};
    use crate::kinds::Cf;
    use crate::liveness::drop_unwanted;
    use crate::regions::erase_unreachable_blocks;
    use crate::wire::write_whole;
    use ouro_core::Opcode::IntAdd;

    /// The first block goes to the second whichever way, and hands on one of two numbers.
    /// Nothing leads to the last, which takes a number as well.
    fn with_one_to_come() -> (Function, OpId, BlockId) {
        let mut build = Build::new(&[32, 8]);
        let first = build.block(&[0, 0, 1]);
        let [second, last] = [(); 2].map(|()| build.block(&[0]));
        let [one, other] = two_of(&build, first);
        let ways = ((second, &[one][..]), (second, &[other][..]));
        let ending = build.split(first, build.argument(first, 2), ways.0, ways.1);
        let mut function = build.done();
        assert!(!drop_redundant_arguments(&mut function).unwrap());
        (function, ending, last)
    }

    #[test]
    fn a_block_that_something_leads_to_now_is_asked() {
        let (mut function, ending, last) = with_one_to_come();
        function.set_successor(ending, 1, last);
        assert!(drop_redundant_arguments(&mut function).unwrap());
        assert!(function[last].args.is_empty());
    }

    #[test]
    fn a_block_that_a_new_ending_leads_to_is_asked() {
        let (mut function, ending, last) = with_one_to_come();
        let handed = [function[ending].operands[1]];
        let branch = function.create(NewOp::reading(Cf::Branch, &handed).leading_to(&[last]));
        function.insert_before(branch, ending).unwrap();
        function.erase_op(ending, true).unwrap();
        assert!(drop_redundant_arguments(&mut function).unwrap());
        assert!(function[last].args.is_empty());
    }

    #[test]
    fn what_may_be_unwanted_is_still_known_afterwards() {
        // A block goes round with a number that it counts up, and with one that stays.
        let mut build = Build::new(&[32, 8]);
        let first = build.block(&[0, 0, 1]);
        let [circle, last] = [&[0, 0][..], &[]].map(|types| build.block(types));
        build.branch(first, circle, &two_of(&build, first));
        let [count, stays] = two_of(&build, circle);
        let next = build.op(circle, IntAdd, &[count, stays], 0);
        let flag = build.argument(first, 2);
        build.split(circle, flag, (circle, &[next, stays]), (last, &[]));
        let end = build.other(last, &[count], &[]);
        let mut function = build.done();
        assert!(!drop_unwanted(&mut function).unwrap().dropped);
        // From now on the count is only read to count.
        function.set_operand(end, 0, flag);
        assert!(drop_redundant_arguments(&mut function).unwrap());
        assert!(drop_unwanted(&mut function).unwrap().dropped);
        assert!(function[circle].args.is_empty());
    }

    /// For a block: where it goes, and what it hands on, each time one way and the other.
    type Ends = [[usize; 3]; 2];

    /// A function of blocks that take two numbers each. They hand on what they took or
    /// what the first block was given.
    fn handing_on(ends: &[Ends]) -> Function {
        let mut build = Build::new(&[32, 8]);
        let first = build.block(&[0, 0, 1]);
        let given = two_of(&build, first);
        let blocks: Vec<BlockId> = ends.iter().map(|_| build.block(&[0, 0])).collect();
        build.branch(first, blocks[0], &given);
        for (block, ways) in blocks.iter().zip(ends) {
            let known = [given, two_of(&build, *block)].concat();
            let to = ways.map(|[to, ..]| blocks[to % blocks.len()]);
            let handed = ways.map(|[_, one, other]| [one, other].map(|at| known[at % known.len()]));
            let ways = ((to[0], &handed[0][..]), (to[1], &handed[1][..]));
            build.split(*block, build.argument(first, 2), ways.0, ways.1);
        }
        let mut function = build.done();
        erase_unreachable_blocks(&mut function).unwrap();
        function
    }

    /// The first two values that a block takes.
    fn two_of(build: &Build, block: BlockId) -> [ValueId; 2] {
        [0, 1].map(|index| build.argument(block, index))
    }

    fn ends() -> impl Strategy<Value = Vec<Ends>> {
        prop::collection::vec(any::<Ends>(), 1..8)
    }

    /// The same as [`redundant_arguments`] finds, by what it means.
    fn by_what_it_means(function: &Function) -> Vec<(ValueId, ValueId)> {
        let mut arguments: Vec<(ValueId, Vec<ValueId>)> = Vec::new();
        for block in function.blocks_in_order().skip(1) {
            let ways = function.handed_to(block).unwrap();
            for (index, argument) in function[block].args.iter().enumerate() {
                arguments.push((*argument, ways.iter().map(|way| way[index]).collect()));
            }
        }
        let given = function[function.entry().unwrap()].args.iter();
        let values = given.chain(arguments.iter().map(|(argument, _)| argument));
        let pairs: Vec<(ValueId, ValueId)> = values
            .flat_map(|value| that_hold(*value, arguments.clone()))
            .collect();
        // Who holds an argument that holds one value itself, holds that value.
        let holds_one = |value: ValueId| pairs.iter().any(|(argument, _)| *argument == value);
        let last = pairs.iter().filter(|(_, value)| !holds_one(*value));
        last.copied().collect()
    }

    /// Of these arguments, each with what it is handed, those that hold this value. They
    /// are left if those go, again and again, that are handed something else than the value
    /// and what is left.
    fn that_hold(
        value: ValueId,
        mut left: Vec<(ValueId, Vec<ValueId>)>,
    ) -> Vec<(ValueId, ValueId)> {
        let mut before = usize::MAX;
        while left.len() < before {
            before = left.len();
            let all: Vec<ValueId> = left.iter().map(|(argument, _)| *argument).collect();
            left.retain(|(_, handed)| handed.iter().all(|by| *by == value || all.contains(by)));
        }
        let arguments = left.into_iter().map(|(argument, _)| argument);
        arguments.map(|argument| (argument, value)).collect()
    }

    fn sorted(mut pairs: Vec<(ValueId, ValueId)>) -> Vec<(ValueId, ValueId)> {
        pairs.sort_unstable();
        pairs
    }

    proptest! {
        #![proptest_config(ProptestConfig::with_cases(2_000))]

        #[test]
        fn all_that_hold_one_value_are_found(ends in ends()) {
            let function = handing_on(&ends);
            let found = sorted(redundant_arguments(&function, None));
            prop_assert_eq!(found, sorted(by_what_it_means(&function)));
        }

        #[test]
        fn what_is_handed_something_else_leads_to_all_that_go(
            ends in ends(),
            changes in prop::collection::vec(prop::collection::vec(any::<[usize; 3]>(), 0..4), 1..6),
        ) {
            let mut function = handing_on(&ends);
            let mut other = function.clone();
            for some in changes {
                for one in some {
                    hand_on_another(&mut function, one);
                    hand_on_another(&mut other, one);
                }
                let found = redundant_arguments(&function, function.due.handed.clone());
                let all = redundant_arguments(&function, None);
                prop_assert_eq!(sorted(found), sorted(all));
                let went = drop_redundant_arguments(&mut function).unwrap();
                prop_assert_eq!(went, drop_by_asking_all(&mut other));
                prop_assert_eq!(write_whole(&function), write_whole(&other));
            }
        }
    }

    /// Does what [`drop_redundant_arguments`] does in the Python's way: it asks all
    /// arguments, and has them go one after the other.
    fn drop_by_asking_all(function: &mut Function) -> bool {
        let mut values = one_value(&handed_on(function).unwrap());
        values.retain(|argument, value| argument != value);
        let goes = |argument: &ValueId| values.contains_key(argument);
        let going: Vec<Vec<ValueId>> = function
            .blocks_in_order()
            .map(|block| function[block].args.iter().copied().filter(goes).collect())
            .collect();
        for argument in going.iter().flatten() {
            function.replace_all_uses_with(*argument, values[argument]);
        }
        for argument in going.iter().flat_map(|some| some.iter().rev()) {
            have_one_go(function, *argument);
        }
        !values.is_empty()
    }

    fn have_one_go(function: &mut Function, argument: ValueId) {
        let Def::Argument { block, index } = function[argument].def else {
            panic!("only an argument goes");
        };
        function.erase_arg(argument, true).unwrap();
        for edge in function.predecessors(block).unwrap() {
            let mut handed = function.edge_operands(edge).unwrap();
            handed.remove(index as usize);
            function.assign(edge, &handed).unwrap();
        }
    }

    /// Have a block hand on something else at a place: what it takes, or what the first
    /// block was given.
    fn hand_on_another(function: &mut Function, [block, place, chance]: [usize; 3]) {
        let blocks: Vec<BlockId> = function.blocks_in_order().collect();
        let block = blocks[block % blocks.len()];
        let ending = function[block].last_op.unwrap();
        // The first of them says which way a block with two goes.
        let first = usize::from(function[ending].successors.len() == 2);
        let count = function[ending].operands.len() - first;
        let given = &function[blocks[0]].args[..2];
        let known = [given, &function[block].args].concat();
        if let Some(place) = place.checked_rem(count) {
            let number = known[chance % known.len()];
            function.set_operand(ending, first + place, number);
        }
    }
}
