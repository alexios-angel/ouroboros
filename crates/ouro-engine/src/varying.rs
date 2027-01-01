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

use ouro_core::Opcode::{Call, CallInd, Copy, IntAdd, Load, Store};
use ouro_ir::Place;
use ouro_sleigh::pcode::{CONST_SPACE, Op, Ops, Varnode};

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
    // Where none comes in a register, none is put from there into memory.
    let size = integers.first()?.size;
    if let Some(named) = named_by_the_list(body, &start, integers) {
        return Some(named);
    }
    let unnamed = unnamed(&start, integers);
    let named = (integers.len() - unnamed) as u32;
    let mut lists = lists(body, u64::from(named * size));
    let is_varying = is_told_how_many(&start, job) || unnamed > 0 && lists.next().is_some();
    is_varying.then_some(named)
}

/// How many arguments have a name in a function that puts only some of the
/// others into memory: those that it can come to. It still keeps how far it has
/// come from where the first of all registers would be, which leads to the
/// first that it did put there. And 16 bytes behind that it keeps where the
/// first of all would be.
fn named_by_the_list(body: &Body, start: &[Ops<'_>], integers: &[Place]) -> Option<u32> {
    let mut kept = start.iter().filter_map(|ops| kept_by(*ops, integers));
    let named = kept.find(|(index, first)| {
        let behind = *index as u64 * u64::from(integers[*index].size);
        let mut lists = lists(body, behind).filter(|list| list != first);
        *index > 0 && lists.any(|list| leads_to(body, list, *first))
    });
    named.map(|(index, _)| index as u32)
}

/// The registers that a function puts the address into which is so far from
/// what a register holds, for more than to load or store there at once.
fn put_into(body: &Body, (register, away): (u64, u64)) -> Vec<&Varnode> {
    let is_it = |op: Op<'_>| {
        let sum = added(op).map(|(from, by)| (from.offset, by));
        sum == Some((register, away))
    };
    let rows = body.rows.iter().map(|row| body.ops_of(row));
    let rows = rows.filter(|ops| {
        ops.iter().any(is_it) && !ops.opcodes().any(|opcode| matches!(opcode, Load | Store))
    });
    let ops = rows.flat_map(Ops::iter);
    ops.filter_map(|op| op.output).collect()
}

/// Whether a function puts an address 16 bytes behind the start of a list. It
/// may be put there together with what is before it, and then nothing shows
/// which address it is.
fn leads_to(body: &Body, (register, start): (u64, u64), address: (u64, u64)) -> bool {
    let holds = put_into(body, address);
    let is_it = |(ops, op): (Ops<'_>, Op<'_>)| {
        let (from, away) = sum_of(ops, &op.inputs[1]);
        let value = source_of(ops, &op.inputs[2]);
        from.offset == register
            && match (away.wrapping_sub(start), value.size) {
                (16, 8) => holds.contains(&value),
                (8, 16) => !holds.is_empty(),
                _ => false,
            }
    };
    stores(body).any(is_it)
}

/// Where a function keeps this number of bytes as how far it has come in the
/// arguments, in four bytes: how far from what a register holds. The four
/// behind them may be set together with them, and say the same of the numbers
/// with a fraction.
fn lists(body: &Body, named: u64) -> impl Iterator<Item = (u64, u64)> {
    let begins = move |(ops, op): &(Ops<'_>, Op<'_>)| {
        let value = source_of(*ops, &op.inputs[2]);
        let is_alone = value.size == 4 && value.offset == named;
        let is_both = value.size == 8 && value.offset == REGISTERS << 32 | named;
        value.space == CONST_SPACE && (is_alone || is_both)
    };
    stores(body).filter(begins).map(|(ops, op)| {
        let (from, away) = sum_of(ops, &op.inputs[1]);
        (from.offset, away)
    })
}

/// What a function puts into memory, each with all that its instruction does.
fn stores(body: &Body) -> impl Iterator<Item = (Ops<'_>, Op<'_>)> {
    body.rows.iter().flat_map(|row| {
        let ops = body.ops_of(row);
        let stores = ops.iter().filter(|op| op.opcode == Store);
        stores.map(move |op| (ops, op))
    })
}

/// Whether a function that starts so is told how many numbers with a fraction
/// it is handed.
fn is_told_how_many(start: &[Ops<'_>], job: Job<'_>) -> bool {
    let target = job.ground.target;
    let Some(told) = target.conventions.results.first() else {
        return false;
    };
    let is_in_it = |place: &Varnode| {
        let away = place.offset.wrapping_sub(told.offset);
        place.space == told.space && away < u64::from(told.size)
    };
    for op in start.iter().flat_map(|ops| ops.iter()) {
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
fn kept_by(ops: Ops<'_>, integers: &[Place]) -> Option<(usize, (u64, u64))> {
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
fn unnamed(start: &[Ops<'_>], integers: &[Place]) -> usize {
    let mut kept = vec![None; integers.len()];
    for (index, place) in start.iter().filter_map(|ops| kept_by(*ops, integers)) {
        kept[index].get_or_insert(place);
    }
    let last = kept.last().copied().flatten();
    let kept = kept.iter().rev();
    kept.take_while(|one| one.is_some() && **one == last)
        .count()
}

/// What an instruction took a value from that it uses, if it is a copy.
fn source_of<'a>(ops: Ops<'a>, value: &'a Varnode) -> &'a Varnode {
    let is_it = |op: &Op<'_>| op.opcode == Copy && op.output == Some(value);
    ops.iter().find(is_it).map_or(value, |copy| &copy.inputs[0])
}

/// The register and the number that an instruction adds up to an address.
fn sum_of<'a>(ops: Ops<'a>, address: &'a Varnode) -> (&'a Varnode, u64) {
    let sum = ops.iter().find(|op| op.output == Some(address));
    sum.and_then(added).unwrap_or((address, 0))
}

/// What an operation adds a number to, and the number. Where that is the stack
/// pointer, the number comes first.
fn added(op: Op<'_>) -> Option<(&Varnode, u64)> {
    match op.inputs {
        [from, by] | [by, from] if op.opcode == IntAdd && by.space == CONST_SPACE => {
            Some((from, by.offset))
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, CBranch, IntAnd, Return};
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::ground::Ground;
    use crate::ground::Jumps;
    use crate::target::Target;
    use crate::testing::{CODE, body, ground, op, target};

    /// How many arguments a function has by name that starts so.
    fn named(start: &[Vec<PcodeOp>]) -> Option<u32> {
        named_in(ground(b"").target, start)
    }

    /// The same for a program of this target.
    fn named_in(target: &Target, start: &[Vec<PcodeOp>]) -> Option<u32> {
        let jumps = Jumps::default();
        let ground = Ground {
            target,
            ..ground(b"")
        };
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
    fn nothing_is_known_where_all_arguments_are_on_the_stack() {
        let mut target = target();
        target.conventions.integers.clear();
        assert_eq!(named_in(&target, &[test(), keep("r38:8", "8")]), None);
    }

    /// How many arguments a function has by name that starts so and could take
    /// four in registers.
    fn named_of_four(start: &[Vec<PcodeOp>]) -> Option<u32> {
        let mut target = target();
        let integers = &mut target.conventions.integers;
        let first = integers[0];
        integers.extend([0x10, 0x18].map(|offset| Place { offset, ..first }));
        named_in(&target, start)
    }

    /// Put a value where a list starts.
    fn store(value: &str) -> Vec<PcodeOp> {
        vec![op(Store, "", &format!("#3:8 r20:8 {value}"))]
    }

    /// Work out where the first of all registers would be.
    fn there() -> Vec<PcodeOp> {
        vec![op(IntAdd, "r0:8", "r20:8 #20:8")]
    }

    #[test]
    fn only_some_of_those_without_a_name_may_be_kept() {
        // The second is kept, where the first would be 8 bytes before it. The
        // list leads there from 16 bytes behind its start.
        let named = named_of_four;
        let kept = || keep("r30:8", "28");
        let begin = |value: &str| [store(value), keep("r0:8", "10")].concat();
        assert_eq!(named(&[kept(), begin("#8:4"), there()]), Some(1));
        assert_eq!(named(&[kept(), begin("#10:4"), there()]), None);
        assert_eq!(named(&[begin("#8:4"), there()]), None);
        assert_eq!(named(&[kept(), store("#8:4"), there()]), None);
        // The address of another place leads nowhere, nor does what is none.
        for (opcode, inputs) in [
            (IntAdd, "r20:8 #28:8"),
            (IntAdd, "r40:8 #20:8"),
            (IntAdd, "r20:8 r20:8"),
            (IntAnd, "r20:8 #20:8"),
        ] {
            let other = vec![op(opcode, "r0:8", inputs)];
            assert_eq!(named(&[kept(), begin("#8:4"), other]), None, "{inputs}");
        }
        // Something else that is kept in that place is not where the list leads.
        let other = [there(), store("r40:8")].concat();
        assert_eq!(named(&[kept(), begin("#8:4"), other]), None);
        // The third would be 16 bytes behind the first.
        let third = [keep("r10:8", "30"), begin("#10:4"), there()];
        assert_eq!(named(&third), Some(2));
        // The first of all has a name in any function.
        let first = [keep("r38:8", "20"), begin("#0:4"), there()];
        assert_eq!(named(&first), None);
    }

    /// Put a value so far from what a register holds.
    fn put(start: &str, away: &str, value: &str) -> Vec<PcodeOp> {
        let place = op(IntAdd, "u0:8", &format!("{start} #{away}:8"));
        vec![place, op(Store, "", &format!("#3:8 u0:8 {value}"))]
    }

    #[test]
    fn a_number_may_come_before_what_it_is_added_to() {
        let swapped = |mut ops: Vec<PcodeOp>| {
            let sums = ops.iter_mut().filter(|op| op.opcode == IntAdd);
            sums.for_each(|op| op.inputs.swap(0, 1));
            ops
        };
        let all = [keep("r38:8", "8"), keep("r30:8", "10"), test()];
        assert_eq!(named(&all.map(swapped)), Some(0));
        let list = [store("#8:4"), keep("r0:8", "10")].concat();
        let some = [keep("r30:8", "28"), list, there()];
        assert_eq!(named_of_four(&some.map(swapped)), Some(1));
    }

    #[test]
    fn where_the_first_would_be_may_be_kept_together_with_what_is_before_it() {
        for (start, away, value, expected) in [
            ("r20:8", "10", "r0:8", Some(1)),
            ("r20:8", "8", "r60:16", Some(1)),
            ("r20:8", "10", "r60:16", None),
            ("r20:8", "8", "r0:8", None),
            ("r40:8", "10", "r0:8", None),
            ("r20:8", "10", "r40:8", None),
        ] {
            let list = [store("#8:4"), put(start, away, value)].concat();
            let code = [keep("r30:8", "28"), list, there()];
            assert_eq!(named_of_four(&code), expected, "{start} {away} {value}");
        }
        // Nothing works out where the first would be.
        let list = [store("#8:4"), put("r20:8", "8", "r60:16")].concat();
        assert_eq!(named_of_four(&[keep("r30:8", "28"), list]), None);
    }

    #[test]
    fn an_argument_that_is_kept_beside_a_number_begins_no_list() {
        // It comes in the register that the address of the number is put into
        // later on.
        let kept = || keep("r10:8", "30");
        let later = || vec![op(IntAdd, "r10:8", "r20:8 #20:8")];
        let beside = put("r20:8", "20", "#10:4");
        assert_eq!(named_of_four(&[kept(), beside, later()]), None);
        let list = [store("#10:4"), put("r20:8", "10", "r10:8")].concat();
        assert_eq!(named_of_four(&[kept(), list, later()]), Some(2));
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
