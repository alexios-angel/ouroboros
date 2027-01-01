//! What a function is made of: values, operations, blocks and regions, and the links
//! between them.

use smallvec::SmallVec;

use super::{BlockId, OpId, RegionId, TypeId, UseId, ValueId};
use crate::kinds::Kind;

/// One operand of an operation, as a link in the list of its value's readers;
/// or one successor, as a link in the list of the branches to its block.
/// xDSL's `Use`.
#[derive(Clone, Copy, Debug)]
pub struct Use {
    /// The operation that reads.
    pub op: OpId,
    /// Which of its operands, or of its successors.
    pub index: u32,
    pub(super) prev: Option<UseId>,
    pub(super) next: Option<UseId>,
}

/// What made a value.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Def {
    /// It is result `index` of an operation.
    Result { op: OpId, index: u32 },
    /// It is argument `index` of a block.
    Argument { block: BlockId, index: u32 },
}

/// A value of a [`Function`].
#[derive(Clone)]
pub struct Value {
    pub(crate) ty: TypeId,
    pub(crate) def: Def,
    /// The newest of its readers.
    pub(super) first_use: Option<UseId>,
}

/// The values an operation reads. Nearly every operation reads one or two.
pub(crate) type Operands = SmallVec<[ValueId; 2]>;

/// The links of an operation's operands, or of its successors: so many, one
/// after the other. None are left once the operation let go of them.
#[derive(Clone, Copy, Default)]
pub(super) struct Slots {
    pub(super) first: u32,
    pub(super) count: u32,
}

impl Slots {
    pub(super) fn iter(self) -> impl Iterator<Item = UseId> {
        (self.first..self.first + self.count).map(UseId)
    }

    /// The link at a place, if there are that many.
    pub(super) fn at(self, index: usize) -> Option<UseId> {
        (index < self.count as usize).then(|| UseId(self.first + index as u32))
    }
}

/// An operation of a [`Function`].
#[derive(Clone)]
pub struct Op {
    pub(crate) kind: Kind,
    pub(crate) operands: Operands,
    pub(super) operand_uses: Slots,
    pub(crate) successors: SmallVec<[BlockId; 2]>,
    pub(super) successor_uses: Slots,
    /// Its results are values `first_result` and the `results - 1` after it.
    pub(crate) first_result: ValueId,
    pub(crate) results: u32,
    /// The address of the instruction it came from.
    pub(crate) at: Option<u64>,
    /// What else it carries that only the Python knows, as a number: two
    /// operations share it exactly when that is the same, and 0 is nothing.
    pub(crate) more: u32,
    /// The regions it holds: none, but for structured control flow.
    pub(crate) regions: SmallVec<[RegionId; 2]>,
    /// The block it is in. An operation in no block is not part of the function.
    pub(crate) block: Option<BlockId>,
    pub(crate) prev: Option<OpId>,
    pub(crate) next: Option<OpId>,
    /// The groups of rules, a bit each, that had no answer for it when they were
    /// last asked. The methods of [`Function`] that have it, or what it reads,
    /// read something else see to it that they are asked again. A `kind` changed
    /// in place is not noticed, so that is for what no rule looks at.
    pub(crate) quiet: u8,
    /// Where it is among those of its block: see [`Function::place_of`].
    pub(super) place: u32,
}

/// A block of a [`Function`].
#[derive(Clone)]
pub struct Block {
    pub(crate) args: Vec<ValueId>,
    pub(crate) first_op: Option<OpId>,
    pub(crate) last_op: Option<OpId>,
    pub(crate) prev: Option<BlockId>,
    pub(crate) next: Option<BlockId>,
    /// The region it is one of the blocks of. A block in none is not part of
    /// the function.
    pub(crate) region: Option<RegionId>,
    /// The newest of the branches that lead to it.
    pub(super) first_use: Option<UseId>,
    /// The groups of rules that have an answer for none of its operations, as in
    /// [`Op::quiet`].
    pub(crate) quiet: u8,
    /// Whether each of its operations says where it is among them.
    pub(super) is_numbered: bool,
    /// The [`sorts`](crate::kinds::sorts) of operations that it holds or ever held. Where
    /// the `kind` of an operation is changed in place, [`Function::becomes`] notes the new one.
    pub(super) sorts: u8,
}

/// A list of blocks: xDSL's `Region`.
#[derive(Clone, Copy, Default, Debug)]
pub(crate) struct Region {
    pub first_block: Option<BlockId>,
    pub last_block: Option<BlockId>,
    /// The operation that holds it. The function's own region has none, and
    /// neither has one that no operation was given yet.
    pub holder: Option<OpId>,
}
