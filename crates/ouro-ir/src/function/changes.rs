//! Changing what operations read and where they lead, and taking away what is not wanted.

use ouro_core::Opcode::SubPiece;
use smallvec::SmallVec;

use super::links::{add_use, remove_use};
use super::{BlockId, Def, Function, OpId, RegionId, TypeId, Use, ValueId};
use crate::stop::Stop;

impl Function {
    /// `op.operands[index] = value`: the operand keeps its place among its
    /// operation's, leaves the old value's readers and becomes the newest
    /// reader of the new one. One that was erased reads nothing any more.
    pub(crate) fn set_operand(&mut self, op: OpId, index: usize, value: ValueId) {
        let Some(slot) = self[op].operand_uses.at(index) else {
            return;
        };
        let old = std::mem::replace(&mut self[op].operands[index], value);
        self.unread(old, slot);
        self.read(value, slot);
        self.reads_anew(op);
    }

    /// Remember an operation that reads something else than before, if it is one
    /// the rules look at.
    fn reads_anew(&mut self, op: OpId) {
        self.may_repeat(op);
        self.due.handed |= !self[op].successors.is_empty();
        let Some(opcode) = self[op].kind.opcode() else {
            return;
        };
        // Which part of an argument it reads may have become plain.
        self.due.narrow |= opcode == SubPiece;
        self.changes += 1;
        if let Some(changed) = &mut self.changed
            && changed.last() != Some(&op)
        {
            changed.push(op);
        }
    }

    /// `op.set_operands(new)`: every old operand stops reading, the first
    /// first, and then every new one starts, the first first.
    pub(crate) fn set_operands(&mut self, op: OpId, new: &[ValueId]) {
        let fresh = self.new_uses(op, new.len());
        let old = std::mem::take(&mut self[op].operands);
        for (value, slot) in old.iter().zip(self[op].operand_uses.iter()) {
            self.unread(*value, slot);
        }
        for (value, slot) in new.iter().zip(fresh.iter()) {
            self.read(*value, slot);
        }
        self[op].operands = SmallVec::from_slice(new);
        self[op].operand_uses = fresh;
        self.reads_anew(op);
    }

    /// `old.replace_all_uses_with(new)`: the readers of `old`, newest first,
    /// each become the newest reader of `new`.
    pub(crate) fn replace_all_uses_with(&mut self, old: ValueId, new: ValueId) {
        if old == new {
            return;
        }
        while let Some(newest) = self[old].first_use {
            let Use { op, index, .. } = self[newest];
            self.set_operand(op, index as usize, new);
        }
    }

    /// `old.replace_uses_with_if(new, wanted)`: the readers of `old` as they
    /// stand when this begins, newest first; each that `wanted` says yes to
    /// becomes the newest reader of `new`.
    pub(crate) fn replace_uses_with_if(
        &mut self,
        old: ValueId,
        new: ValueId,
        mut wanted: impl FnMut(&Self, Use) -> bool,
    ) {
        let readers: SmallVec<[Use; 8]> = self.readers(old).collect();
        for reader in readers {
            if wanted(self, reader) {
                self.set_operand(reader.op, reader.index as usize, new);
            }
        }
    }

    /// `op.successors[index] = block`.
    pub(crate) fn set_successor(&mut self, op: OpId, index: usize, block: BlockId) {
        self.leads_anew();
        let Some(slot) = self[op].successor_uses.at(index) else {
            return;
        };
        let old = self[op].successors[index];
        remove_use(
            &mut self.blocks[old.index()].first_use,
            &mut self.uses,
            slot,
        );
        add_use(
            &mut self.blocks[block.index()].first_use,
            &mut self.uses,
            slot,
        );
        self[op].successors[index] = block;
        self.leads_there_no_more(op, old);
        // What it hands on is taken by the other block now.
        for at in 0..self[op].operands.len() {
            self.may_be_unwanted(self[op].operands[at]);
        }
    }

    /// `Rewriter.replace_op(old, new)`: an operation in no block takes the
    /// place of one that is in one, and what read the old results reads the
    /// new ones, the first for the first.
    pub(crate) fn replace_op(&mut self, old: OpId, new: OpId) -> Result<(), Stop> {
        self.insert_before(new, old)?;
        for (was, is) in self.results(old).zip(self.results(new)) {
            self.replace_all_uses_with(was, is);
        }
        self.erase_op(old, true)
    }

    /// `op.drop_all_references()`: it stops reading its operands, the first
    /// first, and stops leading to its successors. So does every operation in
    /// the regions it holds, which are let go of with it.
    fn drop_references(&mut self, op: OpId) {
        self.drop_own_references(op);
        if self[op].regions.is_empty() {
            return;
        }
        // `Region.drop_all_references` and `Block.drop_all_references`, for
        // all that is nested in the operation, at any depth.
        let mut holders = vec![op];
        while let Some(holder) = holders.pop() {
            for region in self[holder].regions.clone() {
                holders.extend(self.let_go(region));
            }
        }
    }

    /// Take a region from its operation, and its blocks from it. Gives the
    /// operations in them, which have dropped their references.
    fn let_go(&mut self, region: RegionId) -> Vec<OpId> {
        self[region].holder = None;
        let blocks: Vec<BlockId> = self.blocks_of(region).collect();
        let ops = blocks.iter().flat_map(|block| self.ops_of(*block));
        let ops: Vec<OpId> = ops.collect();
        for block in blocks {
            self[block].region = None;
            self[block].prev = None;
            self[block].next = None;
        }
        for op in &ops {
            self.drop_own_references(*op);
        }
        ops
    }

    /// What `op.drop_all_references()` does for the operation itself.
    fn drop_own_references(&mut self, op: OpId) {
        self[op].block = None;
        let operand_uses = std::mem::take(&mut self[op].operand_uses);
        for (index, slot) in operand_uses.iter().enumerate() {
            self.unread(self[op].operands[index], slot);
        }
        if self[op].successors.is_empty() {
            return;
        }
        self.leads_anew();
        let successors = std::mem::take(&mut self[op].successors);
        let successor_uses = std::mem::take(&mut self[op].successor_uses);
        for (block, slot) in successors.iter().zip(successor_uses.iter()) {
            remove_use(
                &mut self.blocks[block.index()].first_use,
                &mut self.uses,
                slot,
            );
            self.leads_there_no_more(op, *block);
        }
    }

    /// `value.erase(safe_erase)`: what still reads it reads [`ValueId::ERASED`]
    /// from now on, which xDSL only allows when asked for.
    fn erase_value(&mut self, value: ValueId, safe: bool) -> Result<(), Stop> {
        if safe && self.is_read(value) {
            return Err(Stop::NotRepeated("a value that is still read is erased"));
        }
        self.replace_all_uses_with(value, ValueId::ERASED);
        Ok(())
    }

    /// `block.erase_op(op, safe_erase)`: the operation leaves its block, lets
    /// go of what it reads, and its results are erased.
    pub(crate) fn erase_op(&mut self, op: OpId, safe: bool) -> Result<(), Stop> {
        self.detach_op(op);
        self.drop_references(op);
        for result in self.results(op) {
            self.erase_value(result, safe)?;
        }
        Ok(())
    }

    /// `op.detach_region(region)`, for every region an operation holds:
    /// they are no operation's, until one is made that holds them.
    pub(crate) fn detach_regions(&mut self, op: OpId) -> SmallVec<[RegionId; 2]> {
        let regions = std::mem::take(&mut self[op].regions);
        for region in &regions {
            self[*region].holder = None;
        }
        regions
    }

    /// `block.insert_arg(type, len(block.args))`: a new last argument.
    pub(crate) fn add_arg(&mut self, block: BlockId, ty: TypeId) -> ValueId {
        self.insert_arg(block, ty, self[block].args.len())
    }

    /// `block.insert_arg(type, index)`.
    pub(crate) fn insert_arg(&mut self, block: BlockId, ty: TypeId, index: usize) -> ValueId {
        let argument = self.new_value(
            ty,
            Def::Argument {
                block,
                index: index as u32,
            },
        );
        self.may_be_unwanted(argument);
        self[block].args.insert(index, argument);
        self.number_arguments(block, index + 1);
        argument
    }

    /// `block.erase_arg(argument, safe_erase)`.
    pub(crate) fn erase_arg(&mut self, argument: ValueId, safe: bool) -> Result<(), Stop> {
        let Def::Argument { block, index } = self[argument].def else {
            return Err(Stop::NotRepeated("a result is erased as an argument"));
        };
        self[block].args.remove(index as usize);
        self.number_arguments(block, index as usize);
        self.erase_value(argument, safe)
    }

    /// Give the arguments of a block from `from` on the numbers of their places.
    fn number_arguments(&mut self, block: BlockId, from: usize) {
        for index in from..self[block].args.len() {
            let argument = self[block].args[index];
            self[argument].def = Def::Argument {
                block,
                index: index as u32,
            };
        }
    }

    /// `block.erase(safe_erase=False)`, for a block already detached: all its
    /// operations let go of what they read, and then their results are erased.
    pub(crate) fn erase_block(&mut self, block: BlockId) {
        let ops: Vec<OpId> = self.ops_of(block).collect();
        for op in &ops {
            self.drop_references(*op);
        }
        for op in ops {
            for result in self.results(op) {
                self.replace_all_uses_with(result, ValueId::ERASED);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use crate::function::testing::{one_block, readers};
    use crate::function::{Def, TypeId, ValueId};
    use ouro_core::Opcode;
    use ouro_core::number::Number;

    #[test]
    fn readers_move_to_the_head_of_what_they_now_read() {
        let (mut function, _, argument) = one_block();
        let ty = TypeId::new(0);
        let five = function.make_constant(ty, Number::from(5_u32));
        let five = function.result(five);
        let sum = function.make(Opcode::IntAdd, &[argument, five], ty);
        let copy = function.make(Opcode::Copy, &[five], ty);
        // The constant is read by the copy, then by the sum. Both move over,
        // the newest first, so they end the other way round.
        function.replace_all_uses_with(five, argument);
        assert_eq!(
            readers(&function, argument),
            [(sum.0, 1), (copy.0, 0), (sum.0, 0)]
        );
        assert!(!function.is_read(five));
    }

    #[test]
    fn new_operands_are_read_after_the_old_are_let_go() {
        let (mut function, _, argument) = one_block();
        let ty = TypeId::new(0);
        let sum = function.make(Opcode::IntAdd, &[argument, argument], ty);
        let copy = function.make(Opcode::Copy, &[argument], ty);
        function.set_operands(sum, &[argument, argument]);
        assert_eq!(
            readers(&function, argument),
            [(sum.0, 1), (sum.0, 0), (copy.0, 0)]
        );
    }

    #[test]
    fn an_erased_operation_leaves_its_block_and_its_values() {
        let (mut function, block, argument) = one_block();
        let ty = TypeId::new(0);
        let copy = function.make(Opcode::Copy, &[argument], ty);
        let last = function.make(Opcode::Copy, &[argument], ty);
        // A block's first operation has to be put there by hand in this test.
        function[last].block = Some(block);
        function[block].first_op = Some(last);
        function[block].last_op = Some(last);
        function.insert_before(copy, last).unwrap();
        assert_eq!(function.ops_of(block).collect::<Vec<_>>(), [copy, last]);

        function.make(Opcode::Copy, &[function.result(copy)], ty);
        assert!(function.erase_op(copy, true).is_err(), "it is still read");

        let (mut function, block, argument) = one_block();
        let copy = function.make(Opcode::Copy, &[argument], ty);
        let last = function.make(Opcode::Copy, &[function.result(copy)], ty);
        function[last].block = Some(block);
        function[block].first_op = Some(last);
        function[block].last_op = Some(last);
        function.insert_before(copy, last).unwrap();
        function.erase_op(copy, false).unwrap();
        assert_eq!(function.ops_of(block).collect::<Vec<_>>(), [last]);
        assert_eq!(function[last].operands[0], ValueId::ERASED);
        assert_eq!(function.erased_reads, 1);
        assert!(!function.is_read(argument));
        function.erase_op(last, true).unwrap();
        assert_eq!(function.erased_reads, 0);
    }

    #[test]
    fn arguments_keep_the_numbers_of_their_places() {
        let (mut function, block, first) = one_block();
        let ty = TypeId::new(0);
        let second = function.insert_arg(block, ty, 1);
        let between = function.insert_arg(block, ty, 1);
        assert_eq!(function[block].args, [first, between, second]);
        assert_eq!(function[second].def, Def::Argument { block, index: 2 });
        function.erase_arg(first, true).unwrap();
        assert_eq!(function[block].args, [between, second]);
        assert_eq!(function[second].def, Def::Argument { block, index: 1 });
    }
}
