//! The operations to look at again, fed by every change: `_Rewriter` of
//! `passes/graph/loop_guards.py`, which is MLIR's greedy driver.
//!
//! The order the patterns fire in decides what is left of a function, and
//! the order comes from this list. So every change is made through the
//! rewriter, which puts what the change touched back on the list, as the
//! Python does and in its order.

use std::collections::hash_map::Entry;

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use super::{UNEVEN, erase, safe_while_inputs};
use crate::Stop;
use crate::function::{BlockId, Function, OpId, RegionId, Use, ValueId};
use crate::kinds::Scf;
use crate::nested::{check_lifted, is_trivially_dead, walk};

/// MLIR's default: a rewriting that still changes the function after this
/// many sweeps has failed.
const MAX_SWEEPS: usize = 10;

/// A function, and the operations of it that are to be looked at again.
pub(super) struct Rewriter<'a> {
    pub(super) function: &'a mut Function,
    /// The operations to look at, the next one last. One that was erased
    /// while it waited leaves a gap.
    stack: Vec<Option<OpId>>,
    /// Where each operation that waits is in the stack.
    position: FxHashMap<OpId, usize>,
}

impl<'a> Rewriter<'a> {
    pub(super) fn new(function: &'a mut Function) -> Self {
        Self {
            function,
            stack: Vec::new(),
            position: FxHashMap::default(),
        }
    }

    /// `touch`: have an operation wait to be looked at, and after it the
    /// operations around it. One in no block, or in a region that is not the
    /// function's, is left out with all around it.
    pub(super) fn touch(&mut self, op: OpId) {
        let mut chain: SmallVec<[OpId; 8]> = SmallVec::new();
        let mut at = op;
        loop {
            chain.push(at);
            let Some(region) = self.function.region_around(at) else {
                return;
            };
            if region == RegionId::TOP {
                break;
            }
            let Some(holder) = self.function[region].holder else {
                return;
            };
            at = holder;
        }
        for each in chain {
            if let Entry::Vacant(place) = self.position.entry(each) {
                place.insert(self.stack.len());
                self.stack.push(Some(each));
            }
        }
    }

    /// `_pop`: the operation that waited last, or none when none waits.
    fn pop(&mut self) -> Option<OpId> {
        loop {
            // A gap is where an operation was erased while it waited.
            if let Some(op) = self.stack.pop()? {
                self.position.remove(&op);
                return Some(op);
            }
        }
    }

    /// `_touch_definers`: have what made the operands of a dying operation
    /// wait, unless three or more operations read the operand. One or two
    /// readers are the ones a pattern is likely waiting on.
    fn touch_definers(&mut self, op: OpId) {
        for operand in self.function[op].operands.clone() {
            let Some(definer) = self.function.maker(operand) else {
                continue;
            };
            // The operations that read it besides the dying one, up to two.
            let mut others: SmallVec<[OpId; 2]> = SmallVec::new();
            for reader in self.function.readers(operand) {
                if reader.op != op && !others.contains(&reader.op) {
                    others.push(reader.op);
                    if others.len() == 2 {
                        break;
                    }
                }
            }
            if others.len() < 2 {
                self.touch(definer);
            }
        }
    }

    /// `erase`: take an operation away, what it holds first and from the
    /// last on. Nothing may read it any more.
    pub(super) fn erase(&mut self, op: OpId) -> Result<(), Stop> {
        for region in self.function[op].regions.clone().into_iter().rev() {
            // A region has one block at the most here, and nothing leads on
            // from it.
            let Some(block) = self.function[region].first_block else {
                continue;
            };
            let inner: Vec<OpId> = self.function.ops_of(block).collect();
            for inner in inner.into_iter().rev() {
                self.erase(inner)?;
            }
        }
        self.touch_definers(op);
        if let Some(index) = self.position.remove(&op) {
            self.stack[index] = None;
        }
        erase(self.function, op)
    }

    /// `replace_uses`: have the readers of `old` read `new`, the newest
    /// reader first, and wait to be looked at. With `only`, just the readers
    /// inside that region.
    pub(super) fn replace_uses(&mut self, old: ValueId, new: ValueId, only: Option<RegionId>) {
        let readers: SmallVec<[Use; 8]> = self.function.readers(old).collect();
        for reader in readers {
            if only.is_none_or(|region| self.function.is_inside(reader.op, region)) {
                self.function
                    .set_operand(reader.op, reader.index as usize, new);
                self.touch(reader.op);
            }
        }
    }

    /// `replace`: have what read each result of an operation read the value
    /// given for it, where one is given, and take the operation away.
    pub(super) fn replace(&mut self, op: OpId, values: &[Option<ValueId>]) -> Result<(), Stop> {
        let results: Vec<ValueId> = self.function.results(op).collect();
        if results.len() != values.len() {
            return Err(UNEVEN);
        }
        for (result, value) in results.into_iter().zip(values) {
            if let Some(value) = value {
                self.replace_uses(result, *value, None);
            }
        }
        self.erase(op)
    }

    /// `insert_before`: put a new operation before `anchor`, to be looked at.
    pub(super) fn insert_before(&mut self, op: OpId, anchor: OpId) -> Result<(), Stop> {
        self.function.insert_before(op, anchor)?;
        self.touch(op);
        Ok(())
    }

    /// `inline_block`: move the operations of `source` before `anchor` in
    /// `into`, or to its end when there is no anchor, with `values` standing
    /// in for what `source` takes. `source` is left in no region.
    pub(super) fn inline_block(
        &mut self,
        source: BlockId,
        into: BlockId,
        anchor: Option<OpId>,
        values: &[ValueId],
    ) -> Result<(), Stop> {
        let arguments = self.function[source].args.clone();
        if arguments.len() != values.len() {
            return Err(UNEVEN);
        }
        if anchor.is_some_and(|anchor| self.function[anchor].block != Some(into)) {
            return Err(Stop::NotRepeated(
                "operations are moved before one in another block",
            ));
        }
        for (argument, value) in arguments.into_iter().zip(values) {
            self.replace_uses(argument, *value, None);
        }
        let moved: Vec<OpId> = self.function.ops_of(source).collect();
        for op in moved {
            self.function.detach_op(op);
            match anchor {
                Some(anchor) => self.function.insert_before(op, anchor)?,
                None => self.function.add_last(into, op),
            }
            self.touch(op);
        }
        self.function.detach_block(source);
        Ok(())
    }

    /// `run`: sweep over the function until a sweep changes nothing. In a
    /// sweep every operation is looked at, the last first and one inside
    /// another before it, and whatever a change touches is looked at again.
    pub(super) fn run(&mut self) -> Result<(), Stop> {
        for _ in 0..MAX_SWEEPS {
            // The Python erases the blocks nothing reaches here. There are
            // none where every region is one block, which is checked.
            check_lifted(self.function)?;
            self.stack.clear();
            self.position.clear();
            for op in walk(self.function, RegionId::TOP, true) {
                self.touch(op);
            }
            let mut changed = false;
            while let Some(op) = self.pop() {
                if is_trivially_dead(self.function, op)? {
                    self.erase(op)?;
                    changed = true;
                } else if self.function[op].kind == Scf::While
                    && safe_while_inputs(self.function, op)?
                {
                    changed |= self.rewrite(op)?;
                }
            }
            if !changed {
                return Ok(());
            }
        }
        Err(Stop::NotRepeated("the loops still change after ten sweeps"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::text;
    use crate::kinds::Pcode;
    use crate::loop_guards::testing::{WORD, begun, ended};
    use crate::nested::testing::{add, region, value};
    use ouro_core::Opcode::IntAdd;

    /// A function with a sum, an `scf.if` whose one arm holds a sum and a
    /// store of it, and a store after it: the function, and those four
    /// operations and the `scf.if`.
    fn nested() -> (Function, [OpId; 5]) {
        let (mut function, entry, given, flag) = begun();
        let outer = value(&mut function, entry, IntAdd, &[given, given], WORD);
        let (arm, inside) = region(&mut function, &[]);
        let inner = value(&mut function, inside, IntAdd, &[outer, outer], WORD);
        let stored = add(
            &mut function,
            inside,
            Pcode::Store,
            &[inner, inner],
            &[],
            &[],
        );
        add(&mut function, inside, Scf::Yield, &[], &[], &[]);
        let (other, empty) = region(&mut function, &[]);
        add(&mut function, empty, Scf::Yield, &[], &[], &[]);
        let held = add(&mut function, entry, Scf::If, &[flag], &[], &[arm, other]);
        let last = add(
            &mut function,
            entry,
            Pcode::Store,
            &[outer, outer],
            &[],
            &[],
        );
        ended(&mut function, entry);
        let (outer, inner) = (
            function.maker(outer).unwrap(),
            function.maker(inner).unwrap(),
        );
        (function, [outer, inner, stored, held, last])
    }

    /// The operations that wait, the next one first.
    fn waiting(rewriter: &Rewriter<'_>) -> Vec<OpId> {
        rewriter.stack.iter().rev().flatten().copied().collect()
    }

    #[test]
    fn an_operation_waits_with_those_around_it_after_it() {
        let (mut function, [outer, inner, stored, held, _]) = nested();
        let mut rewriter = Rewriter::new(&mut function);
        rewriter.touch(stored);
        // The operation itself went on first, so it is looked at last.
        assert_eq!(waiting(&rewriter), [held, stored]);
        // What waits already keeps its place.
        rewriter.touch(inner);
        rewriter.touch(outer);
        rewriter.touch(held);
        assert_eq!(waiting(&rewriter), [outer, inner, held, stored]);
        assert_eq!(rewriter.pop(), Some(outer));
        assert_eq!(rewriter.pop(), Some(inner));
        // Looked at, it can wait again.
        rewriter.touch(inner);
        assert_eq!(waiting(&rewriter), [inner, held, stored]);
    }

    #[test]
    fn an_operation_in_no_block_does_not_wait() {
        let (mut function, [_, inner, stored, held, _]) = nested();
        let mut rewriter = Rewriter::new(&mut function);
        rewriter.function.detach_op(held);
        // Neither does what it holds: the way up ends in no region.
        rewriter.touch(held);
        rewriter.touch(stored);
        rewriter.touch(inner);
        assert!(waiting(&rewriter).is_empty());
        assert_eq!(rewriter.pop(), None);
    }

    #[test]
    fn what_a_dying_operation_read_waits_when_few_read_it() {
        // The store in the arm is the sum's only reader besides itself.
        let (mut function, [outer, inner, stored, held, _]) = nested();
        let mut rewriter = Rewriter::new(&mut function);
        rewriter.touch_definers(stored);
        assert_eq!(waiting(&rewriter), [held, inner]);
        // The inner sum reads the outer one, and so does the last store:
        // one other reader, and the outer sum waits.
        let mut rewriter = Rewriter::new(&mut function);
        rewriter.touch_definers(inner);
        assert_eq!(waiting(&rewriter), [outer]);
        // With a third operation reading it, it does not.
        let read = rewriter.function.result(outer);
        let entry = rewriter.function[held].block.unwrap();
        add(
            rewriter.function,
            entry,
            Pcode::Store,
            &[read, read],
            &[],
            &[],
        );
        let mut rewriter = Rewriter::new(&mut function);
        rewriter.touch_definers(inner);
        assert!(waiting(&rewriter).is_empty());
    }

    #[test]
    fn an_erased_operation_goes_with_what_it_holds_and_waits_no_more() {
        let (mut function, [outer, inner, stored, held, last]) = nested();
        let flag = function.maker(function[held].operands[0]).unwrap();
        let mut rewriter = Rewriter::new(&mut function);
        rewriter.touch(stored);
        rewriter.touch(last);
        rewriter.erase(held).unwrap();
        // The store in it waited and is gone. What it read was the inner
        // sum, which waited for a moment and went too. The outer sum, which
        // that one read, waits now: the last store is its one other reader.
        // So does what made the flag, which nothing reads any more.
        assert_eq!(waiting(&rewriter), [flag, outer, last]);
        assert_eq!(rewriter.pop(), Some(flag));
        assert_eq!(rewriter.pop(), Some(outer));
        assert_eq!(rewriter.pop(), Some(last));
        assert_eq!(rewriter.pop(), None);
        assert!(!function.is_in_a_block(inner) && !function.is_in_a_block(stored));
        assert_eq!(
            text(&function),
            ["^0(v0): v1 = bool(v0); v2 = INT_ADD(v0, v0); store(v2, v2); other0()"]
        );
    }

    #[test]
    fn readers_move_newest_first_and_wait() {
        let (mut function, [outer, inner, _, held, last]) = nested();
        let read = function.result(outer);
        let given = function[function[outer].block.unwrap()].args[0];
        let mut rewriter = Rewriter::new(&mut function);
        // Only the reader inside the arm.
        let arm = rewriter.function[held].regions[0];
        rewriter.replace_uses(read, given, Some(arm));
        assert_eq!(waiting(&rewriter), [held, inner]);
        assert_eq!(rewriter.function[inner].operands[..], [given, given]);
        assert_eq!(rewriter.function[last].operands[..], [read, read]);
        // The sum's second operand moved first and its first after it,
        // which is so the newest reader of what they read now.
        let newest: Vec<(OpId, u32)> = rewriter
            .function
            .readers(given)
            .map(|reader| (reader.op, reader.index))
            .take(2)
            .collect();
        assert_eq!(newest, [(inner, 0), (inner, 1)]);
    }

    #[test]
    fn a_block_is_emptied_into_another() {
        let (mut function, [_, inner, stored, held, last]) = nested();
        let arm = function[held].regions[0];
        let inside = function.only_block(arm).unwrap();
        let entry = function[held].block.unwrap();
        let mut rewriter = Rewriter::new(&mut function);
        // A block that takes nothing is given nothing.
        assert_eq!(
            rewriter.inline_block(inside, entry, Some(last), &[ValueId(0)]),
            Err(UNEVEN)
        );
        // An anchor has to be in the block that is moved into.
        assert!(
            rewriter
                .inline_block(inside, entry, Some(inner), &[])
                .is_err()
        );
        let ending = rewriter.function[inside].last_op.unwrap();
        rewriter.erase(ending).unwrap();
        rewriter.stack.clear();
        rewriter.position.clear();
        rewriter
            .inline_block(inside, entry, Some(last), &[])
            .unwrap();
        // They are at the top now, so nothing around them waits with them.
        assert_eq!(waiting(&rewriter), [stored, inner]);
        assert_eq!(rewriter.function[arm].first_block, None);
        assert_eq!(rewriter.function[inner].next, Some(stored));
        assert_eq!(rewriter.function[stored].next, Some(last));
    }
}
