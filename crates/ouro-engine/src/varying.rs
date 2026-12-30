//! Functions that take any number of arguments.
//!
//! By the convention of System V for x86-64, the arguments that have no name
//! are put side by side into memory, as far as they come in registers, so that
//! one loop can go through them all. How far it has come is kept as well, as
//! the number of bytes from where the first of all registers would be: at
//! first, those of the arguments that have a name.
//!
//! Whoever calls such a function says in the lowest byte of the register for
//! results how many numbers with a fraction it hands over. No other function
//! reads that register before anything is in it. But one that is made for no
//! such numbers does not read it either.

use ouro_core::Opcode::{Call, CallInd, Copy, IntAdd, Store};
use ouro_ir::Place;
use ouro_sleigh::pcode::{CONST_SPACE, PcodeOp, Varnode};

use crate::body::Body;
use crate::ground::Job;

/// How many instructions at the start are gone through at most.
const LONGEST: usize = 64;

/// How many bytes all registers for whole numbers take, behind which those for
/// numbers with a fraction are kept.
const REGISTERS: u64 = 48;

/// How many arguments a function takes by name, if any number may follow them.
/// None for a function that always takes the same.
pub(crate) fn named_arguments(body: &Body, job: Job<'_>) -> Option<u32> {
    let first = body.index_of(job.entry)?;
    let rows = &body.rows[first..];
    // Up to where control goes elsewhere for sure.
    let straight = rows.iter().take_while(|row| row.falls).count() + 1;
    let rows = rows.iter().take(straight.min(LONGEST));
    let start: Vec<_> = rows.map(|row| body.ops_of(row)).collect();
    let integers = &job.ground.target.conventions.integers;
    let unnamed = unnamed(&start, integers);
    let named = (integers.len() - unnamed) as u32;
    let is_varying = is_told_how_many(&start, job)
        || unnamed > 0 && begins_behind(body, u64::from(named * integers[0].size));
    is_varying.then_some(named)
}

/// Whether a function keeps this number of bytes as how far it has come in the
/// arguments, in four bytes. The four behind them may be set together with
/// them, and say the same of the numbers with a fraction.
fn begins_behind(body: &Body, named: u64) -> bool {
    let is_it = |ops: &[PcodeOp], op: &PcodeOp| {
        let value = source_of(ops, &op.inputs[2]);
        let is_alone = value.size == 4 && value.offset == named;
        let is_both = value.size == 8 && value.offset == REGISTERS << 32 | named;
        value.space == CONST_SPACE && (is_alone || is_both)
    };
    body.rows.iter().any(|row| {
        let ops = body.ops_of(row);
        ops.iter().any(|op| op.opcode == Store && is_it(ops, op))
    })
}

/// Whether a function that starts so is told how many numbers with a fraction
/// it is handed.
fn is_told_how_many(start: &[&[PcodeOp]], job: Job<'_>) -> bool {
    let target = job.ground.target;
    let Some(told) = target.conventions.results.first() else {
        return false;
    };
    let is_in_it = |place: &Varnode| {
        let away = place.offset.wrapping_sub(told.offset);
        place.space == told.space && away < u64::from(told.size)
    };
    for op in start.iter().copied().flatten() {
        let mut read = op.inputs.iter();
        if read.any(|read| is_in_it(read) && (read.offset, read.size) == (told.offset, 1)) {
            return true;
        }
        let is_lost = matches!(op.opcode, Call | CallInd);
        if is_lost || target.made_by(op).is_some_and(|made| is_in_it(&made)) {
            return false;
        }
    }
    false
}

/// Which of the registers for arguments an instruction puts into memory, and
/// where the first of them all is or would be: how far from what a register
/// holds.
fn kept_by(ops: &[PcodeOp], integers: &[Place]) -> Option<(usize, (u64, u64))> {
    let write = ops.iter().find(|op| op.opcode == Store)?;
    let value = source_of(ops, &write.inputs[2]);
    let index = integers.iter().position(|place| {
        (place.space, place.offset, place.size) == (value.space, value.offset, value.size)
    })?;
    let (from, away) = sum_of(ops, &write.inputs[1]);
    let first = away.wrapping_sub(u64::from(value.size) * index as u64);
    Some((index, (from.offset, first)))
}

/// How many of the registers for arguments, up to the last one, are put side by
/// side into memory.
fn unnamed(start: &[&[PcodeOp]], integers: &[Place]) -> usize {
    let mut kept = vec![None; integers.len()];
    for (index, place) in start.iter().filter_map(|ops| kept_by(ops, integers)) {
        kept[index].get_or_insert(place);
    }
    let last = kept.last().copied().flatten();
    let kept = kept.iter().rev();
    kept.take_while(|one| one.is_some() && **one == last)
        .count()
}

/// What an instruction took a value from that it uses, if it is a copy.
fn source_of<'a>(ops: &'a [PcodeOp], value: &'a Varnode) -> &'a Varnode {
    let is_it = |op: &&PcodeOp| op.opcode == Copy && op.output.as_ref() == Some(value);
    ops.iter().find(is_it).map_or(value, |copy| &copy.inputs[0])
}

/// The register and the number that an instruction adds up to an address.
fn sum_of<'a>(ops: &'a [PcodeOp], address: &'a Varnode) -> (&'a Varnode, u64) {
    let is_it = |op: &&PcodeOp| op.opcode == IntAdd && op.output.as_ref() == Some(address);
    let sum = ops.iter().find(is_it);
    let sum = sum.filter(|sum| sum.inputs[1].space == CONST_SPACE);
    sum.map_or((address, 0), |sum| (&sum.inputs[0], sum.inputs[1].offset))
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, CBranch, IntAnd, Return};

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{CODE, body, ground, op};

    /// How many arguments a function has by name that starts so.
    fn named(start: &[Vec<PcodeOp>]) -> Option<u32> {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let code = [start, &[vec![op(Return, "", "u0:8")]]].concat();
        let body = body(&ground, &jumps, &code);
        named_arguments(&body, ground.job(CODE, &jumps))
    }

    /// See how many numbers with a fraction there are.
    fn test() -> Vec<PcodeOp> {
        vec![op(IntAnd, "u0:1", "r0:1 r0:1")]
    }

    /// Put a register into the stack, so far from where its pointer is.
    fn keep(register: &str, away: &str) -> Vec<PcodeOp> {
        vec![
            op(IntAdd, "u0:8", &format!("r20:8 #{away}:8")),
            op(Copy, "u8:8", register),
            op(Store, "", "#3:8 u0:8 u8:8"),
        ]
    }

    #[test]
    fn those_without_a_name_are_put_side_by_side() {
        assert_eq!(named(&[test(), keep("r30:8", "10")]), Some(1));
        let both = [keep("r38:8", "8"), keep("r30:8", "10"), test()];
        assert_eq!(named(&both), Some(0));
        // The first has a name, and is only put somewhere.
        let apart = [test(), keep("r38:8", "18"), keep("r30:8", "10")];
        assert_eq!(named(&apart), Some(1));
        // All that come in registers have a name.
        assert_eq!(named(&[test(), keep("r38:8", "8")]), Some(2));
        let straight = vec![op(Store, "", "#3:8 r20:8 r30:8")];
        assert_eq!(named(&[test(), straight]), Some(1));
    }

    #[test]
    fn a_list_of_the_arguments_begins_behind_those_with_a_name() {
        // The registers for arguments have 8 bytes, and one has a name.
        let begin = |value: &str| vec![op(Store, "", &format!("#3:8 r20:8 {value}"))];
        let kept = || keep("r30:8", "10");
        assert_eq!(named(&[kept(), begin("#8:4")]), Some(1));
        assert_eq!(named(&[kept(), begin("#3000000008:8")]), Some(1));
        let copied = vec![op(Copy, "u0:4", "#8:4"), op(Store, "", "#3:8 r20:8 u0:4")];
        assert_eq!(named(&[kept(), copied]), Some(1));
        for other in ["#10:4", "#8:8", "#8:2", "r8:4"] {
            assert_eq!(named(&[kept(), begin(other)]), None, "{other}");
        }
        // Nothing is put side by side.
        assert_eq!(named(&[begin("#8:4")]), None);
    }

    #[test]
    fn what_a_jump_goes_over_is_not_the_start() {
        let over = vec![op(Branch, "", "@1008:8")];
        let there = vec![op(Copy, "r8:8", "#0:8")];
        assert_eq!(named(&[over, test(), there]), None);
        let maybe = vec![op(CBranch, "", "@1008:8 r8:1")];
        let there = vec![op(Copy, "r8:8", "#0:8")];
        assert_eq!(named(&[maybe, test(), there]), Some(2));
    }

    #[test]
    fn others_are_not_told_how_many_there_are() {
        assert_eq!(named(&[keep("r30:8", "10")]), None);
        let set = vec![op(Copy, "r0:8", "#0:8")];
        assert_eq!(named(&[set, test()]), None);
        let call = vec![op(Call, "", "@1800:8")];
        assert_eq!(named(&[call, test()]), None);
        // All of the register is only put aside.
        assert_eq!(named(&[keep("r0:8", "8")]), None);
    }
}
