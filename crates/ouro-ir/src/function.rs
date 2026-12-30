//! A function as this crate holds it: operations, values, blocks and regions
//! in flat lists, linked the way xDSL links them.
//!
//! Every list xDSL keeps is kept here in the same order, because the order is
//! part of the answer: the readers of a value, newest first; the operations of
//! a block; the blocks of a region. Each change below repeats one method of
//! `xdsl/ir/core.py`, and its comment names it.
//!
//! A function as decoded is one region of blocks. Structuring nests it: an
//! operation of structured control flow holds regions of its own, and their
//! blocks hold operations in turn.
//!
//! Nothing here is ever freed. An operation that is erased only leaves its
//! block, and what is left in a block when the work is done is the function.

use std::ops::{Index, IndexMut};

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::Stop;
use crate::kinds::{Cf, Does, Kind, Pcode};
use ouro_core::Opcode::SubPiece;
use ouro_core::number::Number;
use spare::Lists;

mod spare;

/// Makes the type of an index into one of the lists of a [`Function`].
macro_rules! index_type {
    ($(#[$doc:meta])* $seen:vis $name:ident) => {
        $(#[$doc])*
        #[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug)]
        $seen struct $name(pub(crate) u32);

        impl $name {
            pub(crate) const fn new(index: usize) -> Self {
                Self(index as u32)
            }

            /// Its place among all of its kind, for a table beside the function.
            #[must_use]
            pub const fn index(self) -> usize {
                self.0 as usize
            }
        }
    };
}

index_type!(
    /// An operation of a [`Function`]. No other of the function ever has the same.
    pub OpId
);
index_type!(
    /// A value of a [`Function`]. No other of the function ever has the same.
    pub ValueId
);
index_type!(
    /// A block of a [`Function`]. No other of the function ever has the same.
    pub BlockId
);
index_type!(
    /// A region, by its place in [`Function::regions`].
    pub(crate) RegionId
);
index_type!(
    /// A type, by its place in [`Function::widths`].
    pub(crate) TypeId
);
index_type!(
    /// One operand or successor of one operation, by its place in [`Function::uses`].
    pub(crate) UseId
);

impl RegionId {
    /// The function's own region, which holds every other.
    pub(crate) const TOP: Self = Self(0);
}

/// What the type `index` is told by in [`Function::widths`], where a plain
/// integer has its width in bits. Only what is made here has that type.
pub(crate) const INDEX: i32 = -2;

impl ValueId {
    /// What an operand reads once the value it read was erased while still
    /// read: xDSL's `ErasedSSAValue`. Nobody keeps a list of its readers.
    pub(crate) const ERASED: Self = Self(u32::MAX);
}

/// One operand of an operation, as a link in the list of its value's readers;
/// or one successor, as a link in the list of the branches to its block.
/// xDSL's `Use`.
#[derive(Clone, Copy, Debug)]
pub struct Use {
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

/// A value of a [`Function`].
#[derive(Clone)]
pub struct Value {
    pub(crate) ty: TypeId,
    pub(crate) def: Def,
    /// The newest of its readers.
    first_use: Option<UseId>,
}

/// The values an operation reads. Nearly every operation reads one or two.
pub(crate) type Operands = SmallVec<[ValueId; 2]>;

/// The links of an operation's operands, or of its successors: so many, one
/// after the other. None are left once the operation let go of them.
#[derive(Clone, Copy, Default)]
struct Slots {
    first: u32,
    count: u32,
}

impl Slots {
    fn iter(self) -> impl Iterator<Item = UseId> {
        (self.first..self.first + self.count).map(UseId)
    }

    /// The link at a place, if there are that many.
    fn at(self, index: usize) -> Option<UseId> {
        (index < self.count as usize).then(|| UseId(self.first + index as u32))
    }
}

/// An operation of a [`Function`].
#[derive(Clone)]
pub struct Op {
    pub(crate) kind: Kind,
    pub(crate) operands: Operands,
    operand_uses: Slots,
    pub(crate) successors: SmallVec<[BlockId; 2]>,
    successor_uses: Slots,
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
    first_use: Option<UseId>,
    /// The groups of rules that have an answer for none of its operations, as in
    /// [`Op::quiet`].
    pub(crate) quiet: u8,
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

/// How much of a function was written by the Python. What comes after in each
/// list was made here.
#[derive(Clone, Copy, Default, Debug)]
pub(crate) struct Written {
    pub types: usize,
    pub ops: usize,
    pub values: usize,
    pub blocks: usize,
}

/// Which clean-ups may find something in a function. Every change says whom it
/// concerns, and a clean-up that nothing concerned since it last ran has
/// nothing to find.
#[derive(Clone, Copy, Debug)]
#[expect(clippy::struct_excessive_bools, reason = "each is of another clean-up")]
pub(crate) struct Due {
    /// `narrow_arguments`: an argument has other readers.
    pub narrow: bool,
    /// `merge_repeats`: a computation is new or reads something else, or a
    /// block leads elsewhere.
    pub repeats: bool,
    /// `drop_unused_loads`: a load has no readers.
    pub loads: bool,
    /// `erase_unreachable_blocks`: a block leads elsewhere.
    pub ways: bool,
    /// `drop_unwanted`: something lost a reader, or an argument is new.
    pub wanted: bool,
    /// `merge_identical_blocks`: a block leads elsewhere.
    pub ends: bool,
    /// `drop_redundant_arguments`: a branch hands on something else.
    pub handed: bool,
}

/// One function.
#[derive(Clone)]
pub struct Function {
    /// The width of each type in bits, or -1 for one that is no plain integer.
    pub(crate) widths: Vec<i32>,
    pub(crate) ops: Vec<Op>,
    pub(crate) values: Vec<Value>,
    pub(crate) blocks: Vec<Block>,
    uses: Vec<Use>,
    /// Its regions. The first is the function's own: [`RegionId::TOP`].
    pub(crate) regions: Vec<Region>,
    pub(crate) written: Written,
    /// How many operands read [`ValueId::ERASED`]. A function is only handed
    /// back while this is zero.
    pub(crate) erased_reads: usize,
    /// The plain integer type of each width met so far.
    type_of_width: FxHashMap<i32, TypeId>,
    /// How often a computation was made, or given something else to read.
    pub(crate) changes: usize,
    /// The computations that were given something else to read since the rules
    /// last heard of it. None as long as no rule was ever asked.
    pub(crate) changed: Option<Vec<OpId>>,
    /// The operations that are new or lost the last reader of a result, since
    /// dead ones were last taken out. None as long as they never were.
    pub(crate) maybe_dead: Option<Vec<OpId>>,
    pub(crate) due: Due,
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
indexed!(RegionId, regions, Region);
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

/// Reading a function.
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
            regions: vec![Region::default()],
            written: Written::default(),
            erased_reads: 0,
            type_of_width,
            changes: 0,
            changed: None,
            maybe_dead: None,
            due: Due {
                narrow: true,
                repeats: true,
                loads: true,
                ways: true,
                wanted: true,
                ends: true,
                handed: true,
            },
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

    /// The returns, each of which ends its block.
    pub(crate) fn exits(&self) -> Vec<OpId> {
        let ends = self.blocks_in_order().map(|block| self[block].last_op);
        let is_return = |op: &OpId| matches!(self[*op].kind, Kind::Pcode(Pcode::Return { .. }));
        ends.flatten().filter(is_return).collect()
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

/// Changing a function. Each of these is one method of xDSL, and does what it
/// does in the order it does it.
impl Function {
    /// Links for so many operands, or successors, of an operation.
    fn new_uses(&mut self, op: OpId, count: usize) -> Slots {
        let first = UseId::new(self.uses.len()).0;
        let count = count as u32;
        self.uses.extend((0..count).map(|index| Use {
            op,
            index,
            prev: None,
            next: None,
        }));
        Slots { first, count }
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
            return;
        }
        let held = &mut self.values[value.index()];
        add_use(&mut held.first_use, &mut self.uses, slot);
        self.due.narrow |= matches!(held.def, Def::Argument { .. });
    }

    /// `value.remove_use(use)`.
    fn unread(&mut self, value: ValueId, slot: UseId) {
        if value == ValueId::ERASED {
            self.erased_reads -= 1;
            return;
        }
        let held = &mut self.values[value.index()];
        remove_use(&mut held.first_use, &mut self.uses, slot);
        self.due.wanted = true;
        match held.def {
            Def::Argument { .. } => self.due.narrow = true,
            Def::Result { op, .. } if held.first_use.is_none() => self.may_be_dead(op),
            Def::Result { .. } => {}
        }
    }

    /// Nothing reads a result of an operation.
    fn may_be_dead(&mut self, op: OpId) {
        self.due.loads |= self[op].kind == Pcode::Load;
        if let Some(maybe_dead) = &mut self.maybe_dead {
            maybe_dead.push(op);
        }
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

    /// The link that is operand `index` of `op`, when it has that many.
    pub(crate) fn operand_slot(&self, op: OpId, index: usize) -> Option<UseId> {
        self[op].operand_uses.at(index)
    }

    /// The link that is successor `index` of `op`, when it has that many.
    pub(crate) fn successor_slot(&self, op: OpId, index: usize) -> Option<UseId> {
        self[op].successor_uses.at(index)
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
            operands: new.operands.into(),
            operand_uses,
            successors: new.successors.into(),
            successor_uses,
            first_result,
            results: new.result_types.len() as u32,
            at: new.at,
            more: new.more,
            regions: new.regions.into(),
            block: None,
            prev: None,
            next: None,
            quiet: 0,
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

    /// The rules may have an answer for an operation.
    pub(crate) fn is_quiet_no_more(&mut self, op: OpId) {
        self[op].quiet = 0;
        if let Some(block) = self[op].block {
            self[block].quiet = 0;
        }
    }

    /// An operation comes to be part of a block.
    fn comes_in(&mut self, op: OpId, block: BlockId) {
        self[op].block = Some(block);
        self.is_quiet_no_more(op);
        self.may_be_dead(op);
        self.due.repeats |= self[op].kind.may_repeat();
        if self[op].kind.does() == Does::Ends {
            self.leads_anew();
        }
    }

    /// A block leads elsewhere than before, or is new, or is gone.
    const fn leads_anew(&mut self) {
        self.due.repeats = true;
        self.due.ways = true;
        self.due.wanted = true;
        self.due.ends = true;
        self.due.handed = true;
    }

    /// `block.insert_op_before(new, existing)`.
    pub(crate) fn insert_before(&mut self, new: OpId, existing: OpId) -> Result<(), Stop> {
        let Some(block) = self[existing].block else {
            return Err(Stop::NotRepeated(
                "an operation is put before one that is in no block",
            ));
        };
        self.comes_in(new, block);
        let before = self[existing].prev;
        self[new].prev = before;
        self[new].next = Some(existing);
        self[existing].prev = Some(new);
        match before {
            Some(before) => self[before].next = Some(new),
            None => self[block].first_op = Some(new),
        }
        Ok(())
    }

    /// `block.insert_op_after(new, existing)`.
    pub(crate) fn insert_after(&mut self, new: OpId, existing: OpId) -> Result<(), Stop> {
        let Some(block) = self[existing].block else {
            return Err(Stop::NotRepeated(
                "an operation is put after one that is in no block",
            ));
        };
        self.comes_in(new, block);
        let after = self[existing].next;
        self[new].prev = Some(existing);
        self[new].next = after;
        self[existing].next = Some(new);
        match after {
            Some(after) => self[after].prev = Some(new),
            None => self[block].last_op = Some(new),
        }
        Ok(())
    }

    /// `block.insert_ops_before(new, existing)`: they keep their order.
    pub(crate) fn insert_all_before(&mut self, new: &[OpId], existing: OpId) -> Result<(), Stop> {
        new.iter()
            .try_for_each(|op| self.insert_before(*op, existing))
    }

    /// `block.insert_ops_after(new, existing)`: they keep their order.
    pub(crate) fn insert_all_after(&mut self, new: &[OpId], existing: OpId) -> Result<(), Stop> {
        let mut before = existing;
        for op in new {
            self.insert_after(*op, before)?;
            before = *op;
        }
        Ok(())
    }

    /// `block.add_op(op)`: an operation in no block becomes the block's last.
    pub(crate) fn add_last(&mut self, block: BlockId, op: OpId) {
        self.comes_in(op, block);
        let before = self[block].last_op;
        self[op].prev = before;
        self[op].next = None;
        match before {
            Some(before) => self[before].next = Some(op),
            None => self[block].first_op = Some(op),
        }
        self[block].last_op = Some(op);
    }

    /// An operation in no block becomes the block's first:
    /// `InsertPoint.at_start(block)`.
    pub(crate) fn add_first(&mut self, block: BlockId, op: OpId) {
        self.comes_in(op, block);
        let after = self[block].first_op;
        self[op].prev = None;
        self[op].next = after;
        match after {
            Some(after) => self[after].prev = Some(op),
            None => self[block].last_op = Some(op),
        }
        self[block].first_op = Some(op);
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
        });
        block
    }

    /// `Region()`: a region with no blocks, that no operation holds yet.
    pub(crate) fn new_region(&mut self) -> RegionId {
        let region = RegionId::new(self.regions.len());
        self.regions.push(Region::default());
        region
    }

    /// `region.add_block(block)`: a block in no region becomes its last.
    pub(crate) fn add_block(&mut self, region: RegionId, block: BlockId) {
        self.leads_anew();
        let before = self[region].last_block;
        self[block].region = Some(region);
        self[block].prev = before;
        self[block].next = None;
        match before {
            Some(before) => self[before].next = Some(block),
            None => self[region].first_block = Some(block),
        }
        self[region].last_block = Some(block);
    }

    /// The region a block is in, which a block that others are put beside
    /// has to be in.
    fn region_of(&self, block: BlockId) -> Result<RegionId, Stop> {
        self[block].region.ok_or(Stop::NotRepeated(
            "a block is put beside one that is in no region",
        ))
    }

    /// `region.insert_block_after(new, existing)`.
    pub(crate) fn insert_block_after(
        &mut self,
        new: BlockId,
        existing: BlockId,
    ) -> Result<(), Stop> {
        self.leads_anew();
        let region = self.region_of(existing)?;
        let after = self[existing].next;
        self[new].region = Some(region);
        self[new].prev = Some(existing);
        self[new].next = after;
        self[existing].next = Some(new);
        match after {
            Some(after) => self[after].prev = Some(new),
            None => self[region].last_block = Some(new),
        }
        Ok(())
    }

    /// `region.insert_block_before(new, existing)`.
    pub(crate) fn insert_block_before(
        &mut self,
        new: BlockId,
        existing: BlockId,
    ) -> Result<(), Stop> {
        self.leads_anew();
        let region = self.region_of(existing)?;
        let before = self[existing].prev;
        self[new].region = Some(region);
        self[new].prev = before;
        self[new].next = Some(existing);
        self[existing].prev = Some(new);
        match before {
            Some(before) => self[before].next = Some(new),
            None => self[region].first_block = Some(new),
        }
        Ok(())
    }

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
        self.due.repeats |= self[op].kind.may_repeat();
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
        self[op].operands = new.into();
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
    }

    /// `block.detach_op(op)`.
    pub(crate) fn detach_op(&mut self, op: OpId) {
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
                self[region].holder = None;
                let blocks: Vec<BlockId> = self.blocks_of(region).collect();
                for block in blocks {
                    self[block].region = None;
                    self[block].prev = None;
                    self[block].next = None;
                    let ops: Vec<OpId> = self.ops_of(block).collect();
                    for nested in ops {
                        self.drop_own_references(nested);
                        holders.push(nested);
                    }
                }
            }
        }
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
        self.due.wanted = true;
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

    /// `region.detach_block(block)`, for the region the block is in.
    pub(crate) fn detach_block(&mut self, block: BlockId) {
        let Some(region) = self[block].region.take() else {
            return;
        };
        self.leads_anew();
        let (before, after) = (self[block].prev.take(), self[block].next.take());
        match before {
            Some(before) => self[before].next = after,
            None => self[region].first_block = after,
        }
        match after {
            Some(after) => self[after].prev = before,
            None => self[region].last_block = before,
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

/// One successor of a block's last operation: `Edge` of `passes/graph/edges.py`.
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

    /// The values that branches hand a block for one of its arguments.
    pub(crate) fn arriving(&self, block: BlockId, index: u32) -> Result<Vec<ValueId>, Stop> {
        let edges = self.predecessors(block)?.into_iter();
        edges
            .map(|edge| {
                let handed = self.edge_operands(edge)?;
                let value = handed.get(index as usize).copied();
                value.ok_or(Stop::Malformed(
                    "a branch that hands on less than its block takes",
                ))
            })
            .collect()
    }

    /// The argument of a block that a branch hands one of its operands on as.
    /// None for what a branch goes by, and for what others read.
    pub(crate) fn handed_on_as(&self, reader: Use) -> Option<ValueId> {
        let spans = self.spans(reader.op)?;
        let mut ways = spans.iter().zip(&self[reader.op].successors);
        // A block takes as many as it is handed: what comes after those goes
        // another way.
        let taken = ways.find_map(|((first, _), block)| {
            let at = (reader.index as usize).checked_sub(*first)?;
            self[*block].args.get(at)
        });
        taken.copied()
    }

    /// Whether an operation hands values to its successors' arguments:
    /// `_is_branch` of `passes/graph/simplify_regions.py`.
    pub(crate) fn is_branch(&self, op: Option<OpId>) -> bool {
        op.is_some_and(|op| matches!(self[op].kind, Kind::Cf(Cf::Branch | Cf::CondBranch { .. })))
    }

    /// Where among its operands a branch keeps what it hands each successor,
    /// as (first, how many). None for what is no branch of `cf`.
    pub(crate) fn spans(&self, op: OpId) -> Option<SmallVec<[(usize, usize); 2]>> {
        let held = &self[op];
        let handed = match &held.kind {
            Kind::Cf(Cf::Branch) => {
                return Some(SmallVec::from_slice(&[(0, held.operands.len())]));
            }
            Kind::Cf(Cf::CondBranch { handed }) => &handed[..],
            Kind::Cf(Cf::Switch { handed, .. }) => &handed[..],
            _ => return None,
        };
        // The first operand is what the branch goes by.
        let mut first = 1;
        let spans = handed.iter().map(|count| {
            let count = *count as usize;
            first += count;
            (first - count, count)
        });
        Some(spans.collect())
    }

    /// The same, where the clean-ups follow what is handed on:
    /// `successor_operands` of `passes/graph/simplify_regions.py`, which
    /// knows the branches one way and two ways and takes a switch for an
    /// operation that reads all its operands itself.
    pub(crate) fn handed(&self, op: OpId) -> Option<SmallVec<[(usize, usize); 2]>> {
        self.is_branch(Some(op)).then(|| self.spans(op))?
    }

    /// Whether a branch hands each block it leads to as many values as the
    /// block takes. What is no such branch hands on nothing that could be amiss.
    pub(crate) fn hands_what_is_taken(&self, op: OpId) -> bool {
        let held = &self[op];
        let Some(spans) = self.spans(op) else {
            return true;
        };
        let taken = held.successors.iter().map(|block| self[*block].args.len());
        let reads = spans.last().map_or(0, |span| span.0 + span.1);
        spans.iter().map(|span| span.1).eq(taken) && reads == held.operands.len()
    }

    /// The operation an edge belongs to and where it keeps the edge's values:
    /// `Edge._span`, which only knows the branches of the `cf` dialect.
    fn span(&self, edge: Edge) -> Result<(OpId, usize, usize), Stop> {
        let stop = Stop::NotRepeated("an edge of an operation that is no branch of `cf`");
        let missing = Stop::NotRepeated("an edge its branch does not have");
        let op = self[edge.source].last_op.ok_or(stop.clone())?;
        let spans = self.spans(op).ok_or(stop)?;
        let (first, count) = *spans.get(edge.index).ok_or(missing)?;
        if first + count > self[op].operands.len() {
            return Err(Stop::NotRepeated(
                "a branch that says it hands more than it reads",
            ));
        }
        Ok((op, first, count))
    }

    /// The edges out of a block, in the order of where they lead:
    /// `successor_edges`.
    pub(crate) fn successor_edges(
        &self,
        block: BlockId,
    ) -> impl DoubleEndedIterator<Item = Edge> + use<> {
        (0..self.successors(block).len()).map(move |index| Edge {
            source: block,
            index,
        })
    }

    /// Have an edge lead to `block` instead: `Edge.set_successor`.
    pub(crate) fn redirect(&mut self, edge: Edge, block: BlockId) -> Result<(), Stop> {
        let op = self[edge.source]
            .last_op
            .filter(|op| edge.index < self[*op].successors.len())
            .ok_or(Stop::NotRepeated("an edge its branch does not have"))?;
        self.set_successor(op, edge.index, block);
        Ok(())
    }

    /// Have an edge hand on `values` after what it hands on: `Edge.append`.
    /// With no values the branch still gets all its operands anew.
    pub(crate) fn append(&mut self, edge: Edge, values: &[ValueId]) -> Result<(), Stop> {
        let mut handed = self.edge_operands(edge)?;
        handed.extend_from_slice(values);
        self.assign(edge, &handed)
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
        let count = values.len() as u32;
        match &mut self[op].kind {
            Kind::Cf(Cf::CondBranch { handed }) => handed[edge.index] = count,
            Kind::Cf(Cf::Switch { handed, .. }) => handed[edge.index] = count,
            _ => {}
        }
        Ok(())
    }
}

/// What the tests of this crate build their functions with and read them by.
#[cfg(test)]
pub(crate) mod testing {
    use std::fmt::Write as _;

    use super::*;
    use crate::kinds::{Does, Foreign, High, Scf, Upstream};
    use crate::make::{Case, switch};
    use crate::place::Place;

    /// An operation of a class the crate knows nothing more of: it ends a
    /// block and does something besides.
    pub(crate) const OTHER: Foreign = Foreign {
        class: 0,
        does: Does::Ends,
    };

    impl From<Foreign> for Kind {
        fn from(held: Foreign) -> Self {
            Self::Foreign(held)
        }
    }

    /// Builds a function an operation at a time, each reader put at the head
    /// of what it reads, as xDSL links an operation when it is made.
    pub(crate) struct Build {
        function: Function,
    }

    impl Build {
        /// A function whose types have these widths, by their place.
        pub(crate) fn new(widths: &[i32]) -> Self {
            Self {
                function: Function::new(widths.to_vec()),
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

        /// The one value an operation makes.
        pub(crate) fn result(&self, op: OpId) -> ValueId {
            self.function.result(op)
        }

        pub(crate) fn append(&mut self, block: BlockId, written: NewOp<'_>) -> OpId {
            let (operands, successors) = (written.operands, written.successors);
            let op = self.function.append_op(block, written);
            for (index, value) in operands.iter().enumerate() {
                let slot = self.function.operand_slot(op, index).unwrap();
                self.function.read(*value, slot);
            }
            for (index, to) in successors.iter().enumerate() {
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
            kind: impl Into<Kind>,
            operands: &[ValueId],
            ty: usize,
        ) -> ValueId {
            let made = [TypeId::new(ty)];
            let op = self.append(block, NewOp::reading(kind, operands).making(&made));
            self.function.result(op)
        }

        pub(crate) fn constant(&mut self, block: BlockId, number: u64, ty: usize) -> ValueId {
            let value = Number::from(number);
            self.op(block, Pcode::Const { value }, &[], ty)
        }

        pub(crate) fn branch(&mut self, block: BlockId, to: BlockId, handed: &[ValueId]) -> OpId {
            self.append(block, NewOp::reading(Cf::Branch, handed).leading_to(&[to]))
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
            let handed = [then.1.len() as u32, other.1.len() as u32];
            let made = NewOp::reading(Cf::CondBranch { handed }, &operands);
            self.append(block, made.leading_to(&[then.0, other.0]))
        }

        /// A switch on `flag`: where it goes by default, then each case.
        pub(crate) fn switch(
            &mut self,
            block: BlockId,
            flag: ValueId,
            default: (BlockId, &[ValueId]),
            cases: &[Case],
        ) -> OpId {
            let made = switch(&mut self.function, flag, cases, default);
            self.function.add_last(block, made);
            made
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
                NewOp::reading(OTHER, operands).leading_to(successors),
            )
        }

        /// An operation that came from the instruction at `at`.
        pub(crate) fn noted(
            &mut self,
            block: BlockId,
            (kind, at): (impl Into<Kind>, Option<u64>),
            operands: &[ValueId],
            result_types: &[usize],
            successors: &[BlockId],
        ) -> OpId {
            let types: Vec<TypeId> = result_types.iter().map(|ty| TypeId::new(*ty)).collect();
            let made = NewOp::reading(kind, operands).making(&types);
            self.append(block, made.leading_to(successors).from(at))
        }

        /// A computed jump on `target` that leads to each of `ways`.
        pub(crate) fn computed_jump(
            &mut self,
            block: BlockId,
            target: ValueId,
            ways: &[BlockId],
        ) -> OpId {
            let targets = vec![0x1000; ways.len()];
            self.noted(
                block,
                (Pcode::BranchInd { targets }, None),
                &[target],
                &[],
                ways,
            )
        }

        /// The function, everything in it counted as written by the Python.
        pub(crate) fn done(mut self) -> Function {
            self.function.written = Written {
                types: self.function.widths.len(),
                ops: self.function.ops.len(),
                values: self.function.values.len(),
                blocks: self.function.blocks.len(),
            };
            self.function
        }
    }

    /// `read` for `pcode.read`, `br` for `cf.br`, `high.call` and `scf.if` as
    /// they are, and `INT_ADD` for a computation.
    fn name_of(kind: &Kind) -> String {
        match kind {
            Kind::Compute(opcode) => opcode.name().to_owned(),
            // Only the two dialects every function is made of go unsaid.
            Kind::Pcode(held) => held.name()["pcode.".len()..].to_owned(),
            Kind::Cf(held) => held.name()["cf.".len()..].to_owned(),
            Kind::High(held) => held.name().to_owned(),
            Kind::Scf(held) => held.name().to_owned(),
            Kind::Upstream(held) => held.name().to_owned(),
            Kind::Open(held) => held.name.to_string(),
            Kind::Foreign(held) => format!("other{}", held.class),
        }
    }

    fn place(place: Place) -> String {
        match place.stack_offset() {
            Some(offset) => format!("stack:{offset}:{}", place.size),
            None => format!("{}:{:x}:{}", place.space, place.offset, place.size),
        }
    }

    fn places(places: &[Place]) -> String {
        let all: Vec<String> = places.iter().map(|one| place(*one)).collect();
        all.join(" ")
    }

    /// The registers of a call and where it goes, as [`carried`] has them.
    fn call(kind: &Pcode) -> Vec<String> {
        let (Pcode::Call {
            inputs, outputs, ..
        }
        | Pcode::CallInd {
            inputs, outputs, ..
        }) = kind
        else {
            return Vec::new();
        };
        let target = match kind {
            Pcode::Call { target, .. } => Some(format!("->{target:x}")),
            _ => None,
        };
        let inputs = inputs.as_ref().map(|held| format!("in({})", places(held)));
        let outputs = outputs
            .as_ref()
            .map(|held| format!("out({})", places(held)));
        target.into_iter().chain(inputs).chain(outputs).collect()
    }

    /// What an operation carries, in square brackets after its name: a place
    /// as `space:offset:size`, where a call or a jump goes after `->`, the
    /// registers of a call after `in` and `out`, a userop as `#name`, the
    /// name of a call by name as `named#name`, an object in the stack frame
    /// as `frame:offset:size`, and last the address the operation came from,
    /// after `@`. Nothing for an operation that carries nothing.
    fn carried(op: &Op) -> String {
        let mut parts: Vec<String> = match &op.kind {
            Kind::Pcode(
                Pcode::Read { varnode } | Pcode::Write { varnode } | Pcode::Input { varnode },
            ) => vec![place(*varnode)],
            Kind::Pcode(Pcode::CallOther { userop }) => vec![format!("#{userop}")],
            Kind::Pcode(Pcode::BranchInd { targets }) => {
                let all: Vec<String> = targets.iter().map(|to| format!("{to:x}")).collect();
                vec![format!("->{}", all.join(","))]
            }
            Kind::Pcode(kind) => call(kind),
            Kind::High(High::Call { callee, .. }) => vec![format!("named#{callee}")],
            Kind::High(High::Var { offset, size }) => vec![format!("frame:{offset}:{size}")],
            _ => Vec::new(),
        };
        parts.extend(op.at.map(|at| format!("@{at:x}")));
        if parts.is_empty() {
            String::new()
        } else {
            format!("[{}]", parts.join(" "))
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
    /// it expects: `^1(v4): v2 = const 0; br(v2) -> ^0`. An operation that
    /// holds regions has each after it in braces, with ` | ` between the
    /// blocks of one, and a switch has its cases in square brackets.
    pub(crate) fn text(function: &Function) -> Vec<String> {
        lines_of(function, RegionId::TOP)
    }

    fn lines_of(function: &Function, region: RegionId) -> Vec<String> {
        function
            .blocks_of(region)
            .map(|block| {
                let ops: Vec<String> = function
                    .ops_of(block)
                    .map(|op| one_op(function, op))
                    .collect();
                let args = list(&function[block].args);
                format!("^{}({args}): {}", block.0, ops.join("; "))
                    .trim_end()
                    .to_owned()
            })
            .collect()
    }

    /// One operation of a line.
    fn one_op(function: &Function, op: OpId) -> String {
        let held = &function[op];
        let mut line = String::new();
        let results: Vec<ValueId> = function.results(op).collect();
        if !results.is_empty() {
            write!(line, "{} = ", list(&results)).unwrap();
        }
        line += &name_of(&held.kind);
        match &held.kind {
            Kind::Pcode(Pcode::Const { value }) | Kind::Upstream(Upstream::Constant { value }) => {
                write!(line, " {value}").unwrap();
            }
            kind => {
                line += &carried(held);
                if let Kind::Scf(Scf::IndexSwitch { cases }) | Kind::Cf(Cf::Switch { cases, .. }) =
                    kind
                {
                    write!(line, "{cases:?}").unwrap();
                }
                write!(line, "({})", list(&held.operands)).unwrap();
            }
        }
        for (index, to) in held.successors.iter().enumerate() {
            line.push_str(if index == 0 { " -> " } else { " " });
            write!(line, "^{}", to.0).unwrap();
        }
        for inner in &held.regions {
            let blocks = lines_of(function, *inner).join(" | ");
            write!(line, " {{ {blocks} }}").unwrap();
        }
        line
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
    use crate::testing::{back, x86_function};
    use ouro_core::Opcode;

    /// What the operand at `index` of a block's last operation is handed on as.
    fn handed(function: &Function, block: BlockId, index: u32) -> Option<ValueId> {
        let op = function[block].last_op.unwrap();
        let mut readers = function.readers(function[op].operands[index as usize]);
        let reader = readers.find(|one| (one.op, one.index) == (op, index));
        function.handed_on_as(reader.unwrap())
    }

    #[test]
    fn a_branch_hands_a_value_on_as_the_argument_in_its_place() {
        let body = "%t = \"pcode.bool\"(%rdi) : (i64) -> i1\n\
                    cf.cond_br %t, ^one(%rdi, %rsi : i64, i64), ^two(%rdi : i64)\n\
                    ^one(%a: i64, %b: i64):\ncf.br ^two(%b : i64)\n^two(%c: i64):\n";
        let function = x86_function(&[body, &back(&["c"])].concat());
        let blocks: Vec<_> = function.blocks_in_order().collect();
        let [a, b] = function[blocks[1]].args[..] else {
            panic!("two arguments")
        };
        let c = Some(function[blocks[2]].args[0]);
        // The first operand is what the branch goes by.
        let ways = [0, 1, 2, 3].map(|index| handed(&function, blocks[0], index));
        assert_eq!(ways, [None, Some(a), Some(b), c]);
        assert_eq!(handed(&function, blocks[1], 0), c);
        // A return hands nothing to a block.
        assert_eq!(handed(&function, blocks[2], 0), None);
    }

    /// A function of one block, with one argument 32 bits wide.
    fn one_block() -> (Function, BlockId, ValueId) {
        let mut function = Function::new(vec![32]);
        let block = function.append_block(&[TypeId::new(0)]);
        let argument = function[block].args[0];
        (function, block, argument)
    }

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
