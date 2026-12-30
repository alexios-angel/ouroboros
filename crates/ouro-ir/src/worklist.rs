//! The operations still to be looked at, and the values.

use std::iter::{from_fn, successors};

use rustc_hash::FxHashSet;

use crate::function::{BlockId, Function, OpId, ValueId};

/// The operations still to be looked at in one pass over a function.
///
/// Every block has its turn, and in it every operation of the block, the first
/// first. What is put on the list meanwhile comes before the next turn, the last
/// put on first. An operation waits once at most, for its turn or on the list.
#[derive(Default)]
pub(crate) struct Worklist {
    /// What was put on the list, the next to be taken last.
    stack: Vec<OpId>,
    /// The operation of the block at hand that has the next turn.
    next: Option<OpId>,
    /// Whether an operation waits, on the list or for its turn in the block at
    /// hand, by its number.
    waits: Vec<bool>,
    /// Whether a block had its turn, by its number.
    had_its_turn: Vec<bool>,
}

impl Worklist {
    /// Begin a pass over a function.
    pub(crate) fn begin(&mut self, function: &Function) {
        self.had_its_turn.clear();
        self.had_its_turn.resize(function.blocks.len(), false);
    }

    /// It is a block's turn. Nothing in it is looked at for that alone.
    pub(crate) fn pass_over(&mut self, block: BlockId) {
        self.had_its_turn[block.index()] = true;
    }

    /// It is a block's turn, and that of each operation in it.
    pub(crate) fn enter(&mut self, function: &Function, block: BlockId) {
        self.pass_over(block);
        self.next = function[block].first_op;
        self.waits.resize(function.ops.len(), false);
        for op in function.ops_of(block) {
            self.waits[op.index()] = true;
        }
    }

    /// Put an operation on the list, unless it waits already.
    pub(crate) fn push(&mut self, function: &Function, op: OpId) {
        let had_its_turn = |block: BlockId| self.had_its_turn[block.index()];
        if !function[op].block.is_some_and(had_its_turn) {
            return;
        }
        if self.waits.len() <= op.index() {
            self.waits.resize(op.index() + 1, false);
        }
        if !std::mem::replace(&mut self.waits[op.index()], true) {
            self.stack.push(op);
        }
    }

    /// Take the next to be looked at, if any is left. Whatever is done to it
    /// must leave the operations after it in their places.
    pub(crate) fn pop(&mut self, function: &Function) -> Option<OpId> {
        let op = self.stack.pop().or(self.next)?;
        if self.next == Some(op) {
            self.next = function[op].next;
        }
        self.waits[op.index()] = false;
        Some(op)
    }
}

/// The operations of a function one after another, for one who changes it on
/// the way. Which comes next is settled when one is given: that one may be
/// taken out, and what is then put in before the next is not met.
pub(crate) struct Walk {
    next: Option<OpId>,
}

impl Walk {
    pub(crate) fn over(function: &Function) -> Self {
        let next = first_from(function, function.entry());
        Self { next }
    }

    pub(crate) fn next(&mut self, function: &Function) -> Option<OpId> {
        let op = self.next?;
        let given = &function[op];
        self.next = given
            .next
            .or_else(|| first_from(function, function[given.block?].next));
        Some(op)
    }
}

/// The first operation of a block, or of those after it where it has none.
fn first_from(function: &Function, block: Option<BlockId>) -> Option<OpId> {
    successors(block, |block| function[*block].next).find_map(|block| function[block].first_op)
}

impl Function {
    /// The operations of its blocks, in order.
    pub(crate) fn every_op(&self) -> impl Iterator<Item = OpId> {
        let mut walk = Walk::over(self);
        from_fn(move || walk.next(self))
    }
}

/// Values still to be looked at, each of them once. The last found is the
/// next.
#[derive(Default)]
pub(crate) struct Values {
    seen: FxHashSet<ValueId>,
    left: Vec<ValueId>,
}

impl Values {
    /// Look at these as well, but for those that were found before.
    pub(crate) fn add(&mut self, values: impl IntoIterator<Item = ValueId>) {
        let found = values.into_iter().filter(|value| self.seen.insert(*value));
        self.left.extend(found);
    }

    /// Whether a value was found, looked at or not.
    pub(crate) fn met(&self, value: ValueId) -> bool {
        self.seen.contains(&value)
    }
}

impl From<ValueId> for Values {
    fn from(first: ValueId) -> Self {
        let mut values = Self::default();
        values.add([first]);
        values
    }
}

impl Iterator for Values {
    type Item = ValueId;

    fn next(&mut self) -> Option<ValueId> {
        self.left.pop()
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Number;
    use ouro_core::Opcode::{Copy, IntNot};

    use super::*;
    use crate::function::TypeId;
    use crate::function::testing::Build;

    #[test]
    fn a_walk_meets_what_was_there_though_each_is_replaced() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        // The block in the middle holds nothing.
        let [_, last] = [build.block(&[]), build.block(&[])];
        for block in [entry, entry, last] {
            build.op(block, Copy, &[x], 0);
        }
        let mut function = build.done();
        let ops = function.ops_in_order();
        let mut walk = Walk::over(&function);
        for old in ops {
            assert_eq!(walk.next(&function), Some(old));
            let new = function.make(IntNot, &[x], function[x].ty);
            function.insert_before(new, old).unwrap();
            function.erase_op(old, true).unwrap();
        }
        assert_eq!(walk.next(&function), None);
        assert!(function.every_op().eq(function.ops_in_order()));
    }

    #[test]
    fn what_is_put_on_the_list_comes_before_the_next_turn() {
        let mut build = Build::new(&[32]);
        let blocks = [(); 3].map(|()| build.block(&[]));
        let [a, b] = [1, 2].map(|number| build.constant(blocks[0], number, 0));
        let c = build.constant(blocks[2], 3, 0);
        let mut function = build.done();
        let [a, b, c] = [a, b, c].map(|value| function.maker(value).unwrap());

        let mut list = Worklist::default();
        list.begin(&function);
        list.enter(&function, blocks[0]);
        assert_eq!(list.pop(&function), Some(a));
        // The last put on is the first taken. What waits for its turn keeps it.
        let [new, newer] =
            [4_u32, 5].map(|number| function.make_constant(TypeId::new(0), Number::from(number)));
        for op in [new, newer] {
            function.insert_before(op, b).unwrap();
        }
        for op in [new, b, c, newer, a, new] {
            list.push(&function, op);
        }
        assert_eq!(
            [(); 5].map(|()| list.pop(&function)),
            [Some(a), Some(newer), Some(new), Some(b), None]
        );
        // What had its turn may be put on again, and so may what is in a block
        // that was passed over.
        list.push(&function, b);
        assert_eq!(list.pop(&function), Some(b));
        list.pass_over(blocks[2]);
        assert_eq!(list.pop(&function), None);
        list.push(&function, c);
        assert_eq!(list.pop(&function), Some(c));
    }
}
