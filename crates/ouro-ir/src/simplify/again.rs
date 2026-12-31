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
use crate::function::{BlockId, NewOp, OpId, ValueId};
use crate::kinds::Pcode;
use crate::rewrite::any_fits;
use crate::testing::made_up::{chances, made_up};
use crate::wire::write_whole;
use ouro_core::Opcode::Copy;
use ouro_core::number::Number;

/// Have everything in a function count as new.
fn forget(function: &mut Function) {
    let new = Function::new(Vec::new());
    for op in function.ops_in_order() {
        function.is_quiet_no_more(op);
    }
    function.changed.clone_from(&new.changed);
    function.maybe_dead.clone_from(&new.maybe_dead);
    function.searched.clone_from(&new.searched);
    function.due = new.due;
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
    match kind % 6 {
        0..3 => function.read_another(op, (place, chance)),
        3 => lead_elsewhere(function, op, (place, chance)),
        4 => function.read_a_copy(op, place),
        _ if function[op].kind == Pcode::Store => function.erase_op(op, true).unwrap(),
        _ => store_what_is_read(function, op),
    }
}

impl Function {
    /// Have an operation read another value of the same type at a place: what the one
    /// before is made of, what the function is given, or a number.
    fn read_another(&mut self, op: OpId, (place, chance): (usize, usize)) {
        let Some(place) = place.checked_rem(self[op].operands.len()) else {
            return;
        };
        let old = self[op].operands[place];
        let ty = self[old].ty;
        let mut others: Vec<ValueId> = self[self.entry().unwrap()].args.clone();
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

/// Put a store of what an operation reads first before it.
fn store_what_is_read(function: &mut Function, op: OpId) {
    if let Some(read) = function[op].operands.first().copied() {
        let store = function.create(NewOp::reading(Pcode::Store, &[read, read]));
        function.insert_before(store, op).unwrap();
    }
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(2_000))]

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
