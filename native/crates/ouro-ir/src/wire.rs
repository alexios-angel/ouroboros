//! A function as `passes/flat.py` writes it, read; and a function as it is
//! when the work is done, written for `flat.py` to put back.
//!
//! Both are lists of whole numbers, and the docstring of `flat.py` is where
//! their layout is said. Nothing read is trusted: a count is never more than
//! the numbers that are left, and every operation, value, type and block a
//! number names has to be there.

use smallvec::SmallVec;

use crate::Stop;
use crate::function::{BlockId, Def, Function, OpId, TypeId, UseId, ValueId, Written, WrittenOp};
use crate::kinds::{BOOL, BRANCH, CONST, Facts, Kind, LOAD, OTHER, SPLIT, is_computation};
use crate::number::{Number, WIDEST};

/// The version of the layout this crate reads: `VERSION` of `flat.py`.
pub const VERSION: i64 = 2;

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

    let block_count = numbers.count()?;
    for _ in 0..block_count {
        read_block(&mut numbers, &mut function, block_count)?;
    }
    function.written = Written {
        types: function.widths.len(),
        ops: function.ops.len(),
        values: function.values.len(),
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

fn read_block(
    numbers: &mut Numbers<'_>,
    function: &mut Function,
    block_count: usize,
) -> Result<(), Stop> {
    let type_count = function.widths.len();
    let argument_types = numbers.some_of(type_count, TypeId::new)?;
    let block = function.append_block(&argument_types);
    for _ in 0..numbers.count()? {
        let kind = kind(numbers.next()?, function.others.len())?;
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
    let known = is_computation(kind)
        || Facts::named(kind).is_some()
        || (kind >= OTHER && ((kind - OTHER) as usize) < others);
    if known {
        Ok(kind)
    } else {
        Err(Stop::Malformed("a kind that is none"))
    }
}

/// An operation of a class this crate knows by name has the shape the Python
/// leans on when it reads one: `op.result`, `op.input`, a constant's number.
fn check_shape(function: &Function, op: &WrittenOp<'_>) -> Result<(), Stop> {
    let makes_one_value = is_computation(op.kind) || matches!(op.kind, CONST | BOOL | LOAD);
    if makes_one_value && (op.result_types.len() != 1 || !op.successors.is_empty()) {
        return Err(Stop::NotRepeated(
            "a computation that does not make just one value",
        ));
    }
    let well_shaped = match op.kind {
        CONST => {
            let width = function.widths[op.result_types[0].index()];
            op.operands.is_empty() && (1..=WIDEST as i32).contains(&width)
        }
        BOOL => op.operands.len() == 1,
        BRANCH => op.successors.len() == 1,
        SPLIT => op.successors.len() == 2 && !op.operands.is_empty(),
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

/// What `write` works out before it writes: which operations and values are
/// still part of the function, and the number each goes by in the answer.
///
/// What the Python wrote keeps its number. What was made here is numbered on
/// from there, in the order a walk of the function meets it, and what was
/// made and dropped again is left out.
struct Kept {
    blocks: Vec<BlockId>,
    ops: Vec<OpId>,
    values: Vec<ValueId>,
    op_number: Vec<Option<u32>>,
    value_number: Vec<Option<u32>>,
    new_ops: Vec<OpId>,
    new_values: Vec<ValueId>,
}

impl Kept {
    fn of(function: &Function) -> Self {
        let written = function.written;
        let mut kept = Self {
            blocks: function.blocks_in_order().collect(),
            ops: Vec::new(),
            values: Vec::new(),
            op_number: vec![None; function.ops.len()],
            value_number: vec![None; function.values.len()],
            new_ops: Vec::new(),
            new_values: Vec::new(),
        };
        for block in kept.blocks.clone() {
            for argument in &function[block].args {
                kept.keep_value(*argument, written.values);
            }
            for op in function.ops_of(block) {
                let number = if op.index() < written.ops {
                    op.0
                } else {
                    kept.new_ops.push(op);
                    (written.ops + kept.new_ops.len() - 1) as u32
                };
                kept.op_number[op.index()] = Some(number);
                kept.ops.push(op);
                for result in function.results(op) {
                    kept.keep_value(result, written.values);
                }
            }
        }
        kept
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
}

/// Describe a function as `put` of `flat.py` reads it. `answered` is what the
/// step that ran has to say, and goes second.
pub(crate) fn write(function: &Function, answered: i64) -> Result<Vec<i64>, Stop> {
    let kept = Kept::of(function);
    let mut out = vec![1, answered];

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
        let arguments = &function[*block].args;
        out.push(arguments.len() as i64);
        for argument in arguments {
            out.push(kept.value(*argument)?);
        }
        let at = out.len();
        out.push(0);
        for op in function.ops_of(*block) {
            out.push(kept.op(op)?);
        }
        out[at] = (out.len() - at - 1) as i64;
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
            if !function[*successor].in_region {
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
        let at = out.len();
        out.push(0);
        for reader in function.readers(*value) {
            out.extend([kept.op(reader.op)?, i64::from(reader.index)]);
        }
        out[at] = ((out.len() - at - 1) / 2) as i64;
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
        2,
        // One type, 32 bits wide, and one other class, which ends a block.
        1, 32,
        1, 1, 0,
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
    fn numbers_that_are_no_function_are_refused() {
        let cut_short = &SMALL[..SMALL.len() - 1];
        assert!(matches!(read(cut_short), Err(Stop::Malformed(_))));

        let mut too_many = SMALL.to_vec();
        too_many.push(0);
        assert!(matches!(read(&too_many), Err(Stop::Malformed(_))));

        // The first sum reads a value that is not there.
        let mut reads_nothing = SMALL.to_vec();
        reads_nothing[19] = 99;
        assert!(matches!(read(&reads_nothing), Err(Stop::Malformed(_))));

        // A reader is named that reads something else.
        let mut wrong_reader = SMALL.to_vec();
        let readers = SMALL.len() - 27;
        assert_eq!(wrong_reader[readers..readers + 3], [1, 1, 0]);
        wrong_reader[readers + 1] = 2;
        assert!(matches!(read(&wrong_reader), Err(Stop::Malformed(_))));

        let mut huge_count = SMALL.to_vec();
        huge_count[6] = i64::MAX;
        assert!(matches!(read(&huge_count), Err(Stop::Malformed(_))));
    }

    #[test]
    fn a_constant_is_two_words_or_as_many_as_its_width_takes() {
        assert_eq!([1, 64, 128].map(words_of), [2, 2, 2]);
        assert_eq!([129, 192, 193, 256, 512].map(words_of), [3, 3, 4, 4, 8]);

        // The one type is 256 bits wide, so the constant has four words.
        let mut wide = SMALL.to_vec();
        wide[2] = 256;
        assert_eq!(wide[15..18], [5, 0, ADD]);
        wide.splice(17..17, [-1, 3]);
        let function = read(&wide).unwrap();
        let number = Number::from_limbs([5, 0, u64::MAX, 3, 0, 0, 0, 0]);
        assert_eq!(function[OpId::new(0)].number, number);
        assert_eq!(write(&function, 7).unwrap(), SMALL_UNCHANGED);
    }

    #[test]
    fn a_constant_too_wide_to_hold_is_left_to_the_python() {
        let mut wide = SMALL.to_vec();
        wide[2] = 512;
        wide.splice(17..17, [0; 6]);
        assert!(read(&wide).is_ok());
        // One byte wider, and no word of it is read.
        wide[2] = 520;
        assert!(matches!(read(&wide), Err(Stop::NotRepeated(_))));
    }
}
