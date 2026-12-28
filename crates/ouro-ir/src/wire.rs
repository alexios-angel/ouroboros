//! A function as `passes/pcode/flat.py` writes it, read; and a function as it is
//! when the work is done, written for `rebuild.py` to put back.
//!
//! Both are lists of whole numbers, and the docstring of `flat.py` is where
//! their layout is said. Nothing read is trusted: a count is never more than
//! the numbers that are left, and every operation, value, type and block a
//! number names has to be there.

use ouro_core::Opcode;
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::Stop;
use crate::attribute::{Attr, Attributes, Name};
use crate::function::{
    BlockId, Def, Function, NewOp, Op, OpId, RegionId, TypeId, UseId, ValueId, Written,
};
use crate::kinds::{Carried, Cf, Described, Does, Foreign, Kind, Pcode, Upstream};
use crate::nested::BRANCH_LEFT;
use crate::place::Place;
use ouro_core::number::Number;

/// The version of the layout this crate reads: `VERSION` of `flat.py`.
pub const VERSION: i64 = 7;

/// What an answer begins with: whether it describes the function as blocks
/// of one region, for `put` of `rebuild.py`, or region by region, for
/// `put_nested`.
pub(crate) const FLAT: i64 = 1;
pub(crate) const NESTED: i64 = 2;

/// The class of the first operation that is no computation. A computation has
/// its p-code number for its class. The others go by their places among
/// [`Kind::described`], counted on from here.
const NAMED: i64 = 200;

/// The first of the classes this crate knows nothing more of.
const OTHER: i64 = 1000;

/// What an attribute is written with first, to say which it is.
mod form {
    pub(super) const UNIT: i64 = 0;
    pub(super) const INT: i64 = 1;
    pub(super) const ADDRESS: i64 = 2;
    pub(super) const TEXT: i64 = 3;
    pub(super) const PLACE: i64 = 4;
    pub(super) const LIST: i64 = 5;
    pub(super) const COUNTS: i64 = 6;
    pub(super) const INTS: i64 = 7;
    pub(super) const NUMBER: i64 = 8;
}

/// The numbers still to be read.
struct Numbers<'a> {
    left: &'a [i64],
}

impl Numbers<'_> {
    fn next(&mut self) -> Result<i64, Stop> {
        let (first, rest) = self
            .left
            .split_first()
            .ok_or(Stop::Malformed("the numbers end early"))?;
        self.left = rest;
        Ok(*first)
    }

    /// How many of something follow. Each takes a number at least, so more
    /// than are left cannot be meant.
    fn count(&mut self) -> Result<usize, Stop> {
        self.below(self.left.len())
    }

    /// A number from zero up to and with `most`.
    fn below(&mut self, most: usize) -> Result<usize, Stop> {
        usize::try_from(self.next()?)
            .ok()
            .filter(|number| *number <= most)
            .ok_or(Stop::Malformed("a number out of its range"))
    }

    /// One of `count` things, by its place.
    fn one_of(&mut self, count: usize) -> Result<usize, Stop> {
        let most = count
            .checked_sub(1)
            .ok_or(Stop::Malformed("one of none is named"))?;
        self.below(most)
    }

    /// A run of things, each one of `count`.
    fn some_of<Id>(
        &mut self,
        count: usize,
        id: fn(usize) -> Id,
    ) -> Result<SmallVec<[Id; 2]>, Stop> {
        (0..self.count()?)
            .map(|_| self.one_of(count).map(id))
            .collect()
    }
}

/// Read a function as `write` of `flat.py` wrote it.
pub(crate) fn read(numbers: &[i64]) -> Result<Function, Stop> {
    let mut numbers = Numbers { left: numbers };
    if numbers.next()? != VERSION {
        return Err(Stop::Malformed("another version of the layout"));
    }
    let widths = (0..numbers.count()?)
        .map(|_| width(numbers.next()?))
        .collect::<Result<Vec<_>, _>>()?;
    let others = (0..numbers.count()?)
        .map(|_| what_a_class_does(&mut numbers))
        .collect::<Result<Vec<_>, _>>()?;
    let mut function = Function::new(widths);

    let block_count = numbers.count()?;
    for _ in 0..block_count {
        read_block(&mut numbers, &mut function, block_count, &others)?;
    }
    function.written = Written {
        types: function.widths.len(),
        ops: function.ops.len(),
        values: function.values.len(),
        blocks: function.blocks.len(),
    };
    for op in 0..function.ops.len() {
        check_operands(&function, OpId::new(op))?;
        check_what_a_branch_hands(&function, OpId::new(op))?;
    }
    read_lists(&mut numbers, &mut function)?;
    if !numbers.left.is_empty() {
        return Err(Stop::Malformed("numbers are left over"));
    }
    Ok(function)
}

fn width(number: i64) -> Result<i32, Stop> {
    i32::try_from(number)
        .ok()
        .filter(|width| *width == -1 || *width > 0)
        .ok_or(Stop::Malformed("a width that is none"))
}

/// What the operations of a class this crate knows nothing more of do.
fn what_a_class_does(numbers: &mut Numbers<'_>) -> Result<Does, Stop> {
    let ends = numbers.below(1)? == 1;
    let dead_unread = numbers.below(1)? == 1;
    Ok(match (ends, dead_unread) {
        (true, _) => Does::Ends,
        (false, true) => Does::Computes,
        (false, false) => Does::Acts,
    })
}

fn read_block(
    numbers: &mut Numbers<'_>,
    function: &mut Function,
    block_count: usize,
    others: &[Does],
) -> Result<(), Stop> {
    let type_count = function.widths.len();
    let argument_types = numbers.some_of(type_count, TypeId::new)?;
    let block = function.append_block(&argument_types);
    for _ in 0..numbers.count()? {
        let (kind, at, more) = read_kind(numbers, others)?;
        // A value may be made further on, so which values there are is only
        // known once every block is read: `check_operands` asks then.
        let operands: SmallVec<[ValueId; 2]> = (0..numbers.count()?)
            .map(|_| numbers.below(u32::MAX as usize - 1).map(ValueId::new))
            .collect::<Result<_, _>>()?;
        let result_types = numbers.some_of(type_count, TypeId::new)?;
        let successors = numbers.some_of(block_count, BlockId::new)?;
        let written = NewOp::reading(kind, &operands)
            .making(&result_types)
            .leading_to(&successors)
            .from(at)
            .carrying(more);
        check_shape(function, &written)?;
        function.append_op(block, written);
    }
    Ok(())
}

/// The operation a class is with what it carries, the address it came from,
/// and the number of what else it carries that only the Python knows. Where
/// that is what its class can't be without, it stays the Python's own.
fn read_kind(numbers: &mut Numbers<'_>, others: &[Does]) -> Result<(Kind, Option<u64>, u32), Stop> {
    let class = numbers.next()?;
    let more = numbers.below(u32::MAX as usize)? as u32;
    let no_class = Stop::Malformed("a class that is none");
    let foreign = |does| {
        let class = class as u32;
        Kind::Foreign(Foreign { class, does })
    };
    if class >= OTHER {
        let does = *others.get((class - OTHER) as usize).ok_or(no_class)?;
        let (at, _) = read_carried(numbers, &[])?;
        return Ok((foreign(does), at, more));
    }
    if class < NAMED {
        let opcode = u32::try_from(class).ok().and_then(Opcode::from_number);
        let opcode = opcode.filter(|opcode| opcode.is_computation());
        let opcode = opcode.ok_or(no_class)?;
        let (at, _) = read_carried(numbers, &[])?;
        return Ok((opcode.into(), at, more));
    }
    let described = Kind::described().nth((class - NAMED) as usize);
    let described = described.ok_or(no_class)?;
    let (at, mut carried) = read_carried(numbers, described.properties)?;
    match Kind::read(described.name, &mut carried) {
        Some(Ok(kind)) => Ok((kind, at, more)),
        _ if more != 0 => Ok((foreign(described.does), at, more)),
        _ => Err(Stop::Malformed(
            "an operation carries what its class has not",
        )),
    }
}

/// What an operation carries: the address it came from, which is written as
/// the first of its attributes, and its properties, by their `names` and in
/// that order.
fn read_carried(
    numbers: &mut Numbers<'_>,
    names: &[Carried],
) -> Result<(Option<u64>, Attributes), Stop> {
    let mut at = None;
    let mut carried = Attributes::new();
    let mut next = 0;
    for _ in 0..numbers.count()? {
        let place = numbers.below(names.len())?;
        // The order is part of what the Python compares two operations by.
        if place < next {
            return Err(Stop::Malformed("what an operation carries is out of order"));
        }
        next = place + 1;
        let attr = read_attr(numbers)?;
        match (place.checked_sub(1), attr) {
            (Some(property), attr) => carried.push((names[property].name.into(), attr)),
            (None, Attr::Address(address)) => at = Some(address),
            (None, _) => return Err(Stop::Malformed("an address that is none")),
        }
    }
    Ok((at, carried))
}

fn read_attr(numbers: &mut Numbers<'_>) -> Result<Attr, Stop> {
    let form = numbers.next()?;
    if form != form::LIST {
        return read_single(form, numbers);
    }
    // What a list holds is no list, so a hostile one can't nest without end.
    let held = (0..numbers.count()?).map(|_| {
        let form = numbers.next()?;
        read_single(form, numbers)
    });
    held.collect::<Result<_, _>>().map(Attr::List)
}

/// An attribute that is no list, from the numbers after its form.
fn read_single(form: i64, numbers: &mut Numbers<'_>) -> Result<Attr, Stop> {
    Ok(match form {
        form::UNIT => Attr::Unit,
        form::INT => Attr::Int(numbers.next()?),
        form::ADDRESS => Attr::Address(numbers.next()? as u64),
        form::TEXT => Attr::Text(read_text(numbers)?),
        form::PLACE => Attr::Place(read_place(numbers)?),
        form::COUNTS => {
            let held = 0..numbers.count()?;
            let count = |_| numbers.below(u32::MAX as usize).map(|count| count as u32);
            Attr::Counts(held.map(count).collect::<Result<_, _>>()?)
        }
        form::INTS => {
            let held = 0..numbers.count()?;
            Attr::Ints(held.map(|_| numbers.next()).collect::<Result<_, _>>()?)
        }
        form::NUMBER => {
            let (value, bits) = (read_number(numbers)?, None);
            Attr::Number { value, bits }
        }
        _ => return Err(Stop::Malformed("an attribute of no form there is")),
    })
}

/// A name or a text: how many bytes it is in UTF-8, and each.
fn read_text(numbers: &mut Numbers<'_>) -> Result<Name, Stop> {
    let bytes = (0..numbers.count()?)
        .map(|_| numbers.below(usize::from(u8::MAX)).map(|byte| byte as u8))
        .collect::<Result<Vec<_>, _>>()?;
    let text = String::from_utf8(bytes);
    text.map_or(Err(Stop::Malformed("a text that is no text")), |text| {
        Ok(text.into())
    })
}

/// A constant's number: how many 64-bit words it is, and each, the lowest first.
fn read_number(numbers: &mut Numbers<'_>) -> Result<Number, Stop> {
    let mut words = [0; Number::LIMBS];
    let held = numbers.below(Number::LIMBS)?;
    for word in &mut words[..held] {
        *word = numbers.next()? as u64;
    }
    Ok(Number::from_limbs(words))
}

/// The number a slot of the stack frame is written with for its space.
const STACK_SPACE: i64 = -1;

/// A place: its space, its offset and its size. The offset of a slot of the
/// stack frame is written as it is counted, below zero or not.
fn read_place(numbers: &mut Numbers<'_>) -> Result<Place, Stop> {
    let space = numbers.next()?;
    let offset = numbers.next()?;
    let size = numbers.below(i32::MAX as usize)? as u32;
    if space == STACK_SPACE {
        return Ok(Place::stack(offset, size));
    }
    match u32::try_from(space) {
        // The last number a space could have stands for the stack frame here.
        Ok(space) if space != Place::STACK => Ok(Place {
            space,
            offset: offset as u64,
            size,
        }),
        _ => Err(Stop::Malformed("a number out of its range")),
    }
}

/// An operation that is in a table has the shape the table gives it, which
/// the Python leans on when it reads one: `op.result`, `op.input`,
/// `op.callee` of a computed call.
pub(crate) fn check_shape(function: &Function, op: &NewOp<'_>) -> Result<(), Stop> {
    let (reads, makes) = (op.operands.len(), op.result_types.len());
    let shape = Described::of(&op.kind).is_none_or(|(_, held)| held.takes(reads, makes));
    let makes_one = !matches!(op.kind, Kind::Compute(_)) || makes == 1;
    if !(shape && makes_one) {
        return Err(Stop::NotRepeated(
            "an operation of another shape than its class has",
        ));
    }
    let is_held = match op.kind {
        Kind::Pcode(Pcode::Const { .. }) | Kind::Upstream(Upstream::Constant { .. }) => {
            function.widths[op.result_types[0].index()] >= 1
        }
        _ => true,
    };
    if leads_right(&op.kind, op.successors.len()) && is_held {
        Ok(())
    } else {
        Err(Stop::NotRepeated(
            "an operation of another shape than its class has",
        ))
    }
}

/// Whether an operation of this kind may lead to as many blocks as `leads`.
fn leads_right(kind: &Kind, leads: usize) -> bool {
    match kind {
        Kind::Cf(Cf::Branch) | Kind::Pcode(Pcode::Branch) => leads == 1,
        Kind::Cf(Cf::CondBranch { .. }) | Kind::Pcode(Pcode::CBranch) => leads == 2,
        Kind::Cf(Cf::Switch { handed, cases }) => leads == handed.len() && leads == cases.len() + 1,
        Kind::Pcode(Pcode::BranchInd { .. }) => true,
        other => other.does() == Does::Ends || leads == 0,
    }
}

fn check_operands(function: &Function, op: OpId) -> Result<(), Stop> {
    let values = function.values.len();
    if function[op]
        .operands
        .iter()
        .all(|value| value.index() < values)
    {
        Ok(())
    } else {
        Err(Stop::Malformed("a value is read that is not there"))
    }
}

/// Read who reads each value and which branches lead to each block, and link
/// them in that order.
fn read_lists(numbers: &mut Numbers<'_>, function: &mut Function) -> Result<(), Stop> {
    // Each link is put in one list and no more.
    let mut linked = vec![false; function.slot_count()];
    let mut link = |slot: Option<UseId>| {
        let slot = slot.ok_or(Stop::Malformed("an operand or successor that is not there"))?;
        if std::mem::replace(&mut linked[slot.index()], true) {
            return Err(Stop::Malformed("an operand or successor is listed twice"));
        }
        Ok(slot)
    };
    let ops = function.ops.len();
    let mut slots: Vec<UseId> = Vec::new();
    for value in (0..function.values.len()).map(ValueId::new) {
        slots.clear();
        for _ in 0..numbers.count()? {
            let op = OpId::new(numbers.one_of(ops)?);
            let index = numbers.below(u32::MAX as usize)?;
            if function[op].operands.get(index) != Some(&value) {
                return Err(Stop::Malformed("a reader that reads something else"));
            }
            slots.push(link(function.operand_slot(op, index))?);
        }
        function.set_readers(value, &slots);
    }
    for block in (0..function.blocks.len()).map(BlockId::new) {
        slots.clear();
        for _ in 0..numbers.count()? {
            let op = OpId::new(numbers.one_of(ops)?);
            let index = numbers.below(u32::MAX as usize)?;
            if function[op].successors.get(index) != Some(&block) {
                return Err(Stop::Malformed("a branch that leads somewhere else"));
            }
            slots.push(link(function.successor_slot(op, index))?);
        }
        function.set_branches(block, &slots);
    }
    if linked.contains(&false) {
        return Err(Stop::Malformed("an operand or successor is in no list"));
    }
    Ok(())
}

/// A branch hands each block as many values as the block takes: `flat.py`
/// writes no other.
fn check_what_a_branch_hands(function: &Function, op: OpId) -> Result<(), Stop> {
    if function.hands_what_is_taken(op) {
        Ok(())
    } else {
        Err(Stop::Malformed(
            "a branch hands on other than its blocks take",
        ))
    }
}

/// What `write` works out before it writes: which regions, blocks,
/// operations and values are still part of the function, and the number
/// each goes by in the answer.
///
/// What the Python wrote keeps its number. What was made here is numbered on
/// from there, in the order a walk of the function meets it, and what was
/// made and dropped again is left out. The walk goes region by region: the
/// function's own first, and the regions an operation holds once the
/// regions found before them are done.
struct Kept {
    regions: Vec<RegionId>,
    blocks: Vec<BlockId>,
    ops: Vec<OpId>,
    values: Vec<ValueId>,
    block_number: Vec<Option<u32>>,
    op_number: Vec<Option<u32>>,
    value_number: Vec<Option<u32>>,
    new_blocks: usize,
    new_ops: Vec<OpId>,
    new_values: Vec<ValueId>,
}

impl Kept {
    fn of(function: &Function) -> Self {
        let mut kept = Self {
            regions: vec![RegionId::TOP],
            blocks: Vec::new(),
            ops: Vec::new(),
            values: Vec::new(),
            block_number: vec![None; function.blocks.len()],
            op_number: vec![None; function.ops.len()],
            value_number: vec![None; function.values.len()],
            new_blocks: 0,
            new_ops: Vec::new(),
            new_values: Vec::new(),
        };
        let mut done = 0;
        while let Some(region) = kept.regions.get(done).copied() {
            done += 1;
            for block in function.blocks_of(region) {
                kept.keep_block(function, block);
            }
        }
        kept
    }

    fn keep_block(&mut self, function: &Function, block: BlockId) {
        let written = function.written;
        let number = if block.index() < written.blocks {
            block.0
        } else {
            self.new_blocks += 1;
            (written.blocks + self.new_blocks - 1) as u32
        };
        self.block_number[block.index()] = Some(number);
        self.blocks.push(block);
        for argument in &function[block].args {
            self.keep_value(*argument, written.values);
        }
        for op in function.ops_of(block) {
            let number = if op.index() < written.ops {
                op.0
            } else {
                self.new_ops.push(op);
                (written.ops + self.new_ops.len() - 1) as u32
            };
            self.op_number[op.index()] = Some(number);
            self.ops.push(op);
            for result in function.results(op) {
                self.keep_value(result, written.values);
            }
            self.regions.extend_from_slice(&function[op].regions);
        }
    }

    fn keep_value(&mut self, value: ValueId, written: usize) {
        let number = if value.index() < written {
            value.0
        } else {
            self.new_values.push(value);
            (written + self.new_values.len() - 1) as u32
        };
        self.value_number[value.index()] = Some(number);
        self.values.push(value);
    }

    fn block(&self, block: BlockId) -> Result<i64, Stop> {
        self.block_number[block.index()]
            .map(i64::from)
            .ok_or(Stop::NotRepeated("a block that is gone is still led to"))
    }

    fn op(&self, op: OpId) -> Result<i64, Stop> {
        self.op_number[op.index()]
            .map(i64::from)
            .ok_or(Stop::NotRepeated(
                "an operation that is gone still reads or branches",
            ))
    }

    /// How many readers a value has, and each as its operation and which
    /// operand of it.
    fn write_readers(
        &self,
        function: &Function,
        value: ValueId,
        out: &mut Vec<i64>,
    ) -> Result<(), Stop> {
        let at = out.len();
        out.push(0);
        for reader in function.readers(value) {
            out.extend([self.op(reader.op)?, i64::from(reader.index)]);
        }
        out[at] = ((out.len() - at - 1) / 2) as i64;
        Ok(())
    }

    /// How many arguments a block has and the value each is, then how many
    /// operations and which each is.
    fn write_block(
        &self,
        function: &Function,
        block: BlockId,
        out: &mut Vec<i64>,
    ) -> Result<(), Stop> {
        let arguments = &function[block].args;
        out.push(arguments.len() as i64);
        for argument in arguments {
            out.push(self.value(*argument)?);
        }
        let at = out.len();
        out.push(0);
        for op in function.ops_of(block) {
            out.push(self.op(op)?);
        }
        out[at] = (out.len() - at - 1) as i64;
        Ok(())
    }

    fn value(&self, value: ValueId) -> Result<i64, Stop> {
        if value == ValueId::ERASED {
            return Err(Stop::NotRepeated("a value that was erased is still read"));
        }
        self.value_number[value.index()]
            .map(i64::from)
            .ok_or(Stop::NotRepeated("a value that is gone is still read"))
    }
}

/// Describe a function as `put` of `flat.py` reads it. `answered` is what the
/// step that ran has to say, and goes second.
pub(crate) fn write(function: &Function, answered: i64) -> Result<Vec<i64>, Stop> {
    let kept = Kept::of(function);
    if kept.regions.len() != 1 || kept.new_blocks != 0 {
        return Err(Stop::NotRepeated(
            "a function with new blocks or regions is described as it was written",
        ));
    }
    let mut out = vec![FLAT, answered];

    let new_widths = &function.widths[function.written.types..];
    out.push(new_widths.len() as i64);
    out.extend(new_widths.iter().map(|width| i64::from(*width)));

    let made_there = |op: &OpId| {
        let kind = &function[*op].kind;
        matches!(kind, Kind::Compute(_) | Kind::Pcode(Pcode::Const { .. }))
    };
    if !kept.new_ops.iter().all(made_there) {
        return Err(Stop::NotRepeated(
            "an operation was made that the Python cannot make",
        ));
    }
    write_new(function, &kept, &mut out)?;

    out.push(kept.blocks.len() as i64);
    for block in &kept.blocks {
        out.push(i64::from(block.0));
        kept.write_block(function, *block, &mut out)?;
    }

    for op in &kept.ops {
        let held = &function[*op];
        out.push(held.operands.len() as i64);
        for value in &held.operands {
            out.push(kept.value(*value)?);
        }
        out.push(held.successors.len() as i64);
        for successor in &held.successors {
            if function[*successor].region.is_none() {
                return Err(Stop::NotRepeated("a branch leads to a block that is gone"));
            }
            out.push(i64::from(successor.0));
        }
        // The Python has a branch two ways say what its blocks take.
        if !function.hands_what_is_taken(*op) {
            return Err(Stop::NotRepeated(
                "a branch hands on other than its blocks take",
            ));
        }
    }

    for value in &kept.values {
        kept.write_readers(function, *value, &mut out)?;
    }
    for block in &kept.blocks {
        let at = out.len();
        out.push(0);
        for branch in function.branches_to(*block) {
            out.extend([kept.op(branch.op)?, i64::from(branch.index)]);
        }
        out[at] = ((out.len() - at - 1) / 2) as i64;
    }
    Ok(out)
}

/// Describe a function that structured control flow was made in, as
/// `put_nested` of `flat.py` reads it. `answered` is what the step that ran
/// has to say, and goes second.
///
/// Only a function all of whose branches were lifted is described so: an
/// operation that still leads to a block is a stop.
pub(crate) fn write_nested(function: &Function, answered: i64) -> Result<Vec<i64>, Stop> {
    let kept = Kept::of(function);
    if kept
        .ops
        .iter()
        .any(|op| !function[*op].successors.is_empty())
    {
        return Err(Stop::NotRepeated(BRANCH_LEFT));
    }
    let mut out = vec![NESTED, answered];

    let new_widths = &function.widths[function.written.types..];
    out.push(new_widths.len() as i64);
    out.extend(new_widths.iter().map(|width| i64::from(*width)));

    write_new(function, &kept, &mut out)?;

    out.push(kept.new_blocks as i64);
    out.push(kept.regions.len() as i64);
    for region in &kept.regions {
        out.push(match function[*region].holder {
            Some(holder) => kept.op(holder)?,
            None => -1,
        });
        let at = out.len();
        out.push(0);
        for block in function.blocks_of(*region) {
            out.push(kept.block(block)?);
            kept.write_block(function, block, &mut out)?;
            out[at] += 1;
        }
    }

    for op in &kept.ops {
        let held = &function[*op];
        out.push(held.operands.len() as i64);
        for value in &held.operands {
            out.push(kept.value(*value)?);
        }
    }
    for value in &kept.values {
        kept.write_readers(function, *value, &mut out)?;
    }
    Ok(out)
}

/// What was made here and is still there, for `rebuild.py` to make: how many
/// operations, and each as its class, what it carries, how many results it
/// has and the type of each; then how many values, and what each is of.
fn write_new(function: &Function, kept: &Kept, out: &mut Vec<i64>) -> Result<(), Stop> {
    out.push(kept.new_ops.len() as i64);
    for op in &kept.new_ops {
        let made = &function[*op];
        write_kind(made, out)?;
        out.push(i64::from(made.results));
        let types = function.results(*op).map(|result| function[result].ty);
        out.extend(types.map(|ty| i64::from(ty.0)));
    }
    out.push(kept.new_values.len() as i64);
    for value in &kept.new_values {
        match function[*value].def {
            Def::Result { op, index } => out.extend([0, kept.op(op)?, i64::from(index)]),
            Def::Argument { .. } => out.extend([1, i64::from(function[*value].ty.0)]),
        }
    }
    Ok(())
}

/// The class of an operation and what it carries, as [`read_kind`] reads them.
fn write_kind(op: &Op, out: &mut Vec<i64>) -> Result<(), Stop> {
    let (class, names) = match (op.kind.opcode(), Described::of(&op.kind)) {
        (Some(opcode), _) => (i64::from(opcode.number()), &[][..]),
        (None, Some((place, described))) => (NAMED + place as i64, described.properties),
        (None, None) => {
            return Err(Stop::NotRepeated(
                "an operation of a class that is not made anew",
            ));
        }
    };
    let carried = op.kind.properties();
    let count = carried.len() + usize::from(op.at.is_some());
    out.extend([class, i64::from(op.more), count as i64]);
    if let Some(at) = op.at {
        out.extend([0, form::ADDRESS, at as i64]);
    }
    for (name, attr) in &carried {
        let place = names.iter().position(|held| *held.name == **name);
        let place = place.ok_or(Stop::NotRepeated("a property its class has not"))?;
        out.push(place as i64 + 1);
        write_attr(attr, out)?;
    }
    Ok(())
}

/// An attribute, as [`read_attr`] reads it.
fn write_attr(attr: &Attr, out: &mut Vec<i64>) -> Result<(), Stop> {
    match attr {
        Attr::Unit => out.push(form::UNIT),
        Attr::Int(number) => out.extend([form::INT, *number]),
        Attr::Address(address) => out.extend([form::ADDRESS, *address as i64]),
        Attr::Text(text) => {
            out.extend([form::TEXT, text.len() as i64]);
            out.extend(text.bytes().map(i64::from));
        }
        Attr::Place(place) => {
            let size = i64::from(place.size);
            out.push(form::PLACE);
            out.extend(match place.stack_offset() {
                Some(offset) => [STACK_SPACE, offset, size],
                None => [i64::from(place.space), place.offset as i64, size],
            });
        }
        Attr::List(held) => {
            out.extend([form::LIST, held.len() as i64]);
            held.iter().try_for_each(|attr| write_attr(attr, out))?;
        }
        Attr::Counts(counts) => {
            out.extend([form::COUNTS, counts.len() as i64]);
            out.extend(counts.iter().map(|count| i64::from(*count)));
        }
        Attr::Ints(numbers) => {
            out.extend([form::INTS, numbers.len() as i64]);
            out.extend(numbers);
        }
        Attr::Number { value: number, .. } => {
            let words = number.as_limbs();
            let held = words
                .iter()
                .rposition(|word| *word != 0)
                .map_or(0, |last| last + 1);
            out.extend([form::NUMBER, held as i64]);
            out.extend(words[..held].iter().map(|word| *word as i64));
        }
        Attr::Other(_) => {
            return Err(Stop::NotRepeated("an attribute there is no form for"));
        }
    }
    Ok(())
}

/// A function written whole, as `write` of `flat.py` writes one when it is
/// given the language's spaces: every number of it, so that `build` there
/// makes the function anew.
///
/// Types are numbered in the order a walk of the function meets them, as the
/// Python numbers them, so the two write one function alike.
pub(crate) fn write_whole(function: &Function) -> Result<Vec<i64>, Stop> {
    let mut whole = Whole::of(function);
    let mut body = vec![whole.blocks.len() as i64];
    for block in whole.blocks.clone() {
        let arguments = &function[block].args;
        body.push(arguments.len() as i64);
        for argument in arguments {
            body.push(whole.type_number(function[*argument].ty)?);
        }
        let at = body.len();
        body.push(0);
        for op in function.ops_of(block) {
            whole.write_op(op, &mut body)?;
        }
        body[at] = function.ops_of(block).count() as i64;
    }
    for value in &whole.values {
        let at = body.len();
        body.push(0);
        for reader in function.readers(*value) {
            body.extend([whole.op(reader.op)?, i64::from(reader.index)]);
        }
        body[at] = ((body.len() - at - 1) / 2) as i64;
    }
    for block in &whole.blocks {
        let at = body.len();
        body.push(0);
        for branch in function.branches_to(*block) {
            body.extend([whole.op(branch.op)?, i64::from(branch.index)]);
        }
        body[at] = ((body.len() - at - 1) / 2) as i64;
    }

    let mut out = vec![VERSION, whole.widths.len() as i64];
    out.extend(whole.widths.iter().map(|width| i64::from(*width)));
    // No operation of a class known only by what it does is written whole.
    out.push(0);
    out.extend(body);
    Ok(out)
}

/// What [`write_whole`] keeps as it goes: the number each block, operation and
/// value of the function goes by, and the types met so far.
struct Whole<'a> {
    function: &'a Function,
    blocks: Vec<BlockId>,
    /// The values, in the order they are numbered.
    values: Vec<ValueId>,
    block_number: Vec<Option<u32>>,
    op_number: Vec<Option<u32>>,
    value_number: Vec<Option<u32>>,
    /// The widths of the types met, in the order they were met.
    widths: Vec<i32>,
    type_number: FxHashMap<i32, i64>,
}

impl<'a> Whole<'a> {
    /// Number what is in the function: a block's arguments, then the results
    /// of its operations, block after block.
    fn of(function: &'a Function) -> Self {
        let mut whole = Self {
            function,
            blocks: function.blocks_in_order().collect(),
            values: Vec::new(),
            block_number: vec![None; function.blocks.len()],
            op_number: vec![None; function.ops.len()],
            value_number: vec![None; function.values.len()],
            widths: Vec::new(),
            type_number: FxHashMap::default(),
        };
        let mut ops = 0;
        for (number, block) in whole.blocks.clone().into_iter().enumerate() {
            whole.block_number[block.index()] = Some(number as u32);
            let results = function.ops_of(block).flat_map(|op| function.results(op));
            let arguments = function[block].args.iter().copied();
            for value in arguments.chain(results) {
                whole.value_number[value.index()] = Some(whole.values.len() as u32);
                whole.values.push(value);
            }
            for op in function.ops_of(block) {
                whole.op_number[op.index()] = Some(ops);
                ops += 1;
            }
        }
        whole
    }

    fn op(&self, op: OpId) -> Result<i64, Stop> {
        self.op_number[op.index()]
            .map(i64::from)
            .ok_or(Stop::NotRepeated(
                "an operation that is gone still reads or branches",
            ))
    }

    fn value(&self, value: ValueId) -> Result<i64, Stop> {
        if value == ValueId::ERASED {
            return Err(Stop::NotRepeated("a value that was erased is still read"));
        }
        self.value_number[value.index()]
            .map(i64::from)
            .ok_or(Stop::NotRepeated("a value that is gone is still read"))
    }

    fn block(&self, block: BlockId) -> Result<i64, Stop> {
        self.block_number[block.index()]
            .map(i64::from)
            .ok_or(Stop::NotRepeated("a branch leads to a block that is gone"))
    }

    /// The number of a type, which is the next one if its width is new.
    fn type_number(&mut self, ty: TypeId) -> Result<i64, Stop> {
        let width = self.function.widths[ty.index()];
        if width <= 0 {
            return Err(Stop::NotRepeated("a value that is no plain integer"));
        }
        let next = self.widths.len() as i64;
        let number = *self.type_number.entry(width).or_insert(next);
        if number == next {
            self.widths.push(width);
        }
        Ok(number)
    }

    fn write_op(&mut self, op: OpId, out: &mut Vec<i64>) -> Result<(), Stop> {
        let function = self.function;
        let held = &function[op];
        if held.more != 0 {
            return Err(Stop::NotRepeated(
                "an operation carries what was not written",
            ));
        }
        write_kind(held, out)?;
        out.push(held.operands.len() as i64);
        for value in &held.operands {
            out.push(self.value(*value)?);
        }
        out.push(i64::from(held.results));
        for result in function.results(op) {
            out.push(self.type_number(function[result].ty)?);
        }
        out.push(held.successors.len() as i64);
        for successor in &held.successors {
            out.push(self.block(*successor)?);
        }
        // The Python has a branch hand each block as many values as it takes.
        if !function.hands_what_is_taken(op) {
            return Err(Stop::NotRepeated(
                "a branch hands on other than its blocks take",
            ));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::Build;
    use crate::kinds::High;

    const ADD: i64 = Opcode::IntAdd.number() as i64;

    /// The class of an operation that is no computation, by its name.
    fn class(name: &str) -> i64 {
        let place = Kind::described().position(|held| held.name == name);
        NAMED + place.unwrap() as i64
    }

    /// The numbers with `old`, which they hold just once, made `new`.
    fn changed(numbers: &[i64], old: &[i64], new: &[i64]) -> Vec<i64> {
        let starts = 0..=numbers.len() - old.len();
        let mut found = starts.filter(|at| numbers[*at..].starts_with(old));
        let at = found.next().expect("the numbers to change are there");
        assert_eq!(found.next(), None, "{old:?} is there twice");
        let mut numbers = numbers.to_vec();
        numbers.splice(at..at + old.len(), new.iter().copied());
        numbers
    }

    /// Why a function is refused.
    fn refusal(numbers: &[i64]) -> Stop {
        read(numbers).err().expect("it is refused")
    }

    /// The function `small` of `tests/unit/test_flat.py`, as that test pins
    /// it: three blocks, the first going to the last and the last to the
    /// middle one, which ends the function.
    #[rustfmt::skip]
    fn small() -> Vec<i64> {
        let (constant, go) = (class("pcode.const"), class("cf.br"));
        vec![
            VERSION,
            // One type, 32 bits wide, and one other class, which ends a block.
            1, 32,
            1, 1, 0,
            3,
            // The first block takes one argument and holds four operations.
            // None carries what only the Python knows, and the constant
            // carries its number.
            1, 0,
            4,
            constant, 0, 1, 1, form::NUMBER, 1, 5, 0, 1, 0, 0,
            ADD, 0, 0, 2, 0, 1, 1, 0, 0,
            ADD, 0, 0, 2, 2, 2, 1, 0, 0,
            go, 0, 0, 1, 2, 0, 1, 2,
            1, 0,
            1,
            OTHER, 0, 0, 1, 4, 0, 0,
            1, 0,
            1,
            go, 0, 0, 1, 5, 0, 1, 1,
            // Who reads each of the six values.
            1, 1, 0,
            1, 1, 1,
            3, 3, 0, 2, 1, 2, 0,
            0,
            1, 4, 0,
            1, 5, 0,
            // Which branches lead to each of the three blocks.
            0,
            1, 5, 0,
            1, 3, 0,
        ]
    }

    /// The constant in it.
    fn five() -> Pcode {
        let value = Number::from(5);
        Pcode::Const { value }
    }

    /// What describes `small` when nothing was done to it.
    #[rustfmt::skip]
    const SMALL_UNCHANGED: &[i64] = &[
        1, 7,
        0, 0, 0,
        3,
        0, 1, 0, 4, 0, 1, 2, 3,
        1, 1, 4, 1, 4,
        2, 1, 5, 1, 5,
        // The operands and successors of each of the six operations.
        0, 0,
        2, 0, 1, 0,
        2, 2, 2, 0,
        1, 2, 1, 2,
        1, 4, 0,
        1, 5, 1, 1,
        1, 1, 0,
        1, 1, 1,
        3, 3, 0, 2, 1, 2, 0,
        0,
        1, 4, 0,
        1, 5, 0,
        0,
        1, 5, 0,
        1, 3, 0,
    ];

    #[test]
    fn a_function_read_and_written_is_described_as_it_was() {
        let function = read(&small()).unwrap();
        assert_eq!(function.written.ops, 6);
        assert_eq!(function.written.values, 6);
        assert_eq!(function[OpId::new(0)].kind, five());
        assert_eq!(write(&function, 7).unwrap(), SMALL_UNCHANGED);
    }

    #[test]
    fn what_is_made_is_numbered_on_from_what_was_written() {
        let mut function = read(&small()).unwrap();
        let wide = function.int_type(32);
        let first = function.blocks_in_order().next().unwrap();
        let argument = function[first].args[0];
        let number = Number::from_limbs([u64::MAX, 2, 3, 4, 0, 0, 0, 0]);
        let made = function.make_constant(wide, number);
        let dropped = function.make(Opcode::IntAdd, &[argument, argument], wide);
        function.erase_op(dropped, true).unwrap();
        let last = function[first].last_op.unwrap();
        function.insert_before(made, last).unwrap();

        let answer = write(&function, 0).unwrap();
        // One new type, one new operation that carries its number in four
        // words, the lowest first, and makes one value of that type, and one
        // new value, the first of that operation. The operation made and
        // dropped is nowhere.
        let constant = class("pcode.const");
        #[rustfmt::skip]
        let made = [
            1, 256,
            1, constant, 0, 1, 1, form::NUMBER, 4, -1, 2, 3, 4, 1, 1,
            1, 0, 6, 0,
        ];
        assert_eq!(answer[2..21], made);
        // The first block now holds five operations, the new one fourth.
        assert_eq!(answer[22..31], [0, 1, 0, 5, 0, 1, 2, 6, 3]);
    }

    /// A function whose first block takes a truth value and goes one of two
    /// ways by it, both leading to the last block.
    fn diamond() -> Function {
        let mut build = Build::new(&[1]);
        let entry = build.block(&[0]);
        let (then, other, after) = (build.block(&[]), build.block(&[]), build.block(&[]));
        let flag = build.argument(entry, 0);
        build.split(entry, flag, (then, &[]), (other, &[]));
        build.branch(then, after, &[]);
        build.branch(other, after, &[]);
        build.other(after, &[], &[]);
        build.done()
    }

    #[test]
    fn a_lifted_function_is_described_region_by_region() {
        let mut function = diamond();
        assert_eq!(
            write_nested(&function, 0),
            Err(Stop::NotRepeated(BRANCH_LEFT))
        );

        crate::cfg_to_scf::lift(&mut function).unwrap();
        let [constant, branch, yields] = ["arith.constant", "scf.if", "scf.yield"].map(class);
        #[rustfmt::skip]
        let expected = vec![
            NESTED, 0,
            // One new type, 32 bits wide.
            1, 32,
            // Four new operations, numbered on from the four that were written:
            // a constant of that type, which is zero and so has no words, the
            // `scf.if`, and the two that end its regions.
            4,
            constant, 0, 1, 1, form::NUMBER, 0, 1, 1,
            branch, 0, 0, 0,
            yields, 0, 0, 0,
            yields, 0, 0, 0,
            // One new value: what operation 4 makes first.
            1, 0, 4, 0,
            // No new block, and three regions. The function's own has block 0,
            // which takes value 0 and holds operations 4, 5 and 3.
            0, 3,
            -1, 1, 0, 1, 0, 3, 4, 5, 3,
            // Operation 5 holds the other two, of one block each.
            5, 1, 1, 0, 1, 6,
            5, 1, 2, 0, 1, 7,
            // What each operation reads, as the walk met them: only the
            // `scf.if` reads, and it reads value 0.
            0, 1, 0, 0, 0, 0,
            // Who reads each value: operation 5 reads value 0 first, and
            // nobody reads the constant any more.
            1, 5, 0, 0,
        ];
        assert_eq!(write_nested(&function, 0), Ok(expected));
    }

    #[test]
    fn numbers_that_are_no_function_are_refused() {
        let small = small();
        let refused = |numbers: &[i64]| {
            let why = refusal(numbers);
            assert!(matches!(why, Stop::Malformed(_)), "{why:?}");
        };
        refused(&small[..small.len() - 1]);
        refused(&[&small[..], &[0]].concat());
        // The first sum reads a value that is not there.
        refused(&changed(
            &small,
            &[ADD, 0, 0, 2, 0, 1],
            &[ADD, 0, 0, 2, 99, 1],
        ));
        // A reader is named that reads something else.
        let readers = [0, 1, 1, 0, 1, 1, 1, 3];
        let wrong = [0, 1, 2, 0, 1, 1, 1, 3];
        refused(&changed(&small, &readers[1..], &wrong[1..]));
        // More blocks than there are numbers left.
        assert_eq!(small[6], 3);
        let mut huge_count = small.clone();
        huge_count[6] = i64::MAX;
        refused(&huge_count);
    }

    #[test]
    fn a_constant_is_as_many_words_as_it_needs() {
        let held = [form::NUMBER, 1, 5];
        let of_words = |words: &[i64]| {
            let mut wide = small();
            wide[2] = 512;
            let count = [form::NUMBER, words.len() as i64];
            read(&changed(&wide, &held, &[&count, words].concat()))
        };
        let number_of = |words: &[i64]| match of_words(words).unwrap()[OpId::new(0)].kind {
            Kind::Pcode(Pcode::Const { value }) => value,
            ref other => panic!("{other:?}"),
        };
        assert_eq!(number_of(&[]), Number::ZERO);
        let four = Number::from_limbs([5, 0, u64::MAX, 3, 0, 0, 0, 0]);
        assert_eq!(number_of(&[5, 0, -1, 3]), four);
        assert_eq!(number_of(&[-1; 8]), Number::MAX);
        // There is no number of nine words.
        let too_many = Stop::Malformed("a number out of its range");
        assert_eq!(of_words(&[1; 9]).err(), Some(too_many));
    }

    #[test]
    fn a_constant_is_of_any_width_there_is() {
        let mut wide = small();
        for width in [8, 512, 520, i64::from(i32::MAX)] {
            wide[2] = width;
            assert!(read(&wide).is_ok(), "{width}");
        }
        wide[2] = -1;
        assert!(matches!(refusal(&wide), Stop::NotRepeated(_)));
    }

    /// A function as a front end leaves it, written whole: it reads the
    /// register at 8, writes it back, calls 0x2000 and returns.
    #[rustfmt::skip]
    fn whole() -> Vec<i64> {
        let [reads, writes, calls, leaves] =
            ["pcode.read", "pcode.write", "pcode.call", "pcode.return"].map(class);
        vec![
            VERSION,
            1, 64,
            0,
            // One block, of no arguments and four operations: each its class,
            // the address it came from and what more it carries, what it reads,
            // what it makes and where it leads.
            1,
            0,
            4,
            reads, 0, 2, 0, form::ADDRESS, 0x1000, 1, form::PLACE, 2, 8, 8, 0, 1, 0, 0,
            writes, 0, 2, 0, form::ADDRESS, 0x1000, 1, form::PLACE, 2, 8, 8, 1, 0, 0, 0,
            calls, 0, 2, 0, form::ADDRESS, 0x1004, 1, form::ADDRESS, 0x2000, 0, 0, 0,
            leaves, 0, 1, 0, form::ADDRESS, 0x1009, 0, 0, 0,
            // The one value is read by the write, and nothing leads to the block.
            1, 1, 0,
            0,
        ]
    }

    #[test]
    fn a_function_written_whole_is_written_back_number_for_number() {
        let function = read(&whole()).unwrap();
        let varnode = Place {
            space: 2,
            offset: 8,
            size: 8,
        };
        let first = &function[OpId::new(0)];
        assert_eq!(first.at, Some(0x1000));
        assert_eq!(first.kind, Pcode::Read { varnode });
        assert_eq!(function[OpId::new(2)].kind, Pcode::call(0x2000));
        assert_eq!(write_whole(&function).unwrap(), whole());
    }

    /// A computed call in SSA form, written whole: the block is given where
    /// the call goes and what it passes, and returns what comes back.
    #[rustfmt::skip]
    fn computed() -> Vec<i64> {
        let (calls, leaves) = (class("pcode.callind"), class("pcode.return"));
        vec![
            VERSION,
            1, 64,
            0,
            // One block of two arguments and two operations. The call names
            // the register its one argument arrives in and the register its
            // result comes back in.
            1,
            2, 0, 0,
            2,
            calls, 0, 3, 0, form::ADDRESS, 0x1000,
                1, form::LIST, 1, form::PLACE, 2, 0, 8,
                2, form::LIST, 1, form::PLACE, 2, 8, 8,
                2, 0, 1, 1, 0, 0,
            leaves, 0, 0, 1, 2, 0, 0,
            // Each argument is read by the call, and its result by the return.
            1, 0, 0,
            1, 0, 1,
            1, 1, 0,
            0,
        ]
    }

    #[test]
    fn a_call_in_ssa_form_is_read_and_written_with_its_registers() {
        let function = read(&computed()).unwrap();
        let register = |offset| Place {
            space: 2,
            offset,
            size: 8,
        };
        let called = Pcode::computed_call().with_registers(&[register(0)], &[register(8)]);
        assert_eq!(function[OpId::new(0)].kind, called);
        assert_eq!(write_whole(&function).unwrap(), computed());
    }

    /// A function as the steps after SSA form leave one, written whole:
    /// what a slot of the stack frame held on entry, an object in the frame,
    /// a call by name, and a call of each kind cut down to its arguments.
    #[rustfmt::skip]
    fn raised() -> Vec<i64> {
        let [input, variable, named, known, computed, leaves] = [
            "pcode.input", "high.var", "high.call",
            "pcode.call", "pcode.callind", "pcode.return",
        ].map(class);
        vec![
            VERSION,
            1, 64,
            0,
            1,
            0,
            6,
            // The slot sixteen bytes below the stack pointer on entry.
            input, 0, 1, 1, form::PLACE, -1, -16, 8, 0, 1, 0, 0,
            // An object of 24 bytes that starts 32 below it.
            variable, 0, 2, 1, form::INT, -32, 2, form::INT, 24, 0, 1, 0, 0,
            // A call of `pow`, whose second argument is a floating-point
            // number, as its result is.
            named, 0, 4, 0, form::ADDRESS, 0x1000, 1, form::TEXT, 3, 112, 111, 119,
                2, form::COUNTS, 1, 1, 3, form::UNIT, 2, 0, 1, 0, 0,
            // A call of 0x2000 whose result comes back in a register, and a
            // computed call with none.
            known, 0, 3, 0, form::ADDRESS, 0x1004, 1, form::ADDRESS, 0x2000,
                3, form::LIST, 1, form::PLACE, 2, 0, 8, 1, 0, 1, 0, 0,
            computed, 0, 2, 0, form::ADDRESS, 0x1008, 2, form::LIST, 0, 2, 1, 2, 0, 0,
            leaves, 0, 0, 0, 0, 0,
            // Who reads each of the three values.
            2, 3, 0, 2, 0,
            2, 4, 0, 2, 1,
            1, 4, 1,
            0,
        ]
    }

    #[test]
    fn what_the_steps_after_ssa_form_make_is_read_and_written() {
        let function = read(&raised()).unwrap();
        let is = |op: usize, kind: Kind| assert_eq!(function[OpId::new(op)].kind, kind);
        let varnode = Place::stack(-16, 8);
        is(0, Pcode::Input { varnode }.into());
        let (offset, size) = (-32, 24);
        is(1, High::Var { offset, size }.into());
        let named = High::Call {
            callee: "pow".into(),
            reals: Some(vec![1]),
            returns_real: true,
        };
        is(2, named.into());
        let known = Pcode::Call {
            target: 0x2000,
            inputs: None,
            outputs: Some(vec![Place {
                space: 2,
                offset: 0,
                size: 8,
            }]),
            reals: None,
            returns_real: false,
        };
        is(3, known.into());
        let computed = Pcode::CallInd {
            inputs: None,
            outputs: Some(Vec::new()),
            reals: None,
            returns_real: false,
        };
        is(4, computed.into());
        assert_eq!(write_whole(&function).unwrap(), raised());
    }

    /// A block that goes by the number it takes: to a block that takes one
    /// value by default, to one that takes none for -1, and to the first
    /// again for 5.
    #[rustfmt::skip]
    fn chosen() -> Vec<i64> {
        let [switch, leaves] = ["cf.switch", "pcode.return"].map(class);
        vec![
            VERSION,
            1, 32,
            0,
            3,
            1, 0,
            1,
            switch, 0, 2, 1, form::COUNTS, 3, 1, 0, 1, 2, form::INTS, 2, -1, 5,
                3, 0, 0, 0, 0, 3, 1, 2, 1,
            1, 0,
            1,
            leaves, 0, 0, 0, 0, 0,
            0,
            1,
            leaves, 0, 0, 0, 0, 0,
            // Who reads the two values, and what leads to the three blocks.
            3, 0, 2, 0, 1, 0, 0,
            0,
            0,
            2, 0, 2, 0, 0,
            1, 0, 1,
        ]
    }

    #[test]
    fn a_switch_says_what_it_goes_by_and_hands_each_block() {
        let chosen = chosen();
        let function = read(&chosen).unwrap();
        let switch = Cf::Switch {
            handed: vec![1, 0, 1],
            cases: vec![-1, 5],
        };
        assert_eq!(function[OpId::new(0)].kind, switch);
        assert_eq!(write_whole(&function).unwrap(), chosen);
        // It hands each block what the block takes, and has a number for each
        // but the default.
        let hands = [form::COUNTS, 3, 1, 0, 1];
        let other = changed(&chosen, &hands, &[form::COUNTS, 3, 1, 1, 0]);
        let amiss = Stop::Malformed("a branch hands on other than its blocks take");
        assert_eq!(refusal(&other), amiss);
        let shape = Stop::NotRepeated("an operation of another shape than its class has");
        let fewer = changed(&chosen, &[form::INTS, 2, -1, 5], &[form::INTS, 1, 5]);
        assert_eq!(refusal(&fewer), shape);
        let fewer = changed(&chosen, &hands, &[form::COUNTS, 2, 1, 1]);
        assert_eq!(refusal(&fewer), shape);
    }

    #[test]
    fn an_operation_that_carries_or_is_shaped_as_its_class_is_not_is_refused() {
        let raised = raised();
        let refused = |old: &[i64], new: &[i64], why: &Stop| {
            assert_eq!(refusal(&changed(&raised, old, new)), *why, "{new:?}");
        };
        let carries = Stop::Malformed("an operation carries what its class has not");
        let shape = Stop::NotRepeated("an operation of another shape than its class has");
        // An object in the frame has a number for its offset and no name,
        // and does not go without its size.
        let object = [form::INT, -32, 2, form::INT, 24];
        refused(&object, &[form::TEXT, 0, 2, form::INT, 24], &carries);
        let variable = class("high.var");
        let whole = [&[variable, 0, 2, 1][..], &object].concat();
        refused(&whole, &[variable, 0, 1, 1, form::INT, -32], &carries);
        // It makes one value and reads none.
        refused(&[24, 0, 1, 0, 0], &[24, 0, 0, 0], &shape);
        refused(&[24, 0, 1, 0, 0], &[24, 1, 0, 1, 0, 0], &shape);
        // A call by name has a name, and leads nowhere.
        let name = [form::TEXT, 3, 112, 111, 119];
        refused(&name, &[form::INT, 3], &carries);
        refused(
            &[form::UNIT, 2, 0, 1, 0, 0],
            &[form::UNIT, 2, 0, 1, 0, 1, 0],
            &shape,
        );
    }

    #[test]
    fn types_are_numbered_as_a_walk_of_the_function_meets_them() {
        let mut function = read(&whole()).unwrap();
        // An input one byte wide is put first. Its type was made last, and is
        // now the first a walk meets.
        let byte = function.int_type(1);
        let varnode = Place {
            space: 2,
            offset: 0,
            size: 1,
        };
        let input = NewOp::reading(Pcode::Input { varnode }, &[]);
        let input = function.create(input.making(&[byte]));
        let first = function[BlockId::new(0)].first_op.unwrap();
        function.insert_before(input, first).unwrap();

        let written = write_whole(&function).unwrap();
        assert_eq!(written[..5], [VERSION, 2, 8, 64, 0]);
        // The block now has five operations. The input makes value 0, of
        // type 0, so the read makes value 1, of type 1, and the write reads it.
        let [input, reads, writes] = ["pcode.input", "pcode.read", "pcode.write"].map(class);
        #[rustfmt::skip]
        let block = [
            1,
            0,
            5,
            input, 0, 1, 1, form::PLACE, 2, 0, 1, 0, 1, 0, 0,
            reads, 0, 2, 0, form::ADDRESS, 0x1000, 1, form::PLACE, 2, 8, 8, 0, 1, 1, 0,
            writes, 0, 2, 0, form::ADDRESS, 0x1000, 1, form::PLACE, 2, 8, 8, 1, 1, 0, 0,
        ];
        assert_eq!(written[5..5 + block.len()], block);
        // Nobody reads the input, and the write is the operation at 2 now.
        assert_eq!(written[written.len() - 5..], [0, 1, 2, 0, 0]);
        // Read again, it is written the same.
        assert_eq!(write_whole(&read(&written).unwrap()).unwrap(), written);
    }

    /// Requires that a call by its name, which is one letter long, is not
    /// read once `new` is in place of `old`, and why.
    fn refused_in_a_call(old: &[i64], new: &[i64], why: &'static str) {
        #[rustfmt::skip]
        let numbers = [
            VERSION, 0, 0,
            1, 0, 1,
            class("high.call"), 0, 2, 0, form::ADDRESS, 0x1000, 1, form::TEXT, 1, 104,
                0, 0, 0,
            0,
        ];
        assert!(read(&numbers).is_ok());
        let numbers = changed(&numbers, old, new);
        assert_eq!(refusal(&numbers), Stop::Malformed(why), "{new:?}");
    }

    #[test]
    fn what_is_no_attribute_is_refused() {
        let refused = refused_in_a_call;
        let name = [1, form::TEXT, 1, 104];
        let range = "a number out of its range";
        // A property is named by its place among those the class has: three.
        refused(&name, &[4, form::TEXT, 1, 104], range);
        refused(&name, &[1, 9, 1, 104], "an attribute of no form there is");
        // A text is bytes that spell something.
        refused(&name, &[1, form::TEXT, 1, 256], range);
        refused(&name, &[1, form::TEXT, 1, 0xff], "a text that is no text");
        refused(&name, &[1, form::TEXT, i64::MAX, 104], range);
        // A place is in a space, or in the stack frame, which is space -1.
        let place = |space| [1, form::PLACE, space, 0, 8];
        refused(
            &name,
            &place(2),
            "an operation carries what its class has not",
        );
        refused(&name, &place(-2), range);
        refused(&name, &place(i64::from(u32::MAX)), range);
        // What a list holds is no list.
        let nested = [1, form::LIST, 1, form::LIST, 0];
        refused(&name, &nested, "an attribute of no form there is");
        // An operation came from an address.
        let at = [0, form::ADDRESS, 0x1000];
        refused(&at, &[0, form::INT, 0x1000], "an address that is none");
    }

    #[test]
    fn what_an_operation_carries_is_in_the_order_of_its_table() {
        let (at, name) = ([0, form::ADDRESS, 0x1000], [1, form::TEXT, 1, 104]);
        let why = "what an operation carries is out of order";
        let twice = [&[3], &at[..], &at, &name].concat();
        refused_in_a_call(&[&[2], &at[..], &name].concat(), &twice, why);
        let turned = [&name[..], &at].concat();
        refused_in_a_call(&[&at[..], &name].concat(), &turned, why);
    }

    #[test]
    fn a_class_is_a_computation_or_has_a_place_in_the_tables() {
        for none in [-1, 0, 45, 199, 299, OTHER, i64::MAX] {
            refused_in_a_call(&[class("high.call")], &[none], "a class that is none");
        }
    }

    fn left(function: &Function) -> Option<Stop> {
        write_whole(function).err()
    }

    #[test]
    fn what_only_the_python_knows_of_an_operation_goes_with_it() {
        let (small, call) = (small(), class("pcode.call"));
        // A constant that carries more than its number is a constant.
        let constant = class("pcode.const");
        let function = read(&changed(&small, &[constant, 0], &[constant, 7])).unwrap();
        let first = &function[OpId::new(0)];
        assert_eq!((first.more, &first.kind), (7, &five().into()));
        // A call that was written without where it goes is one of the
        // Python's own, and does what a call does.
        let returned = [OTHER, 0, 0, 1, 4];
        let numbers = changed(&small, &returned, &[call, 3, 0, 1, 4]);
        let function = read(&numbers).unwrap();
        let foreign = Foreign {
            class: call as u32,
            does: Does::Acts,
        };
        let written = &function[OpId::new(4)];
        assert_eq!((written.more, &written.kind), (3, &foreign.into()));
        // It has to say that there is more.
        let numbers = changed(&small, &returned, &[call, 0, 0, 1, 4]);
        let why = "an operation carries what its class has not";
        assert_eq!(refusal(&numbers), Stop::Malformed(why));
    }

    #[test]
    fn an_operation_of_another_class_has_an_address_and_no_more() {
        let noted = [OTHER, 2, 1, 0, form::ADDRESS, 0x1000, 1, 4];
        let numbers = changed(&small(), &[OTHER, 0, 0, 1, 4], &noted);
        let function = read(&numbers).unwrap();
        let written = &function[OpId::new(4)];
        assert_eq!((written.more, written.at), (2, Some(0x1000)));
    }

    #[test]
    fn a_function_that_cannot_be_made_anew_is_not_written_whole() {
        // One of its operations carries what was not written.
        let mut function = read(&whole()).unwrap();
        function[OpId::new(1)].more = 1;
        let why = "an operation carries what was not written";
        assert_eq!(left(&function), Some(Stop::NotRepeated(why)));

        // An operation of a class known only by its facts.
        let mut build = Build::new(&[32]);
        let block = build.block(&[]);
        build.other(block, &[], &[]);
        let why = "an operation of a class that is not made anew";
        assert_eq!(left(&build.done()), Some(Stop::NotRepeated(why)));

        // A value that was erased and is still read.
        let mut function = read(&whole()).unwrap();
        function.erase_op(OpId::new(0), false).unwrap();
        let why = "a value that was erased is still read";
        assert_eq!(left(&function), Some(Stop::NotRepeated(why)));
    }

    #[test]
    fn a_branch_that_hands_on_other_than_its_blocks_take_is_not_written_whole() {
        // Two values to a block that takes one.
        let mut build = Build::new(&[32]);
        let (entry, after) = (build.block(&[0]), build.block(&[0]));
        let x = build.argument(entry, 0);
        build.branch(entry, after, &[x, x]);
        let why = "a branch hands on other than its blocks take";
        assert_eq!(left(&build.done()), Some(Stop::NotRepeated(why)));

        // Two ways: a value to the block that takes none, and none to the
        // block that takes one.
        let mut build = Build::new(&[1]);
        let (entry, takes, idle) = (build.block(&[0]), build.block(&[0]), build.block(&[]));
        let flag = build.argument(entry, 0);
        build.split(entry, flag, (takes, &[]), (idle, &[flag]));
        assert_eq!(left(&build.done()), Some(Stop::NotRepeated(why)));
    }
}
