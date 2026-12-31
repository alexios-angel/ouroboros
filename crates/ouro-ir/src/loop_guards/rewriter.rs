//! The operations to look at again, fed by every change: the worklist of
//! MLIR's mlir/lib/Transforms/Utils/GreedyPatternRewriteDriver.cpp.
//!
//! The order the patterns fire in decides what is left of a function, and
//! the order comes from this list. So every change is made through the
//! rewriter, which puts what the change touched back on the list.

use std::collections::hash_map::Entry;

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use super::{UNEVEN, safe_while_inputs};
use crate::Stop;
use crate::function::{BlockId, Function, OpId, RegionId, Use, ValueId};
use crate::kinds::Scf;
use crate::nested::{is_trivially_dead, walk, walk_from};

/// MLIR's default: a rewriting that still changes the function after this
/// many sweeps has failed.
const MAX_SWEEPS: usize = 10;

/// Where in a function operations are put.
#[derive(Clone, Copy)]
pub(super) struct Spot {
    pub(super) block: BlockId,
    /// The operation of the block they come before. With none they come last.
    pub(super) before: Option<OpId>,
}

impl Spot {
    /// After all that is in a block.
    pub(super) const fn end_of(block: BlockId) -> Self {
        Self {
            block,
            before: None,
        }
    }
}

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

    /// Have an operation wait to be looked at, and after it the operations
    /// around it. One in no block, or in a region that is not the function's,
    /// is left out with all around it.
    pub(super) fn touch(&mut self, op: OpId) {
        for each in self.way_up(op).into_iter().flatten() {
            if let Entry::Vacant(place) = self.position.entry(each) {
                place.insert(self.stack.len());
                self.stack.push(Some(each));
            }
        }
    }

    /// An operation and those around it, from the inside out. None where the
    /// last of them is not in the function's own region.
    fn way_up(&self, op: OpId) -> Option<SmallVec<[OpId; 8]>> {
        let mut chain: SmallVec<[OpId; 8]> = SmallVec::new();
        let mut at = op;
        loop {
            chain.push(at);
            let region = self.function.region_around(at)?;
            if region == RegionId::TOP {
                return Some(chain);
            }
            at = self.function[region].holder?;
        }
    }

    /// The operation that waited last, or none when none waits.
    fn pop(&mut self) -> Option<OpId> {
        loop {
            // A gap is where an operation was erased while it waited.
            if let Some(op) = self.stack.pop()? {
                self.position.remove(&op);
                return Some(op);
            }
        }
    }

    /// Have what made the operands of a dying operation wait, unless three
    /// or more operations read the operand. One or two readers are the ones a
    /// pattern is likely waiting on.
    fn touch_definers(&mut self, op: OpId) {
        for operand in self.function[op].operands.clone() {
            let Some(definer) = self.function.maker(operand) else {
                continue;
            };
            let readers = self.function.readers(operand).map(|reader| reader.op);
            let mut others = readers.filter(|reader| *reader != op);
            let first = others.next();
            if others.all(|other| Some(other) == first) {
                self.touch(definer);
            }
        }
    }

    /// Take an operation away, what it holds first and from the last on.
    /// Nothing may read it any more.
    pub(super) fn erase(&mut self, op: OpId) -> Result<(), Stop> {
        let all = walk_from(self.function, std::iter::once(op), false);
        for op in all.into_iter().rev() {
            self.touch_definers(op);
            if let Some(index) = self.position.remove(&op) {
                self.stack[index] = None;
            }
            self.function.erase(op)?;
        }
        Ok(())
    }

    /// Have the readers of `old` read `new`, the newest reader first, and
    /// wait to be looked at.
    pub(super) fn replace_uses(&mut self, old: ValueId, new: ValueId) {
        let readers: SmallVec<[Use; 8]> = self.function.readers(old).collect();
        self.have_read(&readers, new);
    }

    /// The readers of a value that are anywhere within a region.
    pub(super) fn readers_inside(&self, value: ValueId, region: RegionId) -> SmallVec<[Use; 8]> {
        let readers = self.function.readers(value);
        readers
            .filter(|reader| self.function.is_inside(reader.op, region))
            .collect()
    }

    /// Have these operands be `new`, and what reads them wait to be looked at.
    pub(super) fn have_read(&mut self, readers: &[Use], new: ValueId) {
        for reader in readers {
            self.function
                .set_operand(reader.op, reader.index as usize, new);
            self.touch(reader.op);
        }
    }

    /// Have what read each result of an operation read the value given for
    /// it, where one is given, and take the operation away.
    pub(super) fn replace(&mut self, op: OpId, values: &[Option<ValueId>]) -> Result<(), Stop> {
        let results: Vec<ValueId> = self.function.results(op).collect();
        if results.len() != values.len() {
            return Err(UNEVEN);
        }
        for (result, value) in results.into_iter().zip(values) {
            if let Some(value) = value {
                self.replace_uses(result, *value);
            }
        }
        self.erase(op)
    }

    /// Put a new operation before `anchor`, to be looked at.
    pub(super) fn insert_before(&mut self, op: OpId, anchor: OpId) -> Result<(), Stop> {
        self.function.insert_before(op, anchor)?;
        self.touch(op);
        Ok(())
    }

    /// Have what reads each value that a block takes read the one given for it.
    pub(super) fn give(&mut self, block: BlockId, values: &[ValueId]) -> Result<(), Stop> {
        let arguments = self.function[block].args.clone();
        if arguments.len() != values.len() {
            return Err(UNEVEN);
        }
        for (argument, value) in arguments.into_iter().zip(values) {
            self.replace_uses(argument, *value);
        }
        Ok(())
    }

    /// Move the operations of `source` to a spot, to be looked at. `source` is
    /// left in no region.
    pub(super) fn empty_into(&mut self, source: BlockId, spot: Spot) -> Result<(), Stop> {
        let Spot { block, before } = spot;
        if before.is_some_and(|anchor| self.function[anchor].block != Some(block)) {
            return Err(Stop::NotRepeated(
                "operations are moved before one in another block",
            ));
        }
        let moved: Vec<OpId> = self.function.ops_of(source).collect();
        for op in moved {
            self.function.detach_op(op);
            match before {
                Some(anchor) => self.function.insert_before(op, anchor)?,
                None => self.function.add_last(block, op),
            }
            self.touch(op);
        }
        self.function.detach_block(source);
        Ok(())
    }

    /// Sweep over the function until a sweep changes nothing.
    pub(super) fn run(&mut self) -> Result<(), Stop> {
        for _ in 0..MAX_SWEEPS {
            if !self.sweep()? {
                return Ok(());
            }
        }
        Err(Stop::NotRepeated("the loops still change after ten sweeps"))
    }

    /// Look at every operation, the last first and one inside another before
    /// it, and again at whatever a change touches. True if something changed.
    fn sweep(&mut self) -> Result<bool, Stop> {
        self.stack.clear();
        self.position.clear();
        for op in walk(self.function, RegionId::TOP, true) {
            self.touch(op);
        }
        let mut changed = false;
        while let Some(op) = self.pop() {
            changed |= self.look_at(op)?;
        }
        Ok(changed)
    }

    /// Take an operation away that nothing needs, and try the patterns on a
    /// loop. True if something changed.
    fn look_at(&mut self, op: OpId) -> Result<bool, Stop> {
        if is_trivially_dead(self.function, op) {
            self.erase(op)?;
            return Ok(true);
        }
        let is_loop = self.function[op].kind == Scf::While;
        Ok(is_loop && safe_while_inputs(self.function, op)? && self.rewrite(op)?)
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
        rewriter.have_read(&rewriter.readers_inside(read, arm), given);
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
        assert_eq!(rewriter.give(inside, &[ValueId(0)]), Err(UNEVEN));
        assert_eq!(rewriter.give(inside, &[]), Ok(()));
        // An anchor has to be in the block that is moved into.
        let before = |anchor| Spot {
            block: entry,
            before: Some(anchor),
        };
        assert!(rewriter.empty_into(inside, before(inner)).is_err());
        rewriter
            .erase(rewriter.function[inside].last_op.unwrap())
            .unwrap();
        rewriter.stack.clear();
        rewriter.position.clear();
        rewriter.empty_into(inside, before(last)).unwrap();
        // They are at the top now, so nothing around them waits with them.
        assert_eq!(waiting(&rewriter), [stored, inner]);
        assert_eq!(rewriter.function[arm].first_block, None);
        assert_eq!(rewriter.function[inner].next, Some(stored));
        assert_eq!(rewriter.function[stored].next, Some(last));
    }
}
