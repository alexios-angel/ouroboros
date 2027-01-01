//! What a function remembers of its rules and clean-ups hides nothing from
//! them.
//!
//! A made-up function comes to rest, is changed here and there, and comes to
//! rest again. It has to come out as a copy does that forgets all it remembers
//! before each step, down to the order in which each value's readers stand.

use proptest::prelude::*;

use super::tests::EVERY;
use super::*;
use crate::Group;
use crate::function::testing::Build;
use crate::function::{BlockId, NewOp, OpId, ValueId};
use crate::kinds::{Cf, Kind, Pcode};
use crate::liveness::{Liveness, delete_dead, drop_unwanted};
use crate::make::{Case, switch};
use crate::regions::erase_unreachable_blocks;
use crate::rewrite::any_fits;
use crate::testing::made_up::{chances, made_up};
use crate::wire::write_whole;
use ouro_core::Opcode::{
    Copy, IntAdd, IntAnd, IntLeft, IntMult, IntOr, IntRight, IntXor, SubPiece,
};
use ouro_core::number::Number;

/// Have everything in a function count as new.
fn forget(function: &mut Function) {
    let new = Function::new(Vec::new());
    for op in function.ops_in_order() {
        function.is_quiet_no_more(op, u8::MAX);
    }
    function.changed.clone_from(&new.changed);
    function.maybe_dead.clone_from(&new.maybe_dead);
    function.searched.clone_from(&new.searched);
    function.due.clone_from(&new.due);
}

/// [`simplify`], for a function that forgets.
fn simplify_forgetting(function: &mut Function, groups: &[Group]) -> Result<bool, Stop> {
    let steps = [narrow_arguments, merge_repeats, drop_unused_loads];
    for _ in 0..ROUNDS {
        forget(function);
        let mut changed = run_rules(function, &mut Apply::new(groups))?;
        for step in steps {
            forget(function);
            changed |= step(function)?;
        }
        forget(function);
        let cleaned = clean_regions(function)?;
        if !(changed || cleaned.changed) {
            return Ok(!cleaned.uncounted);
        }
    }
    Ok(false)
}

/// Change something in a function, as steps of the lifting do.
fn change(function: &mut Function, [kind, op, place, chance]: [usize; 4]) {
    let ops = function.ops_in_order();
    let op = ops[op % ops.len()];
    let block = function[op].block.unwrap();
    let ending = function[block].last_op.unwrap();
    match kind % 9 {
        0..3 => function.read_another(op, (place, chance)),
        3 => lead_elsewhere(function, ending, (place, chance)),
        4 => function.read_a_copy(op, place),
        5 if function.entry() != Some(block) => take_another(function, op, (place, chance)),
        6 => end_otherwise(function, ending),
        7 => store_a_part(function, op, chance),
        _ if function[op].kind == Pcode::Store => function.erase_op(op, true).unwrap(),
        _ => store_what_is_read(function, op),
    }
}

impl Function {
    /// What the only block that leads to a block takes and makes, which is there as well.
    fn brought_along(&self, block: BlockId) -> Vec<ValueId> {
        let before = self.predecessors(block).unwrap();
        let [only] = before[..] else {
            return Vec::new();
        };
        if only.source == block {
            return Vec::new();
        }
        let made = self.ops_of(only.source).flat_map(|op| self.results(op));
        self[only.source].args.iter().copied().chain(made).collect()
    }

    /// Have an operation read another value of the same type at a place: what the one
    /// before is made of, what the function is given or the block before makes, or a number.
    fn read_another(&mut self, op: OpId, (place, chance): (usize, usize)) {
        let Some(place) = place.checked_rem(self[op].operands.len()) else {
            return;
        };
        let old = self[op].operands[place];
        let ty = self[old].ty;
        let mut others: Vec<ValueId> = self[self.entry().unwrap()].args.clone();
        others.extend(self.brought_along(self[op].block.unwrap()));
        others.extend(
            self.maker(old)
                .iter()
                .flat_map(|maker| &self[*maker].operands),
        );
        others.retain(|other| self[*other].ty == ty);
        let new = others
            .get(chance % (others.len() + 1))
            .copied()
            .unwrap_or_else(|| {
                let constant = self.make_constant(ty, Number::from(chance % 3));
                self.insert_before(constant, op).unwrap();
                self.result(constant)
            });
        self.set_operand(op, place, new);
    }

    /// Have an operation read a new copy of what it reads at a place.
    fn read_a_copy(&mut self, op: OpId, place: usize) {
        if let Some(place) = place.checked_rem(self[op].operands.len()) {
            let old = self[op].operands[place];
            let copy = self.make(Copy, &[old], self[old].ty);
            self.insert_before(copy, op).unwrap();
            self.set_operand(op, place, self.result(copy));
        }
    }
}

/// Have a branch lead to another block that takes as much.
fn lead_elsewhere(function: &mut Function, op: OpId, (place, chance): (usize, usize)) {
    let Some(place) = place.checked_rem(function[op].successors.len()) else {
        return;
    };
    let takes = |function: &Function, block: BlockId| {
        let taken = function[block].args.iter();
        taken
            .map(|argument| function[*argument].ty)
            .collect::<Vec<_>>()
    };
    let wanted = takes(function, function[op].successors[place]);
    let mut others: Vec<_> = function.blocks_in_order().skip(1).collect();
    others.retain(|block| takes(function, *block) == wanted);
    function.set_successor(op, place, others[chance % others.len()]);
}

/// Have the block of an operation take one more value, which the operation reads if it
/// reads another of that type at a place.
fn take_another(function: &mut Function, op: OpId, (place, chance): (usize, usize)) {
    let block = function[op].block.unwrap();
    let given = &function[function.entry().unwrap()].args;
    let given = given[chance % given.len()];
    let taken = function.add_arg(block, function[given].ty);
    for edge in function.predecessors(block).unwrap() {
        function.append(edge, &[given]).unwrap();
    }
    let reads = function[op].operands.clone();
    let place = place.checked_rem(reads.len());
    if let Some(place) = place.filter(|at| function[reads[*at]].ty == function[given].ty) {
        function.set_operand(op, place, taken);
    }
}

/// Have a switch where a branch ends a block, or only the first way of a switch.
fn end_otherwise(function: &mut Function, ending: OpId) {
    let Some(spans) = function.spans(ending) else {
        return;
    };
    let held = &function[ending];
    let mut cases: Vec<Case> = Vec::new();
    for ((first, count), block) in spans.iter().zip(&held.successors) {
        let handed = held.operands[*first..first + count].to_vec();
        cases.push((cases.len() as i64, *block, handed));
    }
    let (_, first, taken) = cases.remove(0);
    let other = if matches!(held.kind, Kind::Cf(Cf::Switch { .. })) {
        function.create(NewOp::reading(Cf::Branch, &taken).leading_to(&[first]))
    } else {
        let flag = function[function.entry().unwrap()].args[0];
        switch(function, flag, &cases, (first, &taken))
    };
    function.insert_before(other, ending).unwrap();
    function.erase_op(ending, true).unwrap();
}

/// Put a store of one half of a number before an operation, which the block before takes
/// or makes.
fn store_a_part(function: &mut Function, op: OpId, chance: usize) {
    let mut wide = function.brought_along(function[op].block.unwrap());
    wide.retain(|value| function.size_of(*value) == Ok(8));
    let Some(whole) = wide.get(chance % wide.len().max(1)) else {
        return;
    };
    let ty = function.int_type(4);
    let skipped = function.make_constant(ty, Number::from([0, 4][chance % 2]));
    let part = function.make(SubPiece, &[*whole, function.result(skipped)], ty);
    for new in [skipped, part] {
        function.insert_before(new, op).unwrap();
    }
    let read = function.result(part);
    let store = function.create(NewOp::reading(Pcode::Store, &[read, read]));
    function.insert_before(store, op).unwrap();
}

/// Put a store of what an operation reads first before it.
fn store_what_is_read(function: &mut Function, op: OpId) {
    if let Some(read) = function[op].operands.first().copied() {
        let store = function.create(NewOp::reading(Pcode::Store, &[read, read]));
        function.insert_before(store, op).unwrap();
    }
}

/// A row of computations, each of the one before and of a number. So much of what is known of
/// the bits of one comes from the first that a rule has to look far for it.
fn a_row(chances: &[[usize; 2]]) -> Function {
    let kinds = [IntAnd, IntOr, IntXor, IntAdd, IntLeft, IntRight, IntMult];
    let numbers = [0xff, 0xffff, 1, 3, 8];
    let mut build = Build::new(&[32]);
    let block = build.block(&[0, 0]);
    let mut last = build.argument(block, 0);
    for [kind, number] in chances {
        let number = build.constant(block, numbers[number % numbers.len()], 0);
        last = build.op(block, kinds[kind % kinds.len()], &[last, number], 0);
    }
    build.other(block, &[last], &[]);
    build.done()
}

/// Take out what is dead. Gives whether an operation went and whether an argument did, and
/// what is left.
fn without_dead(function: &mut Function) -> Result<(bool, bool, Vec<i64>), Stop> {
    erase_unreachable_blocks(function)?;
    let deleted = drop_unwanted(function)?;
    Ok((deleted.erased, deleted.dropped, write_whole(function)?))
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(2_000))]

    #[test]
    fn what_is_noted_along_a_row_hides_no_answer(
        row in prop::collection::vec(any::<[usize; 2]>(), 6..20),
        changes in prop::collection::vec(any::<[usize; 3]>(), 1..6),
    ) {
        let mut function = a_row(&row);
        let mut forgetful = function.clone();
        let mut apply = Apply::new(&EVERY);
        for turn in 0..=changes.len() {
            forget(&mut forgetful);
            let fitted = run_rules(&mut function, &mut apply);
            prop_assert_eq!(fitted, run_rules(&mut forgetful, &mut Apply::new(&EVERY)));
            prop_assert_eq!(write_whole(&function), write_whole(&forgetful));
            prop_assert!(!any_fits(&mut function, &EVERY).unwrap());
            if let Some([op, place, chance]) = changes.get(turn) {
                for one in [&mut function, &mut forgetful] {
                    let ops = one.ops_in_order();
                    one.read_another(ops[op % ops.len()], (*place, *chance));
                }
            }
        }
    }

    #[test]
    fn a_look_at_what_changed_leaves_nothing_dead(
        chances in chances(),
        changes in prop::collection::vec(prop::collection::vec(any::<[usize; 4]>(), 1..5), 1..12),
    ) {
        let mut function = made_up(&chances);
        let mut forgetful = function.clone();
        for some in [Vec::new()].into_iter().chain(changes) {
            for one in some {
                change(&mut function, one);
                change(&mut forgetful, one);
            }
            forget(&mut forgetful);
            let left = without_dead(&mut function);
            prop_assert_eq!(&left, &without_dead(&mut forgetful));
            // A change can lead past the block that makes a value still read.
            if left.is_err() {
                break;
            }
            let live = Liveness::of(&function).unwrap();
            let more = delete_dead(&mut function.clone(), &live).unwrap();
            prop_assert!(!more.erased && !more.dropped);
        }
    }

    #[test]
    fn a_clean_up_looks_at_all_that_changed(
        chances in chances(),
        changes in prop::collection::vec(prop::collection::vec(any::<[usize; 4]>(), 1..5), 1..12),
    ) {
        let clean = |function: &mut Function| Ok(clean_regions(function)?.changed);
        let mut function = made_up(&chances);
        let mut forgetful = function.clone();
        for some in [Vec::new()].into_iter().chain(changes) {
            for one in some {
                change(&mut function, one);
                change(&mut forgetful, one);
            }
            for step in [narrow_arguments, drop_unused_loads, clean] {
                forget(&mut forgetful);
                let done = step(&mut function);
                prop_assert_eq!(&done, &step(&mut forgetful));
                // A change can lead past the block that makes a value still read.
                if done.is_err() {
                    return Ok(());
                }
                prop_assert_eq!(write_whole(&function), write_whole(&forgetful));
            }
        }
    }

    #[test]
    fn what_is_remembered_hides_nothing(
        chances in chances(),
        changes in prop::collection::vec(any::<[usize; 4]>(), 1..8),
        every in any::<bool>(),
    ) {
        let groups = if every { &EVERY[..] } else { &EVERY[..1] };
        let mut function = made_up(&chances);
        let mut apply = Apply::new(groups);
        let mut forgetful = function.clone();
        for turn in 0..2 {
            let ended = simplify(&mut function, &mut apply);
            prop_assert_eq!(&ended, &simplify_forgetting(&mut forgetful, groups));
            let [ours, theirs] = [&function, &forgetful].map(write_whole);
            // A change can lead past the block that makes a value still read.
            prop_assert!(turn == 1 || ours.is_ok());
            prop_assert_eq!(ours, theirs);
            prop_assert!(ended != Ok(true) || !any_fits(&mut function, groups).unwrap());
            for one in changes.iter().filter(|_| turn == 0) {
                change(&mut function, *one);
                change(&mut forgetful, *one);
            }
        }
    }
}
