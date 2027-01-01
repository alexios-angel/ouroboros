//! Reading a function.

use std::ops::{Index, IndexMut};
use std::sync::OnceLock;

use ouro_core::number::Number;
use rustc_hash::FxHashMap;

use super::INDEX;
use super::spare::Lists;
use super::{
    Block, BlockId, Def, Due, Function, Op, OpId, Region, RegionId, TypeId, Use, UseId, Value,
    ValueId, Written,
};
use crate::kinds::{Kind, Pcode};
use crate::place::Place;
use crate::stop::Stop;

/// Lets a list of a [`Function`] be reached as `function[id]`.
macro_rules! indexed {
    ($id:ident, $field:ident, $item:ty) => {
        impl Index<$id> for Function {
            type Output = $item;

            fn index(&self, id: $id) -> &$item {
                &self.$field[id.index()]
            }
        }

        impl IndexMut<$id> for Function {
            fn index_mut(&mut self, id: $id) -> &mut $item {
                &mut self.$field[id.index()]
            }
        }
    };
}

indexed!(OpId, ops, Op);
indexed!(ValueId, values, Value);
indexed!(BlockId, blocks, Block);
indexed!(RegionId, regions, Region);
indexed!(UseId, uses, Use);

/// A list of readers or of branches, from the newest on.
pub struct Uses<'a> {
    uses: &'a [Use],
    at: Option<UseId>,
}

impl Iterator for Uses<'_> {
    type Item = Use;

    fn next(&mut self) -> Option<Use> {
        let found = self.uses[self.at?.index()];
        self.at = found.next;
        Some(found)
    }
}

/// The operations of a block, from the first on.
pub struct OpsOf<'a> {
    function: &'a Function,
    at: Option<OpId>,
}

impl Iterator for OpsOf<'_> {
    type Item = OpId;

    fn next(&mut self) -> Option<OpId> {
        let op = self.at?;
        self.at = self.function[op].next;
        Some(op)
    }
}

/// The blocks of a region, from the first on.
pub struct BlocksOf<'a> {
    function: &'a Function,
    at: Option<BlockId>,
}

impl Iterator for BlocksOf<'_> {
    type Item = BlockId;

    fn next(&mut self) -> Option<BlockId> {
        let block = self.at?;
        self.at = self.function[block].next;
        Some(block)
    }
}

impl Function {
    pub(crate) fn new(widths: Vec<i32>) -> Self {
        let mut type_of_width = FxHashMap::default();
        for (index, width) in widths.iter().enumerate() {
            if *width > 0 {
                type_of_width.entry(*width).or_insert(TypeId::new(index));
            }
        }
        let Lists {
            ops,
            values,
            blocks,
            uses,
        } = Lists::spare();
        Self {
            widths,
            ops,
            values,
            blocks,
            uses,
            knows_readers: true,
            regions: vec![Region::default()],
            written: Written::default(),
            erased_reads: 0,
            type_of_width,
            changes: 0,
            changed: None,
            maybe_dead: None,
            maybe_unwanted: Vec::new(),
            wanted: 0,
            searched: None,
            walked: OnceLock::new(),
            due: Due {
                narrow: true,
                repeats: true,
                loads: None,
                ways: true,
                ends: true,
                handed: None,
            },
            stack: None,
        }
    }

    /// The one result of an operation that has one.
    #[must_use]
    pub fn result(&self, op: OpId) -> ValueId {
        self[op].first_result
    }

    /// The values an operation makes, in order.
    pub fn results(&self, op: OpId) -> impl Iterator<Item = ValueId> + use<> {
        let first = self[op].first_result.0;
        (first..first + self[op].results).map(ValueId)
    }

    /// Whether two operations differ at most in which values they read,
    /// where they lead and where they came from.
    pub(crate) fn do_the_same(&self, left: OpId, right: OpId) -> bool {
        let (ours, theirs) = (&self[left], &self[right]);
        let types = |op: OpId| self.results(op).map(|result| self[result].ty);
        ours.kind == theirs.kind
            && ours.more == theirs.more
            && ours.operands.len() == theirs.operands.len()
            && ours.successors.len() == theirs.successors.len()
            && types(left).eq(types(right))
    }

    /// The readers of a value, newest first: `value.uses`.
    #[must_use]
    pub fn readers(&self, value: ValueId) -> Uses<'_> {
        Uses {
            uses: &self.uses,
            at: self[value].first_use,
        }
    }

    /// The branches that lead to a block, newest first: `block.uses`.
    pub(crate) fn branches_to(&self, block: BlockId) -> Uses<'_> {
        Uses {
            uses: &self.uses,
            at: self[block].first_use,
        }
    }

    /// Whether anything reads a value.
    #[must_use]
    pub fn is_read(&self, value: ValueId) -> bool {
        self[value].first_use.is_some()
    }

    /// `IRWithUses.has_one_use`.
    #[must_use]
    pub fn has_one_reader(&self, value: ValueId) -> bool {
        self[value]
            .first_use
            .is_some_and(|first| self[first].next.is_none())
    }

    /// The operations of a block, in order.
    #[must_use]
    pub fn ops_of(&self, block: BlockId) -> OpsOf<'_> {
        OpsOf {
            function: self,
            at: self[block].first_op,
        }
    }

    /// The blocks of the function's own region.
    #[must_use]
    pub fn blocks_in_order(&self) -> BlocksOf<'_> {
        self.blocks_of(RegionId::TOP)
    }

    /// The operations of those blocks, as they are now.
    #[must_use]
    pub fn ops_in_order(&self) -> Vec<OpId> {
        let blocks = self.blocks_in_order();
        blocks.flat_map(|block| self.ops_of(block)).collect()
    }

    /// Those of some [`sorts`](crate::kinds::sorts), in the same order. Only blocks that
    /// may hold one are gone through.
    pub(crate) fn all_of(&self, sorts: u8) -> Vec<OpId> {
        let blocks = self.blocks_in_order();
        blocks.flat_map(|block| self.all_in(block, sorts)).collect()
    }

    /// The same for one block.
    pub(crate) fn all_in(&self, block: BlockId, sorts: u8) -> impl Iterator<Item = OpId> {
        let of_these = move |op: &OpId| self[*op].kind.sort() & sorts != 0;
        let may_be = self[block].sorts & sorts != 0;
        debug_assert!(
            may_be || !self.ops_of(block).any(|op| of_these(&op)),
            "what came into a block was not noted"
        );
        let ops = may_be.then(|| self.ops_of(block)).into_iter().flatten();
        ops.filter(of_these)
    }

    /// The returns, each of which ends its block.
    pub(crate) fn exits(&self) -> Vec<OpId> {
        let ends = self.blocks_in_order().map(|block| self[block].last_op);
        let is_return = |op: &OpId| matches!(self[*op].kind, Kind::Pcode(Pcode::Return { .. }));
        ends.flatten().filter(is_return).collect()
    }

    /// What reads a register or a word of the stack as the caller left it, and which.
    /// It all stands in the first block.
    pub(crate) fn inputs(&self) -> Vec<(OpId, Place)> {
        let entry = self.entry().into_iter();
        let ops = entry.flat_map(|entry| self.ops_of(entry));
        let inputs = ops.filter_map(|op| match self[op].kind {
            Kind::Pcode(Pcode::Input { varnode }) => Some((op, varnode)),
            _ => None,
        });
        inputs.collect()
    }

    pub(crate) fn blocks_of(&self, region: RegionId) -> BlocksOf<'_> {
        BlocksOf {
            function: self,
            at: self[region].first_block,
        }
    }

    /// The block the function is entered by: the first of its own region.
    #[must_use]
    pub fn entry(&self) -> Option<BlockId> {
        self[RegionId::TOP].first_block
    }

    /// Where a block's last operation leads: `successors` of `passes/graph/dominance.py`.
    #[must_use]
    pub fn successors(&self, block: BlockId) -> &[BlockId] {
        match self[block].last_op {
            Some(last) => &self[last].successors,
            None => &[],
        }
    }

    /// The block that holds the operation whose region a block is in, when
    /// there is one: the function's own region has no such operation.
    pub(crate) fn block_around(&self, block: BlockId) -> Option<BlockId> {
        let holder = self[self[block].region?].holder?;
        self[holder].block
    }

    /// The block that makes a value, when it is in one: `_block_of` of
    /// `passes/graph/simplify_regions.py`.
    #[must_use]
    pub fn home(&self, value: ValueId) -> Option<BlockId> {
        match self[value].def {
            Def::Argument { block, .. } => Some(block),
            Def::Result { op, .. } => self[op].block,
        }
    }

    /// The operation that made a value, when one did.
    #[must_use]
    pub fn maker(&self, value: ValueId) -> Option<OpId> {
        match self[value].def {
            Def::Result { op, .. } => Some(op),
            Def::Argument { .. } => None,
        }
    }

    /// Whether a value is what a call gives.
    pub(crate) fn is_from_call(&self, value: ValueId) -> bool {
        let maker = self.maker(value);
        maker.is_some_and(|maker| self[maker].kind.is_call())
    }

    /// Whether a value is the stack pointer as the function is entered.
    pub(crate) fn is_stack_pointer(&self, value: ValueId) -> bool {
        let maker = self.maker(value).map(|maker| &self[maker].kind);
        matches!(maker, Some(Kind::Pcode(Pcode::Input { varnode })) if Some(*varnode) == self.stack)
    }

    /// The number a value is known to be, when a constant made it: `constant`
    /// of `dialects/pcode.py`.
    #[must_use]
    pub fn constant(&self, value: ValueId) -> Option<Number> {
        match self[self.maker(value)?].kind {
            Kind::Pcode(Pcode::Const { value }) => Some(value),
            _ => None,
        }
    }

    /// How many bytes wide a value is: `size_of` of `dialects/pcode.py`, which
    /// fails for a type that is no integer.
    pub(crate) fn size_of(&self, value: ValueId) -> Result<u32, Stop> {
        let width = self.widths[self[value].ty.index()];
        if width <= 0 {
            return Err(Stop::NotRepeated(
                "the size of a value that is no plain integer",
            ));
        }
        Ok((width as u32).div_ceil(8))
    }

    /// The type of a value `size` bytes wide: `int_type` of `dialects/pcode.py`.
    ///
    /// A size is always that of a value that is there, or smaller, so eight
    /// times it is a width that was written as an `i32` or would have been.
    pub(crate) fn int_type(&mut self, size: u32) -> TypeId {
        self.type_of_width((size * 8) as i32)
    }

    /// The plain integer type `width` bits wide.
    pub(crate) fn type_of_width(&mut self, width: i32) -> TypeId {
        if let Some(found) = self.type_of_width.get(&width) {
            return *found;
        }
        let made = TypeId::new(self.widths.len());
        self.widths.push(width);
        self.type_of_width.insert(width, made);
        made
    }

    /// The type `index`.
    pub(crate) fn index_type(&mut self) -> TypeId {
        self.type_of_width(INDEX)
    }

    /// Whether an operation is part of the function.
    pub(crate) fn is_in_a_block(&self, op: OpId) -> bool {
        self[op].block.is_some()
    }
}

#[cfg(test)]
mod tests {
    use crate::function::testing::one_block;
    use crate::function::{NewOp, TypeId};
    use crate::kinds::{Pcode, sorts};

    #[test]
    fn what_came_into_a_block_is_found_there() {
        let (mut function, first, address) = one_block();
        let second = function.append_block(&[]);
        let load = function.make(Pcode::Load, &[address], TypeId::new(0));
        let store = function.create(NewOp::reading(Pcode::Store, &[address, address]));
        function.add_last(first, load);
        function.add_last(first, store);
        let in_memory = sorts::LOADS | sorts::STORES;
        assert_eq!(function.all_of(in_memory), [load, store]);
        assert_eq!(function.all_of(sorts::CALLS), []);

        // One goes to another block, and then it is something else.
        function.detach_op(load);
        function.add_last(second, load);
        assert_eq!(function.all_of(in_memory), [store, load]);
        let userop = "return_address".into();
        function.becomes(load, Pcode::CallOther { userop }.into());
        assert_eq!(function.all_of(sorts::LOADS), []);
        assert_eq!(function.all_of(sorts::SYSTEM_CALLS), [load]);
    }

    #[test]
    fn a_new_width_is_a_new_type_once() {
        let (mut function, _, argument) = one_block();
        assert_eq!(function.int_type(4), TypeId::new(0));
        let wide = function.int_type(8);
        assert_eq!(wide, TypeId::new(1));
        assert_eq!(function.int_type(8), wide);
        assert_eq!(function.size_of(argument), Ok(4));
    }
}
