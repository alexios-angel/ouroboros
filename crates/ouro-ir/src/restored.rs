//! Registers that were put back before a call.
//!
//! A register for an argument that is as the function found it may be just
//! left over from before, and says nothing of what a call passes. But where an
//! earlier call may have changed it, somebody put the old value back, and
//! nobody does that but to pass it.

use rustc_hash::FxHashMap;

use crate::conventions::Conventions;
use crate::function::{BlockId, Function, OpId};
use crate::kinds::{Kind, Pcode, sorts};
use crate::ssa::{Changes, leaves};

/// Some of the registers for whole numbers that arguments come in, one bit for
/// each.
type Registers = u32;

/// For each call, the registers for arguments that an earlier one may have
/// changed, on some way from the entry of the function.
#[derive(Default)]
pub(crate) struct Restored(FxHashMap<OpId, Registers>);

impl Restored {
    /// What holds before the calls of a function are cut down.
    pub fn of(function: &Function, conventions: &Conventions, changes: &Changes) -> Self {
        let search = Search {
            function,
            conventions,
            changes,
        };
        let mut found = Self::default();
        for (block, before) in search.settle() {
            search.go_through(block, before, |call, before| {
                found.0.insert(call, before);
            });
        }
        found
    }

    /// Whether an earlier call may have changed the register for the whole
    /// number of this index.
    pub fn is_after_change(&self, call: OpId, index: usize) -> bool {
        self.0
            .get(&call)
            .is_some_and(|before| before >> index & 1 != 0)
    }
}

struct Search<'a> {
    function: &'a Function,
    conventions: &'a Conventions,
    changes: &'a Changes,
}

impl Search<'_> {
    /// The registers that a call may change. None for what is no call.
    fn changed_by(&self, op: OpId) -> Option<Registers> {
        let target = match &self.function[op].kind {
            Kind::Pcode(Pcode::Call { target, .. }) => Some(*target),
            Kind::Pcode(Pcode::CallInd { .. }) => None,
            _ => return None,
        };
        let registers = self.conventions.integers.iter().enumerate();
        let changed = registers.filter(|(_, place)| !leaves(target, **place, self.changes));
        Some(changed.fold(0, |all, (index, _)| all | 1 << index))
    }

    /// Tell of each call of a block what was changed before it, by what was
    /// where the block starts. Gives what is changed where it ends.
    fn go_through(
        &self,
        block: BlockId,
        mut before: Registers,
        mut tell: impl FnMut(OpId, Registers),
    ) -> Registers {
        for op in self.function.all_in(block, sorts::CALLS) {
            if let Some(changed) = self.changed_by(op) {
                tell(op, before);
                before |= changed;
            }
        }
        before
    }

    /// What was changed on some way to where each block starts.
    fn settle(&self) -> FxHashMap<BlockId, Registers> {
        let entry = self.function.entry();
        let mut found: FxHashMap<_, _> = entry.map(|entry| (entry, 0)).into_iter().collect();
        let mut work: Vec<_> = entry.into_iter().collect();
        while let Some(block) = work.pop() {
            let after = self.go_through(block, found[&block], |_, _| ());
            let mut reached = self.function.successors(block).to_vec();
            reached.retain(|next| {
                let known = found.get(next).copied();
                let all = known.unwrap_or_default() | after;
                found.insert(*next, all);
                known != Some(all)
            });
            work.extend(reached);
        }
        found
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::Build;
    use crate::testing::{conventions, register};

    /// Whether the two registers for arguments may have been changed before
    /// each call of a function that calls 0x2000 round a loop, and 0x3000
    /// after it.
    fn changed(changes: &Changes) -> Vec<[bool; 2]> {
        let mut build = Build::new(&[64]);
        let first = build.block(&[]);
        let (round, last) = (build.block(&[]), build.block(&[]));
        let call = |build: &mut Build, block, target| {
            let kind = Pcode::call(target).with_registers(&[], &[]);
            build.noted(block, (kind, None), &[], &[], &[])
        };
        let test = build.constant(first, 1, 0);
        let mut calls = vec![call(&mut build, first, 0x1000)];
        build.branch(first, round, &[]);
        calls.push(call(&mut build, round, 0x2000));
        build.split(round, test, (round, &[]), (last, &[]));
        calls.push(call(&mut build, last, 0x3000));
        build.noted(last, (Pcode::RETURN, None), &[], &[], &[]);
        let restored = Restored::of(&build.done(), &conventions(), changes);
        let of = |call| [0, 1].map(|index| restored.is_after_change(call, index));
        calls.into_iter().map(of).collect()
    }

    #[test]
    fn what_a_call_on_the_way_may_change_was_put_back() {
        assert_eq!(conventions().integers, [register(0, 8), register(8, 8)]);
        let none = [false; 2];
        // Nobody knows what the calls change, so it is all.
        assert_eq!(changed(&Changes::default()), [none, [true; 2], [true; 2]]);
        // The first two leave the registers alone, but for the second one,
        // which is changed round the loop.
        let mut changes = Changes::default();
        changes.insert(0x1000, Some(vec![]));
        assert_eq!(changed(&changes), [none, [true; 2], [true; 2]]);
        changes.insert(0x2000, Some(vec![(8, 12)]));
        assert_eq!(changed(&changes), [none, [false, true], [false, true]]);
        // What one of them changes stays so after the next.
        changes.insert(0x1000, Some(vec![(0, 8)]));
        assert_eq!(changed(&changes), [none, [true; 2], [true; 2]]);
    }
}
