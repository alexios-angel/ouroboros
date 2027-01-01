//! Making the parts of a function: values, operations, blocks and regions.

use ouro_core::number::Number;
use smallvec::SmallVec;

use super::links::add_use;
use super::parts::Slots;
use super::{Block, BlockId, Def, Function, Op, OpId, Region, RegionId, TypeId, Value, ValueId};
use crate::kinds::{Kind, Pcode};

/// An operation to be made: [`Function::create`] takes one.
#[derive(Clone)]
pub(crate) struct NewOp<'a> {
    pub kind: Kind,
    pub at: Option<u64>,
    pub more: u32,
    pub operands: &'a [ValueId],
    pub result_types: &'a [TypeId],
    pub successors: &'a [BlockId],
    pub regions: &'a [RegionId],
}

impl<'a> NewOp<'a> {
    /// An operation that reads `operands`, and makes and leads to nothing
    /// until it is said to.
    pub(crate) fn reading(kind: impl Into<Kind>, operands: &'a [ValueId]) -> Self {
        Self {
            kind: kind.into(),
            at: None,
            more: 0,
            operands,
            result_types: &[],
            successors: &[],
            regions: &[],
        }
    }

    pub(crate) fn making(self, result_types: &'a [TypeId]) -> Self {
        Self {
            result_types,
            ..self
        }
    }

    pub(crate) fn leading_to(self, successors: &'a [BlockId]) -> Self {
        Self { successors, ..self }
    }

    /// The address of the instruction it came from.
    pub(crate) fn from(self, at: Option<u64>) -> Self {
        Self { at, ..self }
    }

    /// What else it carries that only the Python knows: see [`Op::more`].
    pub(crate) fn carrying(self, more: u32) -> Self {
        Self { more, ..self }
    }

    /// The regions it holds, which no other operation holds yet.
    pub(crate) fn holding(self, regions: &'a [RegionId]) -> Self {
        Self { regions, ..self }
    }
}

impl Function {
    pub(crate) fn new_value(&mut self, ty: TypeId, def: Def) -> ValueId {
        let value = ValueId::new(self.values.len());
        self.values.push(Value {
            ty,
            def,
            first_use: None,
        });
        value
    }

    /// Add a block with arguments of these types at the end of the function.
    /// Only for building a written function up.
    pub(crate) fn append_block(&mut self, argument_types: &[TypeId]) -> BlockId {
        let block = self.new_block();
        self[block].args = argument_types
            .iter()
            .enumerate()
            .map(|(index, ty)| {
                let index = index as u32;
                self.new_value(*ty, Def::Argument { block, index })
            })
            .collect();
        self.add_block(RegionId::TOP, block);
        block
    }

    /// Add an operation at the end of a block. Nothing is told yet that it is
    /// read or led to: a written function says in what order each value's
    /// readers stand, and [`Function::set_readers`] puts them so afterwards.
    /// Only for building a written function up.
    pub(crate) fn append_op(&mut self, block: BlockId, written: NewOp<'_>) -> OpId {
        let op = OpId::new(self.ops.len());
        let first_result = ValueId::new(self.values.len());
        for (index, ty) in written.result_types.iter().enumerate() {
            let index = index as u32;
            self.new_value(*ty, Def::Result { op, index });
        }
        let before = self[block].last_op;
        self.ops.push(Op {
            kind: written.kind,
            operands: written.operands.into(),
            operand_uses: Slots::default(),
            successors: written.successors.into(),
            successor_uses: Slots::default(),
            first_result,
            results: written.result_types.len() as u32,
            at: written.at,
            more: written.more,
            regions: SmallVec::new(),
            block: Some(block),
            prev: before,
            next: None,
            quiet: 0,
            place: 0,
        });
        self[op].operand_uses = self.new_uses(op, written.operands.len());
        self[op].successor_uses = self.new_uses(op, written.successors.len());
        match before {
            Some(before) => self[before].next = Some(op),
            None => self[block].first_op = Some(op),
        }
        self[block].last_op = Some(op);
        op
    }

    /// Make an operation, in no block yet: `Operation.create`. Each operand
    /// gains it as its newest reader, the first operand first, and then each
    /// successor as the newest branch to it. The regions it is given are its
    /// own from now on.
    pub(crate) fn create(&mut self, new: NewOp<'_>) -> OpId {
        let op = OpId::new(self.ops.len());
        for region in new.regions {
            self[*region].holder = Some(op);
        }
        let first_result = ValueId::new(self.values.len());
        for (index, ty) in new.result_types.iter().enumerate() {
            let index = index as u32;
            self.new_value(*ty, Def::Result { op, index });
        }
        let operand_uses = self.new_uses(op, new.operands.len());
        for (value, slot) in new.operands.iter().zip(operand_uses.iter()) {
            self.read(*value, slot);
        }
        let successor_uses = self.new_uses(op, new.successors.len());
        for (block, slot) in new.successors.iter().zip(successor_uses.iter()) {
            add_use(
                &mut self.blocks[block.index()].first_use,
                &mut self.uses,
                slot,
            );
        }
        self.changes += usize::from(new.kind.opcode().is_some());
        self.ops.push(Op {
            kind: new.kind,
            operands: SmallVec::from_slice(new.operands),
            operand_uses,
            successors: SmallVec::from_slice(new.successors),
            successor_uses,
            first_result,
            results: new.result_types.len() as u32,
            at: new.at,
            more: new.more,
            regions: SmallVec::from_slice(new.regions),
            block: None,
            prev: None,
            next: None,
            quiet: 0,
            place: 0,
        });
        op
    }

    /// Make an operation with one result, in no block yet.
    pub(crate) fn make(&mut self, kind: impl Into<Kind>, operands: &[ValueId], ty: TypeId) -> OpId {
        self.create(NewOp::reading(kind, operands).making(&[ty]))
    }

    /// Make a constant, in no block yet: `ConstOp.create`.
    pub(crate) fn make_constant(&mut self, ty: TypeId, number: Number) -> OpId {
        self.make(Pcode::Const { value: number }, &[], ty)
    }

    /// `Block()`: a block with no arguments, in no function yet.
    pub(crate) fn new_block(&mut self) -> BlockId {
        let block = BlockId::new(self.blocks.len());
        self.blocks.push(Block {
            args: Vec::new(),
            first_op: None,
            last_op: None,
            prev: None,
            next: None,
            region: None,
            first_use: None,
            quiet: 0,
            is_numbered: false,
        });
        block
    }

    /// `Region()`: a region with no blocks, that no operation holds yet.
    pub(crate) fn new_region(&mut self) -> RegionId {
        let region = RegionId::new(self.regions.len());
        self.regions.push(Region::default());
        region
    }
}

#[cfg(test)]
mod tests {
    use crate::function::TypeId;
    use crate::function::testing::{one_block, readers};
    use ouro_core::Opcode;

    #[test]
    fn the_newest_reader_comes_first() {
        let (mut function, _, argument) = one_block();
        let ty = TypeId::new(0);
        let first = function.make(Opcode::IntAdd, &[argument, argument], ty);
        let second = function.make(Opcode::Copy, &[argument], ty);
        assert_eq!(
            readers(&function, argument),
            [(second.0, 0), (first.0, 1), (first.0, 0)]
        );
        assert!(!function.has_one_reader(argument));
        assert!(!function.is_read(function.result(first)));
    }
}
