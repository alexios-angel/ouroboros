//! A function as this crate holds it: operations, values and blocks in flat
//! lists, linked the way xDSL links them.
//!
//! Every list xDSL keeps is kept here in the same order, because the order is
//! part of the answer: the readers of a value, newest first; the operations of
//! a block; the blocks of the region. Each change below repeats one method of
//! `xdsl/ir/core.py`, and its comment names it.
//!
//! Nothing here is ever freed. An operation that is erased only leaves its
//! block, and what is left in a block when the work is done is the function.

use std::ops::{Index, IndexMut};

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::Stop;
use crate::kinds::{BRANCH, CONST, Facts, Kind, OTHER, SPLIT};
use crate::number::Number;

/// Makes the type of an index into one of the lists of a [`Function`].
macro_rules! index_type {
    ($(#[$doc:meta])* $name:ident) => {
        $(#[$doc])*
        #[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug)]
        pub(crate) struct $name(pub(crate) u32);

        impl $name {
            pub(crate) const fn new(index: usize) -> Self {
                Self(index as u32)
            }

            pub(crate) const fn index(self) -> usize {
                self.0 as usize
            }
        }
    };
}

index_type!(
    /// An operation, by its place in [`Function::ops`].
    OpId
);
index_type!(
    /// A value, by its place in [`Function::values`].
    ValueId
);
index_type!(
    /// A block, by its place in [`Function::blocks`].
    BlockId
);
index_type!(
    /// A type, by its place in [`Function::widths`].
    TypeId
);
index_type!(
    /// One operand or successor of one operation, by its place in [`Function::uses`].
    UseId
);

impl ValueId {
    /// What an operand reads once the value it read was erased while still
    /// read: xDSL's `ErasedSSAValue`. Nobody keeps a list of its readers.
    pub(crate) const ERASED: Self = Self(u32::MAX);
}

/// One operand of an operation, as a link in the list of its value's readers;
/// or one successor, as a link in the list of the branches to its block.
/// xDSL's `Use`.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Use {
    /// The operation that reads.
    pub op: OpId,
    /// Which of its operands, or of its successors.
    pub index: u32,
    prev: Option<UseId>,
    next: Option<UseId>,
}

/// What made a value.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Def {
    /// It is result `index` of an operation.
    Result { op: OpId, index: u32 },
    /// It is argument `index` of a block.
    Argument { block: BlockId, index: u32 },
}

pub(crate) struct Value {
    pub ty: TypeId,
    pub def: Def,
    /// The newest of its readers.
    first_use: Option<UseId>,
}

/// The values an operation reads. Nearly every operation reads one or two.
pub(crate) type Operands = SmallVec<[ValueId; 2]>;
type Slots = SmallVec<[UseId; 2]>;

pub(crate) struct Op {
    pub kind: Kind,
    pub operands: Operands,
    operand_uses: Slots,
    pub successors: SmallVec<[BlockId; 2]>,
    successor_uses: Slots,
    /// Its results are values `first_result` and the `results - 1` after it.
    pub first_result: ValueId,
    pub results: u32,
    /// For a branch two ways, how many values it hands each way: what its
    /// `operandSegmentSizes` says after the condition.
    pub handed: [u32; 2],
    /// For a constant, its number.
    pub number: Number,
    /// The block it is in. An operation in no block is not part of the function.
    pub block: Option<BlockId>,
    pub prev: Option<OpId>,
    pub next: Option<OpId>,
}

pub(crate) struct Block {
    pub args: Vec<ValueId>,
    pub first_op: Option<OpId>,
    pub last_op: Option<OpId>,
    pub prev: Option<BlockId>,
    pub next: Option<BlockId>,
    /// Whether it is still one of the function's blocks.
    pub in_region: bool,
    /// The newest of the branches that lead to it.
    first_use: Option<UseId>,
}

/// An operation as the Python wrote it: [`Function::append_op`] takes one.
#[derive(Clone, Copy)]
pub(crate) struct WrittenOp<'a> {
    pub kind: Kind,
    pub operands: &'a [ValueId],
    pub result_types: &'a [TypeId],
    pub successors: &'a [BlockId],
    pub number: Number,
}

/// How much of a function was written by the Python. What comes after in each
/// list was made here.
#[derive(Clone, Copy, Default, Debug)]
pub(crate) struct Written {
    pub types: usize,
    pub ops: usize,
    pub values: usize,
}

/// One function's region.
pub(crate) struct Function {
    /// The width of each type in bits, or -1 for one that is no plain integer.
    pub widths: Vec<i32>,
    /// The facts of the classes whose kinds are [`OTHER`] and upward.
    pub others: Vec<Facts>,
    pub ops: Vec<Op>,
    pub values: Vec<Value>,
    pub blocks: Vec<Block>,
    uses: Vec<Use>,
    pub first_block: Option<BlockId>,
    pub last_block: Option<BlockId>,
    pub written: Written,
    /// How many operands read [`ValueId::ERASED`]. A function is only handed
    /// back while this is zero.
    pub erased_reads: usize,
    /// The plain integer type of each width met so far.
    type_of_width: FxHashMap<i32, TypeId>,
}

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
indexed!(UseId, uses, Use);

/// Put `slot` at the head of a list: `IRWithUses.add_use`.
fn add_use(head: &mut Option<UseId>, uses: &mut [Use], slot: UseId) {
    let first = *head;
    uses[slot.index()].next = first;
    uses[slot.index()].prev = None;
    if let Some(first) = first {
        uses[first.index()].prev = Some(slot);
    }
    *head = Some(slot);
}

/// Take `slot` out of a list: `IRWithUses.remove_use`.
fn remove_use(head: &mut Option<UseId>, uses: &mut [Use], slot: UseId) {
    let Use { prev, next, .. } = uses[slot.index()];
    if let Some(prev) = prev {
        uses[prev.index()].next = next;
    }
    if let Some(next) = next {
        uses[next.index()].prev = prev;
    }
    if prev.is_none() {
        *head = next;
    }
    uses[slot.index()].prev = None;
    uses[slot.index()].next = None;
}

/// A list of readers or of branches, from the newest on.
pub(crate) struct Uses<'a> {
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
pub(crate) struct OpsOf<'a> {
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

/// The blocks of a function, from the first on.
pub(crate) struct BlocksOf<'a> {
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

/// Reading a function.
impl Function {
    pub(crate) fn new(widths: Vec<i32>, others: Vec<Facts>) -> Self {
        let mut type_of_width = FxHashMap::default();
        for (index, width) in widths.iter().enumerate() {
            if *width > 0 {
                type_of_width.entry(*width).or_insert(TypeId::new(index));
            }
        }
        Self {
            widths,
            others,
            ops: Vec::new(),
            values: Vec::new(),
            blocks: Vec::new(),
            uses: Vec::new(),
            first_block: None,
            last_block: None,
            written: Written::default(),
            erased_reads: 0,
            type_of_width,
        }
    }

    /// What the class of an operation settles of it.
    pub(crate) fn facts(&self, op: OpId) -> Facts {
        let kind = self[op].kind;
        Facts::named(kind).unwrap_or_else(|| self.others[(kind - OTHER) as usize])
    }

    /// The one result of an operation that has one.
    pub(crate) fn result(&self, op: OpId) -> ValueId {
        self[op].first_result
    }

    pub(crate) fn results(&self, op: OpId) -> impl Iterator<Item = ValueId> + use<> {
        let first = self[op].first_result.0;
        (first..first + self[op].results).map(ValueId)
    }

    /// The readers of a value, newest first: `value.uses`.
    pub(crate) fn readers(&self, value: ValueId) -> Uses<'_> {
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

    pub(crate) fn is_read(&self, value: ValueId) -> bool {
        self[value].first_use.is_some()
    }

    /// `IRWithUses.has_one_use`.
    pub(crate) fn has_one_reader(&self, value: ValueId) -> bool {
        self[value]
            .first_use
            .is_some_and(|first| self[first].next.is_none())
    }

    pub(crate) fn ops_of(&self, block: BlockId) -> OpsOf<'_> {
        OpsOf {
            function: self,
            at: self[block].first_op,
        }
    }

    pub(crate) fn blocks_in_order(&self) -> BlocksOf<'_> {
        BlocksOf {
            function: self,
            at: self.first_block,
        }
    }

    /// Where a block's last operation leads: `successors` of `passes/dominance.py`.
    pub(crate) fn successors(&self, block: BlockId) -> &[BlockId] {
        match self[block].last_op {
            Some(last) => &self[last].successors,
            None => &[],
        }
    }

    /// The block that makes a value, when it is in one: `_block_of` of
    /// `passes/simplify_regions.py`.
    pub(crate) fn home(&self, value: ValueId) -> Option<BlockId> {
        match self[value].def {
            Def::Argument { block, .. } => Some(block),
            Def::Result { op, .. } => self[op].block,
        }
    }

    /// The operation that made a value, when one did.
    pub(crate) fn maker(&self, value: ValueId) -> Option<OpId> {
        match self[value].def {
            Def::Result { op, .. } => Some(op),
            Def::Argument { .. } => None,
        }
    }

    /// The number a value is known to be, when a constant made it: `constant`
    /// of `dialects/pcode.py`.
    pub(crate) fn constant(&self, value: ValueId) -> Option<Number> {
        let maker = &self[self.maker(value)?];
        (maker.kind == CONST).then_some(maker.number)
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
        let width = (size * 8) as i32;
        if let Some(found) = self.type_of_width.get(&width) {
            return *found;
        }
        let made = TypeId::new(self.widths.len());
        self.widths.push(width);
        self.type_of_width.insert(width, made);
        made
    }

    /// Whether an operation is part of the function.
    pub(crate) fn is_in_a_block(&self, op: OpId) -> bool {
        self[op].block.is_some()
    }
}

/// Changing a function. Each of these is one method of xDSL, and does what it
/// does in the order it does it.
impl Function {
    fn new_use(&mut self, op: OpId, index: usize) -> UseId {
        let slot = UseId::new(self.uses.len());
        self.uses.push(Use {
            op,
            index: index as u32,
            prev: None,
            next: None,
        });
        slot
    }

    pub(crate) fn new_value(&mut self, ty: TypeId, def: Def) -> ValueId {
        let value = ValueId::new(self.values.len());
        self.values.push(Value {
            ty,
            def,
            first_use: None,
        });
        value
    }

    /// `value.add_use(use)`.
    fn read(&mut self, value: ValueId, slot: UseId) {
        if value == ValueId::ERASED {
            self.erased_reads += 1;
        } else {
            add_use(
                &mut self.values[value.index()].first_use,
                &mut self.uses,
                slot,
            );
        }
    }

    /// `value.remove_use(use)`.
    fn unread(&mut self, value: ValueId, slot: UseId) {
        if value == ValueId::ERASED {
            self.erased_reads -= 1;
        } else {
            remove_use(
                &mut self.values[value.index()].first_use,
                &mut self.uses,
                slot,
            );
        }
    }

    /// Add a block with arguments of these types at the end of the function.
    /// Only for building a written function up.
    pub(crate) fn append_block(&mut self, argument_types: &[TypeId]) -> BlockId {
        let block = BlockId::new(self.blocks.len());
        let args = argument_types
            .iter()
            .enumerate()
            .map(|(index, ty)| {
                let index = index as u32;
                self.new_value(*ty, Def::Argument { block, index })
            })
            .collect();
        self.blocks.push(Block {
            args,
            first_op: None,
            last_op: None,
            prev: self.last_block,
            next: None,
            in_region: true,
            first_use: None,
        });
        match self.last_block {
            Some(before) => self[before].next = Some(block),
            None => self.first_block = Some(block),
        }
        self.last_block = Some(block);
        block
    }

    /// Add an operation at the end of a block. Nothing is told yet that it is
    /// read or led to: a written function says in what order each value's
    /// readers stand, and [`Function::set_readers`] puts them so afterwards.
    /// Only for building a written function up.
    pub(crate) fn append_op(&mut self, block: BlockId, written: WrittenOp<'_>) -> OpId {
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
            operand_uses: SmallVec::new(),
            successors: written.successors.into(),
            successor_uses: SmallVec::new(),
            first_result,
            results: written.result_types.len() as u32,
            handed: [0, 0],
            number: written.number,
            block: Some(block),
            prev: before,
            next: None,
        });
        self[op].operand_uses = (0..written.operands.len())
            .map(|index| self.new_use(op, index))
            .collect();
        self[op].successor_uses = (0..written.successors.len())
            .map(|index| self.new_use(op, index))
            .collect();
        match before {
            Some(before) => self[before].next = Some(op),
            None => self[block].first_op = Some(op),
        }
        self[block].last_op = Some(op);
        op
    }

    /// The link that is operand `index` of `op`, when it has that many.
    pub(crate) fn operand_slot(&self, op: OpId, index: usize) -> Option<UseId> {
        self[op].operand_uses.get(index).copied()
    }

    /// The link that is successor `index` of `op`, when it has that many.
    pub(crate) fn successor_slot(&self, op: OpId, index: usize) -> Option<UseId> {
        self[op].successor_uses.get(index).copied()
    }

    /// How many links there are: one for each operand and each successor.
    pub(crate) fn slot_count(&self) -> usize {
        self.uses.len()
    }

    /// Say who reads a value, in their order. Only for building a written
    /// function up.
    pub(crate) fn set_readers(&mut self, value: ValueId, readers: &[UseId]) {
        self[value].first_use = self.chain(readers);
    }

    /// Say which branches lead to a block, in their order. Only for building
    /// a written function up.
    pub(crate) fn set_branches(&mut self, block: BlockId, branches: &[UseId]) {
        self[block].first_use = self.chain(branches);
    }

    /// Make one list of these links, and give its head.
    fn chain(&mut self, slots: &[UseId]) -> Option<UseId> {
        let mut before = None;
        for slot in slots {
            self[*slot].prev = before;
            self[*slot].next = None;
            if let Some(before) = before {
                self[before].next = Some(*slot);
            }
            before = Some(*slot);
        }
        slots.first().copied()
    }

    /// Make an operation with one result, in no block yet: `Operation.create`.
    /// Each operand gains it as its newest reader, the first operand first.
    pub(crate) fn make(&mut self, kind: Kind, operands: &[ValueId], ty: TypeId) -> OpId {
        let op = OpId::new(self.ops.len());
        let first_result = self.new_value(ty, Def::Result { op, index: 0 });
        let operand_uses: Slots = (0..operands.len())
            .map(|index| self.new_use(op, index))
            .collect();
        for (value, slot) in operands.iter().zip(&operand_uses) {
            self.read(*value, *slot);
        }
        self.ops.push(Op {
            kind,
            operands: operands.into(),
            operand_uses,
            successors: SmallVec::new(),
            successor_uses: SmallVec::new(),
            first_result,
            results: 1,
            handed: [0, 0],
            number: Number::ZERO,
            block: None,
            prev: None,
            next: None,
        });
        op
    }

    /// Make a constant, in no block yet: `ConstOp.create`.
    pub(crate) fn make_constant(&mut self, ty: TypeId, number: Number) -> OpId {
        let made = self.make(CONST, &[], ty);
        self[made].number = number;
        made
    }

    /// `block.insert_op_before(new, existing)`.
    pub(crate) fn insert_before(&mut self, new: OpId, existing: OpId) -> Result<(), Stop> {
        let Some(block) = self[existing].block else {
            return Err(Stop::NotRepeated(
                "an operation is put before one that is in no block",
            ));
        };
        let before = self[existing].prev;
        self[new].block = Some(block);
        self[new].prev = before;
        self[new].next = Some(existing);
        self[existing].prev = Some(new);
        match before {
            Some(before) => self[before].next = Some(new),
            None => self[block].first_op = Some(new),
        }
        Ok(())
    }

    /// `op.operands[index] = value`: the operand keeps its place among its
    /// operation's, leaves the old value's readers and becomes the newest
    /// reader of the new one.
    pub(crate) fn set_operand(&mut self, op: OpId, index: usize, value: ValueId) {
        let slot = self[op].operand_uses[index];
        let old = self[op].operands[index];
        self.unread(old, slot);
        self.read(value, slot);
        self[op].operands[index] = value;
    }

    /// `op.set_operands(new)`: every old operand stops reading, the first
    /// first, and then every new one starts, the first first.
    pub(crate) fn set_operands(&mut self, op: OpId, new: &[ValueId]) {
        let fresh: Slots = (0..new.len())
            .map(|index| self.new_use(op, index))
            .collect();
        let old = std::mem::take(&mut self[op].operands);
        let old_uses = std::mem::take(&mut self[op].operand_uses);
        for (value, slot) in old.iter().zip(&old_uses) {
            self.unread(*value, *slot);
        }
        for (value, slot) in new.iter().zip(&fresh) {
            self.read(*value, *slot);
        }
        self[op].operands = new.into();
        self[op].operand_uses = fresh;
    }

    /// `old.replace_all_uses_with(new)`: the readers of `old`, newest first,
    /// each become the newest reader of `new`.
    pub(crate) fn replace_all_uses_with(&mut self, old: ValueId, new: ValueId) {
        if old == new {
            return;
        }
        let readers: SmallVec<[Use; 8]> = self.readers(old).collect();
        for reader in readers {
            self.set_operand(reader.op, reader.index as usize, new);
        }
    }

    /// `op.successors[index] = block`.
    pub(crate) fn set_successor(&mut self, op: OpId, index: usize, block: BlockId) {
        let slot = self[op].successor_uses[index];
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
    }

    /// `block.detach_op(op)`.
    fn detach_op(&mut self, op: OpId) {
        let Some(block) = self[op].block.take() else {
            return;
        };
        let (before, after) = (self[op].prev.take(), self[op].next.take());
        match before {
            Some(before) => self[before].next = after,
            None => self[block].first_op = after,
        }
        match after {
            Some(after) => self[after].prev = before,
            None => self[block].last_op = before,
        }
    }

    /// `op.drop_all_references()`: it stops reading its operands, the first
    /// first, and stops leading to its successors.
    fn drop_references(&mut self, op: OpId) {
        self[op].block = None;
        let operands = self[op].operands.clone();
        let operand_uses = std::mem::take(&mut self[op].operand_uses);
        for (value, slot) in operands.iter().zip(&operand_uses) {
            self.unread(*value, *slot);
        }
        let successors = std::mem::take(&mut self[op].successors);
        let successor_uses = std::mem::take(&mut self[op].successor_uses);
        for (block, slot) in successors.iter().zip(&successor_uses) {
            remove_use(
                &mut self.blocks[block.index()].first_use,
                &mut self.uses,
                *slot,
            );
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

    /// `block.insert_arg(type, index)`.
    pub(crate) fn insert_arg(&mut self, block: BlockId, ty: TypeId, index: usize) -> ValueId {
        let argument = self.new_value(
            ty,
            Def::Argument {
                block,
                index: index as u32,
            },
        );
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

    /// `region.detach_block(block)`.
    pub(crate) fn detach_block(&mut self, block: BlockId) {
        self[block].in_region = false;
        let (before, after) = (self[block].prev.take(), self[block].next.take());
        match before {
            Some(before) => self[before].next = after,
            None => self.first_block = after,
        }
        match after {
            Some(after) => self[after].prev = before,
            None => self.last_block = before,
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

/// One successor of a block's last operation: `Edge` of `passes/cfg_to_scf.py`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) struct Edge {
    pub source: BlockId,
    pub index: usize,
}

/// The values a branch hands on.
impl Function {
    /// The edges into a block, newest first: `predecessors`.
    pub(crate) fn predecessors(&self, block: BlockId) -> Result<Vec<Edge>, Stop> {
        self.branches_to(block)
            .map(|branch| {
                let source = self[branch.op].block.ok_or(Stop::NotRepeated(
                    "an operation in no block leads to a block",
                ))?;
                Ok(Edge {
                    source,
                    index: branch.index as usize,
                })
            })
            .collect()
    }

    /// Whether an operation hands values to its successors' arguments:
    /// `_is_branch` of `passes/simplify_regions.py`.
    pub(crate) fn is_branch(&self, op: Option<OpId>) -> bool {
        op.is_some_and(|op| matches!(self[op].kind, BRANCH | SPLIT))
    }

    /// Where among its operands a branch keeps what it hands each successor,
    /// as (first, how many): `successor_operands` of
    /// `passes/simplify_regions.py`. None for anything but the two branches.
    pub(crate) fn handed(&self, op: OpId) -> Option<SmallVec<[(usize, usize); 2]>> {
        let held = &self[op];
        match held.kind {
            BRANCH => Some(SmallVec::from_slice(&[(0, held.operands.len())])),
            SPLIT => {
                let [then, other] = held.handed.map(|count| count as usize);
                Some(SmallVec::from_slice(&[(1, then), (1 + then, other)]))
            }
            _ => None,
        }
    }

    /// The operation an edge belongs to and where it keeps the edge's values:
    /// `Edge._span`, which only knows the branches of the `cf` dialect.
    fn span(&self, edge: Edge) -> Result<(OpId, usize, usize), Stop> {
        let stop = Stop::NotRepeated("an edge of an operation that is neither of the two branches");
        let op = self[edge.source].last_op.ok_or(stop.clone())?;
        let spans = self.handed(op).ok_or(stop)?;
        let (first, count) = *spans
            .get(edge.index)
            .ok_or(Stop::NotRepeated("an edge its branch does not have"))?;
        if first + count > self[op].operands.len() {
            return Err(Stop::NotRepeated(
                "a branch that says it hands more than it reads",
            ));
        }
        Ok((op, first, count))
    }

    /// The block an edge leads to: `Edge.successor`.
    pub(crate) fn successor(&self, edge: Edge) -> Result<BlockId, Stop> {
        let op = self[edge.source]
            .last_op
            .ok_or(Stop::NotRepeated("an edge out of an empty block"))?;
        self[op]
            .successors
            .get(edge.index)
            .copied()
            .ok_or(Stop::NotRepeated("an edge its branch does not have"))
    }

    /// The values an edge hands on: `Edge.operands`.
    pub(crate) fn edge_operands(&self, edge: Edge) -> Result<Operands, Stop> {
        let (op, first, count) = self.span(edge)?;
        Ok(SmallVec::from_slice(
            &self[op].operands[first..first + count],
        ))
    }

    /// Have an edge hand on `values` instead: `Edge.assign`. The branch gets
    /// all its operands anew, so each becomes the newest reader of its value.
    pub(crate) fn assign(&mut self, edge: Edge, values: &[ValueId]) -> Result<(), Stop> {
        let (op, first, count) = self.span(edge)?;
        let mut operands = self[op].operands.clone();
        let tail: Operands = operands.drain(first + count..).collect();
        operands.truncate(first);
        operands.extend_from_slice(values);
        operands.extend(tail);
        self.set_operands(op, &operands);
        if self[op].kind == SPLIT {
            self[op].handed[edge.index] = values.len() as u32;
        }
        Ok(())
    }
}

/// What the tests of this crate build their functions with and read them by.
#[cfg(test)]
pub(crate) mod testing {
    use std::fmt::Write as _;

    use super::{BlockId, Function, OpId, TypeId, ValueId, Written, WrittenOp, add_use};
    use crate::kinds::{BOOL, BRANCH, CONST, Facts, Kind, LOAD, OPCODE_NAMES, OTHER, SPLIT};
    use crate::number::Number;

    /// Builds a function an operation at a time, each reader put at the head
    /// of what it reads, as xDSL links an operation when it is made.
    pub(crate) struct Build {
        function: Function,
    }

    impl Build {
        /// A function whose types have these widths, by their place. It knows
        /// one class more than the named ones, kind [`OTHER`]: an operation
        /// that ends a block and does something besides.
        pub(crate) fn new(widths: &[i32]) -> Self {
            let ends = Facts {
                hands: 0,
                ends: true,
                dead_unread: false,
            };
            Self {
                function: Function::new(widths.to_vec(), vec![ends]),
            }
        }

        /// A new last block, with arguments of the types at these places.
        pub(crate) fn block(&mut self, argument_types: &[usize]) -> BlockId {
            let types: Vec<TypeId> = argument_types.iter().map(|ty| TypeId::new(*ty)).collect();
            self.function.append_block(&types)
        }

        pub(crate) fn argument(&self, block: BlockId, index: usize) -> ValueId {
            self.function[block].args[index]
        }

        fn append(&mut self, block: BlockId, written: WrittenOp<'_>) -> OpId {
            let op = self.function.append_op(block, written);
            for (index, value) in written.operands.iter().enumerate() {
                let slot = self.function.operand_slot(op, index).unwrap();
                self.function.read(*value, slot);
            }
            for (index, to) in written.successors.iter().enumerate() {
                let slot = self.function.successor_slot(op, index).unwrap();
                let function = &mut self.function;
                add_use(
                    &mut function.blocks[to.index()].first_use,
                    &mut function.uses,
                    slot,
                );
            }
            op
        }

        /// An operation with one result, of the type at that place.
        pub(crate) fn op(
            &mut self,
            block: BlockId,
            kind: Kind,
            operands: &[ValueId],
            ty: usize,
        ) -> ValueId {
            let op = self.append(
                block,
                WrittenOp {
                    kind,
                    operands,
                    result_types: &[TypeId::new(ty)],
                    successors: &[],
                    number: Number::ZERO,
                },
            );
            self.function.result(op)
        }

        pub(crate) fn constant(&mut self, block: BlockId, number: u64, ty: usize) -> ValueId {
            let op = self.append(
                block,
                WrittenOp {
                    kind: CONST,
                    operands: &[],
                    result_types: &[TypeId::new(ty)],
                    successors: &[],
                    number: Number::from(number),
                },
            );
            self.function.result(op)
        }

        pub(crate) fn branch(&mut self, block: BlockId, to: BlockId, handed: &[ValueId]) -> OpId {
            self.append(
                block,
                WrittenOp {
                    kind: BRANCH,
                    operands: handed,
                    result_types: &[],
                    successors: &[to],
                    number: Number::ZERO,
                },
            )
        }

        /// A branch two ways, each a block and what it is handed.
        pub(crate) fn split(
            &mut self,
            block: BlockId,
            condition: ValueId,
            then: (BlockId, &[ValueId]),
            other: (BlockId, &[ValueId]),
        ) -> OpId {
            let operands: Vec<ValueId> = [&[condition], then.1, other.1].concat();
            let op = self.append(
                block,
                WrittenOp {
                    kind: SPLIT,
                    operands: &operands,
                    result_types: &[],
                    successors: &[then.0, other.0],
                    number: Number::ZERO,
                },
            );
            self.function[op].handed = [then.1.len() as u32, other.1.len() as u32];
            op
        }

        /// An operation of the class the crate knows nothing more of.
        pub(crate) fn other(
            &mut self,
            block: BlockId,
            operands: &[ValueId],
            successors: &[BlockId],
        ) -> OpId {
            self.append(
                block,
                WrittenOp {
                    kind: OTHER,
                    operands,
                    result_types: &[],
                    successors,
                    number: Number::ZERO,
                },
            )
        }

        /// The function, everything in it counted as written by the Python.
        pub(crate) fn done(mut self) -> Function {
            self.function.written = Written {
                types: self.function.widths.len(),
                ops: self.function.ops.len(),
                values: self.function.values.len(),
            };
            self.function
        }
    }

    fn name_of(kind: Kind) -> String {
        let named = match kind {
            CONST => Some("const"),
            BOOL => Some("bool"),
            LOAD => Some("load"),
            BRANCH => Some("br"),
            SPLIT => Some("cond_br"),
            _ => OPCODE_NAMES
                .iter()
                .find(|(_, number)| *number == kind)
                .map(|(name, _)| *name),
        };
        match named {
            Some(name) => name.to_owned(),
            None if kind >= OTHER => format!("other{}", kind - OTHER),
            None => format!("p-code {kind}"),
        }
    }

    fn list(values: &[ValueId]) -> String {
        let names: Vec<String> = values
            .iter()
            .map(|value| {
                if *value == ValueId::ERASED {
                    "erased".to_owned()
                } else {
                    format!("v{}", value.0)
                }
            })
            .collect();
        names.join(", ")
    }

    /// A function as text, a line a block, for a test to hold against what
    /// it expects: `^1(v4): v2 = const 0; br(v2) -> ^0`.
    pub(crate) fn text(function: &Function) -> Vec<String> {
        function
            .blocks_in_order()
            .map(|block| {
                let mut line = format!("^{}({}):", block.0, list(&function[block].args));
                let mut between = " ";
                for op in function.ops_of(block) {
                    let held = &function[op];
                    line.push_str(between);
                    between = "; ";
                    let results: Vec<ValueId> = function.results(op).collect();
                    if !results.is_empty() {
                        write!(line, "{} = ", list(&results)).unwrap();
                    }
                    if held.kind == CONST {
                        write!(line, "const {}", held.number).unwrap();
                    } else {
                        write!(line, "{}({})", name_of(held.kind), list(&held.operands)).unwrap();
                    }
                    for (index, to) in held.successors.iter().enumerate() {
                        line.push_str(if index == 0 { " -> " } else { " " });
                        write!(line, "^{}", to.0).unwrap();
                    }
                }
                line
            })
            .collect()
    }

    /// Who reads a value, newest first, as (operation, operand).
    pub(crate) fn readers(function: &Function, value: ValueId) -> Vec<(u32, u32)> {
        function
            .readers(value)
            .map(|reader| (reader.op.0, reader.index))
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::testing::readers;
    use super::*;
    use crate::kinds::opcode;

    /// A function of one block, with one argument 32 bits wide.
    fn one_block() -> (Function, BlockId, ValueId) {
        let mut function = Function::new(vec![32], Vec::new());
        let block = function.append_block(&[TypeId::new(0)]);
        let argument = function[block].args[0];
        (function, block, argument)
    }

    #[test]
    fn the_newest_reader_comes_first() {
        let (mut function, _, argument) = one_block();
        let ty = TypeId::new(0);
        let first = function.make(opcode::INT_ADD, &[argument, argument], ty);
        let second = function.make(opcode::COPY, &[argument], ty);
        assert_eq!(
            readers(&function, argument),
            [(second.0, 0), (first.0, 1), (first.0, 0)]
        );
        assert!(!function.has_one_reader(argument));
        assert!(!function.is_read(function.result(first)));
    }

    #[test]
    fn readers_move_to_the_head_of_what_they_now_read() {
        let (mut function, _, argument) = one_block();
        let ty = TypeId::new(0);
        let five = function.make_constant(ty, Number::from(5_u32));
        let five = function.result(five);
        let sum = function.make(opcode::INT_ADD, &[argument, five], ty);
        let copy = function.make(opcode::COPY, &[five], ty);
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
        let sum = function.make(opcode::INT_ADD, &[argument, argument], ty);
        let copy = function.make(opcode::COPY, &[argument], ty);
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
        let copy = function.make(opcode::COPY, &[argument], ty);
        let last = function.make(opcode::COPY, &[argument], ty);
        // A block's first operation has to be put there by hand in this test.
        function[last].block = Some(block);
        function[block].first_op = Some(last);
        function[block].last_op = Some(last);
        function.insert_before(copy, last).unwrap();
        assert_eq!(function.ops_of(block).collect::<Vec<_>>(), [copy, last]);

        function.make(opcode::COPY, &[function.result(copy)], ty);
        assert!(function.erase_op(copy, true).is_err(), "it is still read");

        let (mut function, block, argument) = one_block();
        let copy = function.make(opcode::COPY, &[argument], ty);
        let last = function.make(opcode::COPY, &[function.result(copy)], ty);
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
