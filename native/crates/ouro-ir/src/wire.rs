//! A function as `passes/flat.py` writes it, read; and a function as it is
//! when the work is done, written for `flat.py` to put back.
//!
//! Both are lists of whole numbers, and the docstring of `flat.py` is where
//! their layout is said. Nothing read is trusted: a count is never more than
//! the numbers that are left, and every operation, value, type and block a
//! number names has to be there.

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::Stop;
use crate::carried::{Carried, CarriedId, More, Place, Registers};
use crate::function::{
    BlockId, Def, Function, OpId, RegionId, TypeId, UseId, ValueId, Written, WrittenOp,
};
use crate::kinds::{
    ARITH_CONSTANT, BOOL, BRANCH, CALLIND, CJUMP, CONST, Facts, HIGH_CALL, HIGH_VAR, INDEX_SWITCH,
    INPUT, JUMP, Kind, LAST_WRITTEN, LOAD, OTHER, READ, RETURN, SPLIT, STORE, UNDEF, WRITE,
    is_computation,
};
use crate::number::{Number, WIDEST};

/// The version of the layout this crate reads: `VERSION` of `flat.py`.
pub const VERSION: i64 = 4;

/// What an answer begins with: whether it describes the function as blocks
/// of one region, for `put` of `flat.py`, or region by region, for
/// `put_nested`.
pub(crate) const FLAT: i64 = 1;
pub(crate) const NESTED: i64 = 2;

/// How many 64-bit words a constant `width` bits wide is written in:
/// `words_of` of `flat.py`. Two at the least, as every constant was written
/// while none was wider than 128 bits.
fn words_of(width: i32) -> usize {
    usize::try_from(width).map_or(2, |bits| bits.div_ceil(64).max(2))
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
        .map(|_| other_facts(&mut numbers))
        .collect::<Result<Vec<_>, _>>()?;
    let mut function = Function::new(widths, others);
    let records = read_records(&mut numbers, &mut function)?;

    let block_count = numbers.count()?;
    for _ in 0..block_count {
        read_block(&mut numbers, &mut function, block_count, records.as_deref())?;
    }
    function.written = Written {
        types: function.widths.len(),
        ops: function.ops.len(),
        values: function.values.len(),
        blocks: function.blocks.len(),
    };
    for op in 0..function.ops.len() {
        check_operands(&function, OpId::new(op))?;
    }
    read_lists(&mut numbers, &mut function)?;
    if !numbers.left.is_empty() {
        return Err(Stop::Malformed("numbers are left over"));
    }
    for op in 0..function.ops.len() {
        note_what_a_branch_hands(&mut function, OpId::new(op))?;
    }
    Ok(function)
}

fn width(number: i64) -> Result<i32, Stop> {
    i32::try_from(number)
        .ok()
        .filter(|width| *width == -1 || *width > 0)
        .ok_or(Stop::Malformed("a width that is none"))
}

/// The facts of a class this crate knows nothing more of. `flat.py` writes
/// none that hands values on.
fn other_facts(numbers: &mut Numbers<'_>) -> Result<Facts, Stop> {
    let ends = numbers.below(1)? == 1;
    let dead_unread = numbers.below(1)? == 1;
    Ok(Facts {
        hands: 0,
        ends,
        dead_unread,
    })
}

/// Read the records of what the operations carry, and give the id of each
/// by the number an operation names it by. None when they were not written,
/// and the Python is asked instead.
fn read_records(
    numbers: &mut Numbers<'_>,
    function: &mut Function,
) -> Result<Option<Vec<CarriedId>>, Stop> {
    let count = numbers.next()?;
    if count == -1 {
        return Ok(None);
    }
    let count = usize::try_from(count)
        .ok()
        .filter(|count| *count <= numbers.left.len())
        .ok_or(Stop::Malformed("a number out of its range"))?;
    // An operation names no record with 0.
    let mut ids = vec![CarriedId::NOTHING];
    for _ in 0..count {
        let size = numbers.count()?;
        let (record, rest) = numbers.left.split_at(size);
        numbers.left = rest;
        let carried = read_record(&mut Numbers { left: record })?;
        ids.push(function.records.id_of(carried));
    }
    Ok(Some(ids))
}

/// One record, as `_record` of `flat.py` wrote it.
fn read_record(numbers: &mut Numbers<'_>) -> Result<Carried, Stop> {
    let noted = numbers.below(1)? == 1;
    let at = numbers.next()? as u64;
    let more = match numbers.next()? {
        0 => More::Nothing,
        1 => More::Place(read_place(numbers)?),
        2 => More::Target(numbers.next()? as u64),
        3 => More::Registers {
            target: read_target(numbers)?,
            registers: Registers {
                inputs: read_places(numbers)?,
                outputs: read_places(numbers)?,
            },
        },
        4 => More::Userop(numbers.below(u32::MAX as usize)? as u32),
        5 => More::Targets(
            (0..numbers.count()?)
                .map(|_| numbers.next().map(|target| target as u64))
                .collect::<Result<_, _>>()?,
        ),
        6 => More::Named(numbers.below(u32::MAX as usize)? as u32),
        7 => More::Variable {
            offset: numbers.next()?,
            size: numbers.next()?,
        },
        8 => More::Outputs {
            target: read_target(numbers)?,
            outputs: read_places(numbers)?,
        },
        _ => return Err(Stop::Malformed("a record of no form there is")),
    };
    if !numbers.left.is_empty() {
        return Err(Stop::Malformed("a record is longer than what it holds"));
    }
    Ok(Carried {
        at: noted.then_some(at),
        more,
    })
}

/// Where a call goes, written as 1 and the address, or as 0 and 0 for a
/// call that does not say.
fn read_target(numbers: &mut Numbers<'_>) -> Result<Option<u64>, Stop> {
    let known = numbers.below(1)? == 1;
    let target = numbers.next()? as u64;
    Ok(known.then_some(target))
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

fn read_places(numbers: &mut Numbers<'_>) -> Result<Vec<Place>, Stop> {
    (0..numbers.count()?).map(|_| read_place(numbers)).collect()
}

fn read_block(
    numbers: &mut Numbers<'_>,
    function: &mut Function,
    block_count: usize,
    records: Option<&[CarriedId]>,
) -> Result<(), Stop> {
    let type_count = function.widths.len();
    let argument_types = numbers.some_of(type_count, TypeId::new)?;
    let block = function.append_block(&argument_types);
    for _ in 0..numbers.count()? {
        let kind = kind(numbers.next()?, function.others.len())?;
        let carried = match records {
            None => CarriedId::ASKED,
            Some(ids) => ids[numbers.one_of(ids.len())?],
        };
        let fits = |carried: &Carried| carried.more.fits(kind);
        if !function.records.get(carried).is_none_or(fits) {
            return Err(Stop::Malformed(
                "an operation carries what its class has not",
            ));
        }
        // A value may be made further on, so which values there are is only
        // known once every block is read: `check_operands` asks then.
        let operands: SmallVec<[ValueId; 2]> = (0..numbers.count()?)
            .map(|_| numbers.below(u32::MAX as usize - 1).map(ValueId::new))
            .collect::<Result<_, _>>()?;
        let result_types = numbers.some_of(type_count, TypeId::new)?;
        let successors = numbers.some_of(block_count, BlockId::new)?;
        let mut written = WrittenOp {
            kind,
            operands: &operands,
            result_types: &result_types,
            successors: &successors,
            number: Number::ZERO,
            carried,
        };
        check_shape(function, &written)?;
        if kind == CONST {
            // Its shape is checked: one result, of a width a number holds.
            let width = function.widths[result_types[0].index()];
            written.number = number(numbers, width)?;
        }
        function.append_op(block, written);
    }
    Ok(())
}

/// A constant's number: as many 64-bit words as [`words_of`] says its width
/// takes, the lowest first.
fn number(numbers: &mut Numbers<'_>, width: i32) -> Result<Number, Stop> {
    let mut words = [0; Number::LIMBS];
    for word in words.iter_mut().take(words_of(width)) {
        *word = numbers.next()? as u64;
    }
    Ok(Number::from_limbs(words))
}

fn kind(number: i64, others: usize) -> Result<Kind, Stop> {
    let kind = Kind::try_from(number).map_err(|_| Stop::Malformed("a kind that is none"))?;
    // The kinds of structured control flow are made here and never written.
    let known = is_computation(kind)
        || (kind <= LAST_WRITTEN && Facts::named(kind).is_some())
        || (kind >= OTHER && ((kind - OTHER) as usize) < others);
    if known {
        Ok(kind)
    } else {
        Err(Stop::Malformed("a kind that is none"))
    }
}

/// An operation of a class this crate knows by name has the shape the Python
/// leans on when it reads one: `op.result`, `op.input`, a constant's number,
/// `op.value` of a write, `op.callee` of a computed call.
fn check_shape(function: &Function, op: &WrittenOp<'_>) -> Result<(), Stop> {
    let makes_one_value = is_computation(op.kind)
        || matches!(
            op.kind,
            CONST | BOOL | LOAD | READ | INPUT | UNDEF | HIGH_VAR
        );
    if makes_one_value && (op.result_types.len() != 1 || !op.successors.is_empty()) {
        return Err(Stop::NotRepeated(
            "a computation that does not make just one value",
        ));
    }
    let (reads, makes, leads) = (
        op.operands.len(),
        op.result_types.len(),
        op.successors.len(),
    );
    let well_shaped = match op.kind {
        CONST => {
            let width = function.widths[op.result_types[0].index()];
            reads == 0 && (1..=WIDEST as i32).contains(&width)
        }
        BOOL => reads == 1,
        BRANCH => leads == 1,
        SPLIT => leads == 2 && reads != 0,
        READ | INPUT | UNDEF | HIGH_VAR => reads == 0,
        WRITE => (reads, makes, leads) == (1, 0, 0),
        STORE => (reads, makes, leads) == (2, 0, 0),
        CALLIND => reads != 0 && leads == 0,
        HIGH_CALL => leads == 0,
        JUMP => (reads, makes, leads) == (0, 0, 1),
        CJUMP => (reads, makes, leads) == (1, 0, 2),
        RETURN => (makes, leads) == (0, 0),
        _ => true,
    };
    if well_shaped {
        Ok(())
    } else {
        Err(Stop::NotRepeated(
            "an operation of another shape than its class has",
        ))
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
/// writes no other. A branch two ways is told how many go each way, which it
/// keeps up itself from here on.
fn note_what_a_branch_hands(function: &mut Function, op: OpId) -> Result<(), Stop> {
    let takes = |index: usize| function[function[op].successors[index]].args.len();
    let (handed, leading) = match function[op].kind {
        BRANCH => ([takes(0), 0], 0),
        SPLIT => ([takes(0), takes(1)], 1),
        _ => return Ok(()),
    };
    if function[op].operands.len() != leading + handed[0] + handed[1] {
        return Err(Stop::Malformed(
            "a branch hands on other than its blocks take",
        ));
    }
    if function[op].kind == SPLIT {
        function[op].handed = handed.map(|count| count as u32);
    }
    Ok(())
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

    out.push(kept.new_ops.len() as i64);
    for op in &kept.new_ops {
        let made = &function[*op];
        if made.results != 1 || !(made.kind == CONST || is_computation(made.kind)) {
            return Err(Stop::NotRepeated(
                "an operation was made that the Python cannot make",
            ));
        }
        out.extend([
            i64::from(made.kind),
            i64::from(function[made.first_result].ty.0),
        ]);
        if made.kind == CONST {
            let width = function.widths[function[made.first_result].ty.index()];
            let words = made.number.as_limbs().iter().take(words_of(width));
            out.extend(words.map(|word| *word as i64));
        }
    }

    out.push(kept.new_values.len() as i64);
    for value in &kept.new_values {
        match function[*value].def {
            Def::Result { op, .. } => out.extend([0, kept.op(op)?]),
            Def::Argument { .. } => out.extend([1, i64::from(function[*value].ty.0)]),
        }
    }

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
        for (index, successor) in held.successors.iter().enumerate() {
            let takes = function[*successor].args.len();
            if function[*successor].region.is_none() {
                return Err(Stop::NotRepeated("a branch leads to a block that is gone"));
            }
            // The Python has a branch two ways say what its blocks take.
            if held.kind == SPLIT && held.handed[index] as usize != takes {
                return Err(Stop::NotRepeated(
                    "a branch hands on other than its block takes",
                ));
            }
            out.push(i64::from(successor.0));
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
        return Err(Stop::NotRepeated(
            "a branch is left among structured control flow",
        ));
    }
    let mut out = vec![NESTED, answered];

    let new_widths = &function.widths[function.written.types..];
    out.push(new_widths.len() as i64);
    out.extend(new_widths.iter().map(|width| i64::from(*width)));

    out.push(kept.new_ops.len() as i64);
    for op in &kept.new_ops {
        write_made(function, *op, &mut out)?;
    }

    out.push(kept.new_values.len() as i64);
    for value in &kept.new_values {
        match function[*value].def {
            Def::Result { op, index } => out.extend([0, kept.op(op)?, i64::from(index)]),
            Def::Argument { .. } => out.extend([1, i64::from(function[*value].ty.0)]),
        }
    }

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

/// An operation that was made here, for `put_nested` to make: its kind, how
/// many results it has and the type of each, and then what its kind has
/// besides. A constant has its number, in words as a constant is written;
/// an `scf.index_switch` has how many cases it has and the number of each.
fn write_made(function: &Function, op: OpId, out: &mut Vec<i64>) -> Result<(), Stop> {
    let made = &function[op];
    let computes = made.kind == CONST || is_computation(made.kind);
    // A switch is the one made kind the Python is not asked to make. It leads
    // to blocks, and no function is described here in which anything does.
    let structured = made.kind > LAST_WRITTEN && Facts::named(made.kind).is_some();
    let one_number = computes || made.kind == ARITH_CONSTANT;
    if !(computes || structured) || (one_number && made.results != 1) {
        return Err(Stop::NotRepeated(
            "an operation was made that the Python cannot make",
        ));
    }
    out.extend([i64::from(made.kind), i64::from(made.results)]);
    out.extend(
        function
            .results(op)
            .map(|result| i64::from(function[result].ty.0)),
    );
    if matches!(made.kind, CONST | ARITH_CONSTANT) {
        let width = function.widths[function[made.first_result].ty.index()];
        let words = made.number.as_limbs().iter().take(words_of(width));
        out.extend(words.map(|word| *word as i64));
    }
    if made.kind == INDEX_SWITCH {
        let cases = function.switches.get(&op).map(|switch| &switch.cases[..]);
        let cases = cases.unwrap_or_default();
        out.push(cases.len() as i64);
        out.extend_from_slice(cases);
    }
    Ok(())
}

/// A function written whole, as `write` of `flat.py` writes one when it is
/// given the language's spaces: every number of it, so that `build` there
/// makes the function anew.
///
/// Types and records are numbered in the order a walk of the function meets
/// them, as the Python numbers them, so the two write one function alike.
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
    // No operation of a class known only by its facts is written whole.
    out.extend([0, whole.records.len() as i64]);
    for record in &whole.records {
        out.push(record.len() as i64);
        out.extend(record);
    }
    out.extend(body);
    Ok(out)
}

/// What [`write_whole`] keeps as it goes: the number each block, operation and
/// value of the function goes by, and the types and records met so far.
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
    /// The records met, each as its numbers, in the order they were met.
    records: Vec<Vec<i64>>,
    record_number: FxHashMap<CarriedId, i64>,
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
            records: Vec::new(),
            record_number: FxHashMap::default(),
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

    /// The number an operation names its record by: 0 for none.
    fn record_number(&mut self, carried: CarriedId) -> Result<i64, Stop> {
        if carried == CarriedId::NOTHING {
            return Ok(0);
        }
        if let Some(found) = self.record_number.get(&carried) {
            return Ok(*found);
        }
        let record = self.function.records.get(carried).ok_or(Stop::NotRepeated(
            "what an operation carries was not written",
        ))?;
        self.records.push(record_numbers(record));
        let number = self.records.len() as i64;
        self.record_number.insert(carried, number);
        Ok(number)
    }

    fn write_op(&mut self, op: OpId, out: &mut Vec<i64>) -> Result<(), Stop> {
        let function = self.function;
        let held = &function[op];
        if held.kind >= OTHER {
            return Err(Stop::NotRepeated(
                "an operation of a class that is not made anew",
            ));
        }
        out.extend([i64::from(held.kind), self.record_number(held.carried)?]);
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
        if let Some(spans) = function.handed(op) {
            let takes = |index: usize| function[held.successors[index]].args.len();
            let agree = spans.len() == held.successors.len()
                && spans
                    .iter()
                    .enumerate()
                    .all(|(index, span)| span.1 == takes(index))
                && spans
                    .last()
                    .is_none_or(|span| span.0 + span.1 == held.operands.len());
            if !agree {
                return Err(Stop::NotRepeated(
                    "a branch hands on other than its blocks take",
                ));
            }
        }
        if held.kind == CONST {
            let width = function.widths[function[held.first_result].ty.index()];
            let words = held.number.as_limbs().iter().take(words_of(width));
            out.extend(words.map(|word| *word as i64));
        }
        Ok(())
    }
}

/// A record as `_record` of `flat.py` writes it, without the count in front.
fn record_numbers(carried: &Carried) -> Vec<i64> {
    fn places(places: &[Place], out: &mut Vec<i64>) {
        out.push(places.len() as i64);
        for place in places {
            out.extend(place_numbers(*place));
        }
    }
    let mut out = match carried.at {
        Some(at) => vec![1, at as i64],
        None => vec![0, 0],
    };
    match &carried.more {
        More::Nothing => out.push(0),
        More::Place(place) => {
            out.push(1);
            out.extend(place_numbers(*place));
        }
        More::Target(target) => out.extend([2, *target as i64]),
        More::Registers { target, registers } => {
            out.push(3);
            out.extend(target_numbers(*target));
            places(&registers.inputs, &mut out);
            places(&registers.outputs, &mut out);
        }
        More::Userop(number) => out.extend([4, i64::from(*number)]),
        More::Targets(targets) => {
            out.extend([5, targets.len() as i64]);
            out.extend(targets.iter().map(|target| *target as i64));
        }
        More::Named(name) => out.extend([6, i64::from(*name)]),
        More::Variable { offset, size } => out.extend([7, *offset, *size]),
        More::Outputs { target, outputs } => {
            out.push(8);
            out.extend(target_numbers(*target));
            places(outputs, &mut out);
        }
    }
    out
}

/// Where a call goes, as [`read_target`] reads it.
fn target_numbers(target: Option<u64>) -> [i64; 2] {
    [i64::from(target.is_some()), target.unwrap_or(0) as i64]
}

/// A place, as [`read_place`] reads it.
fn place_numbers(place: Place) -> [i64; 3] {
    let size = i64::from(place.size);
    match place.stack_offset() {
        Some(offset) => [STACK_SPACE, offset, size],
        None => [i64::from(place.space), place.offset as i64, size],
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kinds::opcode::INT_ADD;

    const ADD: i64 = INT_ADD as i64;
    const CONSTANT: i64 = CONST as i64;
    const GO: i64 = BRANCH as i64;
    const RETURN: i64 = OTHER as i64;

    /// The function `small` of `tests/unit/test_flat.py`, as that test pins
    /// it: three blocks, the first going to the last and the last to the
    /// middle one, which ends the function.
    #[rustfmt::skip]
    const SMALL: &[i64] = &[
        VERSION,
        // One type, 32 bits wide, and one other class, which ends a block.
        1, 32,
        1, 1, 0,
        // What the operations carry is asked for.
        -1,
        3,
        // The first block takes one argument and holds four operations.
        1, 0,
        4,
        CONSTANT, 0, 1, 0, 0, 5, 0,
        ADD, 2, 0, 1, 1, 0, 0,
        ADD, 2, 2, 2, 1, 0, 0,
        GO, 1, 2, 0, 1, 2,
        1, 0,
        1,
        RETURN, 1, 4, 0, 0,
        1, 0,
        1,
        GO, 1, 5, 0, 1, 1,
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
    ];

    /// What describes `SMALL` when nothing was done to it.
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
        let function = read(SMALL).unwrap();
        assert_eq!(function.written.ops, 6);
        assert_eq!(function.written.values, 6);
        assert_eq!(function[OpId::new(0)].number, 5);
        assert_eq!(write(&function, 7).unwrap(), SMALL_UNCHANGED);
    }

    #[test]
    fn what_is_made_is_numbered_on_from_what_was_written() {
        let mut function = read(SMALL).unwrap();
        let wide = function.int_type(32);
        let first = function.blocks_in_order().next().unwrap();
        let argument = function[first].args[0];
        let number = Number::from_limbs([u64::MAX, 2, 3, 4, 0, 0, 0, 0]);
        let made = function.make_constant(wide, number);
        let dropped = function.make(INT_ADD, &[argument, argument], wide);
        function.erase_op(dropped, true).unwrap();
        let last = function[first].last_op.unwrap();
        function.insert_before(made, last).unwrap();

        let answer = write(&function, 0).unwrap();
        // One new type, one new operation with its number in four words, the
        // lowest first, one new value that it makes; the operation made and
        // dropped is nowhere.
        assert_eq!(
            answer[2..14],
            [1, 256, 1, CONSTANT, 1, -1, 2, 3, 4, 1, 0, 6]
        );
        // The first block now holds five operations, the new one fourth.
        assert_eq!(answer[15..24], [0, 1, 0, 5, 0, 1, 2, 6, 3]);
    }

    #[test]
    fn a_lifted_function_is_described_region_by_region() {
        use crate::function::testing::Build;
        use crate::kinds::{ARITH_CONSTANT, IF, YIELD};

        // The first block takes a truth value and goes one of two ways by it,
        // and both lead to the last block.
        let mut build = Build::new(&[1]);
        let entry = build.block(&[0]);
        let (then, other, after) = (build.block(&[]), build.block(&[]), build.block(&[]));
        let flag = build.argument(entry, 0);
        build.split(entry, flag, (then, &[]), (other, &[]));
        build.branch(then, after, &[]);
        build.branch(other, after, &[]);
        build.other(after, &[], &[]);
        let mut function = build.done();
        assert_eq!(
            write_nested(&function, 0),
            Err(Stop::NotRepeated(
                "a branch is left among structured control flow"
            ))
        );

        crate::cfg_to_scf::lift(&mut function, &mut |_| Ok(1)).unwrap();
        let (constant, branch, yields) =
            (i64::from(ARITH_CONSTANT), i64::from(IF), i64::from(YIELD));
        #[rustfmt::skip]
        let expected = vec![
            NESTED, 0,
            // One new type, 32 bits wide.
            1, 32,
            // Four new operations, numbered on from the four that were written:
            // a constant of that type, which is zero, the `scf.if`, and the
            // two that end its regions.
            4, constant, 1, 1, 0, 0, branch, 0, yields, 0, yields, 0,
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
        let cut_short = &SMALL[..SMALL.len() - 1];
        assert!(matches!(read(cut_short), Err(Stop::Malformed(_))));

        let mut too_many = SMALL.to_vec();
        too_many.push(0);
        assert!(matches!(read(&too_many), Err(Stop::Malformed(_))));

        // The first sum reads a value that is not there.
        let mut reads_nothing = SMALL.to_vec();
        reads_nothing[20] = 99;
        assert!(matches!(read(&reads_nothing), Err(Stop::Malformed(_))));

        // A reader is named that reads something else.
        let mut wrong_reader = SMALL.to_vec();
        let readers = SMALL.len() - 27;
        assert_eq!(wrong_reader[readers..readers + 3], [1, 1, 0]);
        wrong_reader[readers + 1] = 2;
        assert!(matches!(read(&wrong_reader), Err(Stop::Malformed(_))));

        let mut huge_count = SMALL.to_vec();
        huge_count[7] = i64::MAX;
        assert!(matches!(read(&huge_count), Err(Stop::Malformed(_))));
    }

    #[test]
    fn a_constant_is_two_words_or_as_many_as_its_width_takes() {
        assert_eq!([1, 64, 128].map(words_of), [2, 2, 2]);
        assert_eq!([129, 192, 193, 256, 512].map(words_of), [3, 3, 4, 4, 8]);

        // The one type is 256 bits wide, so the constant has four words.
        let mut wide = SMALL.to_vec();
        wide[2] = 256;
        assert_eq!(wide[16..19], [5, 0, ADD]);
        wide.splice(18..18, [-1, 3]);
        let function = read(&wide).unwrap();
        let number = Number::from_limbs([5, 0, u64::MAX, 3, 0, 0, 0, 0]);
        assert_eq!(function[OpId::new(0)].number, number);
        assert_eq!(write(&function, 7).unwrap(), SMALL_UNCHANGED);
    }

    #[test]
    fn a_constant_too_wide_to_hold_is_left_to_the_python() {
        let mut wide = SMALL.to_vec();
        wide[2] = 512;
        wide.splice(18..18, [0; 6]);
        assert!(read(&wide).is_ok());
        // One byte wider, and no word of it is read.
        wide[2] = 520;
        assert!(matches!(read(&wide), Err(Stop::NotRepeated(_))));
    }

    const READS: i64 = READ as i64;
    const WRITES: i64 = WRITE as i64;
    const CALLS: i64 = crate::kinds::CALL as i64;
    const LEAVES: i64 = crate::kinds::RETURN as i64;

    /// A function as a front end leaves it, written whole: it reads the
    /// register at 8, writes it back, calls 0x2000 and returns.
    #[rustfmt::skip]
    const WHOLE: &[i64] = &[
        VERSION,
        1, 64,
        0,
        // Three records of what the operations carry: a place and the
        // address it is read and written at, where a call goes, and an
        // address alone.
        3,
        6, 1, 0x1000, 1, 2, 8, 8,
        4, 1, 0x1004, 2, 0x2000,
        3, 1, 0x1009, 0,
        // One block, of no arguments and four operations: each its kind, its
        // record, what it reads, what it makes and where it leads.
        1,
        0,
        4,
        READS, 1, 0, 1, 0, 0,
        WRITES, 1, 1, 0, 0, 0,
        CALLS, 2, 0, 0, 0,
        LEAVES, 3, 0, 0, 0,
        // The one value is read by the write, and nothing leads to the block.
        1, 1, 0,
        0,
    ];

    #[test]
    fn a_function_written_whole_is_written_back_number_for_number() {
        let function = read(WHOLE).unwrap();
        let place = Place {
            space: 2,
            offset: 8,
            size: 8,
        };
        let read_at = Carried {
            at: Some(0x1000),
            more: More::Place(place),
        };
        assert_eq!(function.carried(OpId::new(0)), Ok(&read_at));
        // The read and the write carry the same, and so share one record.
        assert_eq!(
            function[OpId::new(0)].carried,
            function[OpId::new(1)].carried
        );
        let called = function.carried(OpId::new(2)).unwrap();
        assert_eq!(called.more, More::Target(0x2000));
        assert_eq!(write_whole(&function).unwrap(), WHOLE);
    }

    /// A computed call in SSA form, written whole: the block is given where
    /// the call goes and what it passes, and returns what comes back.
    #[rustfmt::skip]
    const COMPUTED: &[i64] = &[
        VERSION,
        1, 64,
        0,
        // One record: an address, no target, the register one operand
        // arrives in and the register the result comes back in.
        1,
        13, 1, 0x1000, 3, 0, 0, 1, 2, 0, 8, 1, 2, 8, 8,
        // One block of two arguments and two operations.
        1,
        2, 0, 0,
        2,
        crate::kinds::CALLIND as i64, 1, 2, 0, 1, 1, 0, 0,
        LEAVES, 0, 1, 2, 0, 0,
        // Each argument is read by the call, and its result by the return.
        1, 0, 0,
        1, 0, 1,
        1, 1, 0,
        0,
    ];

    #[test]
    fn a_call_in_ssa_form_is_read_and_written_with_its_registers() {
        let function = read(COMPUTED).unwrap();
        let register = |offset| Place {
            space: 2,
            offset,
            size: 8,
        };
        let called = Carried {
            at: Some(0x1000),
            more: More::Registers {
                target: None,
                registers: Registers {
                    inputs: vec![register(0)],
                    outputs: vec![register(8)],
                },
            },
        };
        assert_eq!(function.carried(OpId::new(0)), Ok(&called));
        assert_eq!(write_whole(&function).unwrap(), COMPUTED);
    }

    /// A function as the steps after SSA form leave one, written whole:
    /// what a slot of the stack frame held on entry, an object in the frame,
    /// a call by name, and a call of each kind cut down to its arguments.
    #[rustfmt::skip]
    const RAISED: &[i64] = &[
        VERSION,
        1, 64,
        0,
        5,
        // The slot sixteen bytes below the stack pointer on entry.
        6, 0, 0, 1, -1, -16, 8,
        // An object of 24 bytes that starts 32 below it.
        5, 0, 0, 7, -32, 24,
        // A call of the function whose name is numbered 3.
        4, 1, 0x1000, 6, 3,
        // A call of 0x2000 whose result comes back in a register, and a
        // computed call with none.
        9, 1, 0x1004, 8, 1, 0x2000, 1, 2, 0, 8,
        6, 1, 0x1008, 8, 0, 0, 0,
        1,
        0,
        6,
        INPUT as i64, 1, 0, 1, 0, 0,
        HIGH_VAR as i64, 2, 0, 1, 0, 0,
        HIGH_CALL as i64, 3, 2, 0, 1, 0, 0,
        CALLS, 4, 1, 0, 1, 0, 0,
        CALLIND as i64, 5, 2, 1, 2, 0, 0,
        LEAVES, 0, 0, 0, 0,
        // Who reads each of the three values.
        2, 3, 0, 2, 0,
        2, 4, 0, 2, 1,
        1, 4, 1,
        0,
    ];

    #[test]
    fn what_the_steps_after_ssa_form_make_is_read_and_written() {
        let function = read(RAISED).unwrap();
        let carried = |op: usize| function.carried(OpId::new(op)).unwrap().more.clone();
        assert_eq!(carried(0), More::Place(Place::stack(-16, 8)));
        let variable = More::Variable {
            offset: -32,
            size: 24,
        };
        assert_eq!(carried(1), variable);
        assert_eq!(carried(2), More::Named(3));
        let register = Place {
            space: 2,
            offset: 0,
            size: 8,
        };
        let known = More::Outputs {
            target: Some(0x2000),
            outputs: vec![register],
        };
        assert_eq!(carried(3), known);
        let computed = More::Outputs {
            target: None,
            outputs: Vec::new(),
        };
        assert_eq!(carried(4), computed);
        assert_eq!(write_whole(&function).unwrap(), RAISED);
    }

    #[test]
    fn what_a_class_of_the_high_dialect_cannot_be_is_refused() {
        let refused = |at: usize, number: i64, why: Stop| {
            let mut numbers = RAISED.to_vec();
            numbers[at] = number;
            assert_eq!(read(&numbers).err(), Some(why), "{at}");
        };
        let carries = Stop::Malformed("an operation carries what its class has not");
        let shape = Stop::NotRepeated("an operation of another shape than its class has");
        let one_value = Stop::NotRepeated("a computation that does not make just one value");
        // The head is five numbers and the five records take 35, so the
        // block starts at 40 and its operations at 43. Each names its record
        // right after its kind.
        assert_eq!(RAISED[43..45], [i64::from(INPUT), 1]);
        assert_eq!(RAISED[49..51], [i64::from(HIGH_VAR), 2]);
        assert_eq!(RAISED[55..57], [i64::from(HIGH_CALL), 3]);
        assert_eq!(RAISED[62..64], [CALLS, 4]);
        // An object in the frame is no call, and a call by name no object.
        refused(50, 3, carries.clone());
        refused(56, 2, carries.clone());
        // Neither goes without what it carries.
        refused(50, 0, carries.clone());
        refused(56, 0, carries);
        // An object in the frame makes one value: here it is told to make none.
        assert_eq!(RAISED[51..53], [0, 1]);
        refused(52, 0, one_value);
        // And it reads nothing: here it is told to read the input.
        let mut reads = RAISED.to_vec();
        reads.splice(51..52, [1, 0]);
        assert_eq!(read(&reads).err(), Some(shape.clone()));
        // A call by name leads nowhere: here it is told to lead to the block.
        let mut leads = RAISED.to_vec();
        assert_eq!(leads[60..62], [0, 0]);
        leads.splice(61..62, [1, 0]);
        assert_eq!(read(&leads).err(), Some(shape));
    }

    #[test]
    fn types_and_records_are_numbered_as_a_walk_of_the_function_meets_them() {
        let mut function = read(WHOLE).unwrap();
        // An input one byte wide is put first. Its type and its record were
        // made last, and are now the first a walk meets.
        let byte = function.int_type(1);
        let low = Place {
            space: 2,
            offset: 0,
            size: 1,
        };
        let carried = function.records.id_of(Carried {
            at: None,
            more: More::Place(low),
        });
        let input = crate::function::NewOp::reading(INPUT, &[]);
        let input = function.create(input.making(&[byte]).carrying(carried));
        let first = function[BlockId::new(0)].first_op.unwrap();
        function.insert_before(input, first).unwrap();

        let whole = write_whole(&function).unwrap();
        assert_eq!(whole[..6], [VERSION, 2, 8, 64, 0, 4]);
        assert_eq!(whole[6..13], [6, 0, 0, 1, 2, 0, 1]);
        assert_eq!(whole[13..20], WHOLE[5..12]);
        // The block now has five operations. The input makes value 0, of
        // type 0, so the read makes value 1, of type 1, and the write reads it.
        #[rustfmt::skip]
        let block = [
            1,
            0,
            5,
            i64::from(INPUT), 1, 0, 1, 0, 0,
            READS, 2, 0, 1, 1, 0,
            WRITES, 2, 1, 1, 0, 0,
        ];
        // The head is six numbers, and the four records are 7, 7, 5 and 4.
        let head = 6 + 7 + 7 + 5 + 4;
        assert_eq!(whole[head..head + block.len()], block);
        // Nobody reads the input, and the write is the operation at 2 now.
        assert_eq!(whole[whole.len() - 5..], [0, 1, 2, 0, 0]);
        // Read again, it is written the same.
        assert_eq!(write_whole(&read(&whole).unwrap()).unwrap(), whole);
    }

    #[test]
    fn a_record_that_says_what_no_operation_carries_is_refused() {
        let refused = |at: usize, number: i64, why: &'static str| {
            let mut numbers = WHOLE.to_vec();
            numbers[at] = number;
            assert_eq!(read(&numbers).err(), Some(Stop::Malformed(why)), "{at}");
        };
        // The read is the operation at 24, and names its record next.
        assert_eq!(WHOLE[24..26], [READS, 1]);
        refused(25, 2, "an operation carries what its class has not");
        refused(25, 0, "an operation carries what its class has not");
        refused(25, 4, "a number out of its range");
        // The first record says its form at 8.
        assert_eq!(WHOLE[5..9], [6, 1, 0x1000, 1]);
        refused(8, 9, "a record of no form there is");
        refused(8, 0, "a record is longer than what it holds");
        refused(8, 4, "a record is longer than what it holds");
        // A name, and where an object in the frame is, take fewer numbers
        // than a place; and a call says whether it goes somewhere known
        // with 0 or 1.
        refused(8, 6, "a record is longer than what it holds");
        refused(8, 7, "a record is longer than what it holds");
        refused(8, 8, "a number out of its range");
        // The place is in space 2. A space below the stack frame's own, or
        // the last number a space could have, is none.
        assert_eq!(WHOLE[9], 2);
        refused(9, -2, "a number out of its range");
        refused(9, i64::from(u32::MAX), "a number out of its range");
        refused(5, 2, "the numbers end early");
        refused(6, 2, "a number out of its range");
        // More records than there are numbers left.
        refused(4, i64::MAX, "a number out of its range");
    }

    #[test]
    fn a_function_that_cannot_be_made_anew_is_not_written_whole() {
        use crate::function::testing::Build;

        let left = |function: &Function| write_whole(function).err();
        // What its operations carry was not written.
        let asked = read(SMALL).unwrap();
        let why = "what an operation carries was not written";
        assert_eq!(left(&asked), Some(Stop::NotRepeated(why)));

        // An operation of a class known only by its facts.
        let mut build = Build::new(&[32]);
        let block = build.block(&[]);
        build.other(block, &[], &[]);
        let why = "an operation of a class that is not made anew";
        assert_eq!(left(&build.done()), Some(Stop::NotRepeated(why)));

        // A branch that hands on two values to a block that takes one.
        let mut build = Build::new(&[32]);
        let (entry, after) = (build.block(&[0]), build.block(&[0]));
        let x = build.argument(entry, 0);
        build.branch(entry, after, &[x, x]);
        let why = "a branch hands on other than its blocks take";
        assert_eq!(left(&build.done()), Some(Stop::NotRepeated(why)));

        // A value that was erased and is still read.
        let mut function = read(WHOLE).unwrap();
        function.erase_op(OpId::new(0), false).unwrap();
        let why = "a value that was erased is still read";
        assert_eq!(left(&function), Some(Stop::NotRepeated(why)));
    }
}
