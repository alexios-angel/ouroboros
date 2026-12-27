//! Which functions the Python has to look at for floating-point numbers.
//!
//! `passes/pcode/reals.py` finds the numbers a function is given, passes on and
//! hands back in floating-point registers, and `passes/pcode/lanes.py` takes them
//! out of the wide registers they are kept in. Neither is repeated here. Each
//! question below is whether they could find anything at all, asked at the
//! step where they look. When they could, the function is left to them. A
//! yes too many costs time and never an answer.

use rustc_hash::FxHashSet;

use crate::Stop;
use crate::carried::More;
use crate::function::{Def, Function, OpId, ValueId};
use crate::kinds::opcode::{
    COPY, FLOAT_EQUAL, INT_AND, INT_OR, INT_SEXT, INT_XOR, INT_ZEXT, PIECE, ROUND, SUBPIECE,
};
use crate::kinds::{BRANCH, CALL, CALLIND, HIGH_CALL, INPUT, LOAD, RETURN, SPLIT, UNDEF};
use crate::number::{Number, ZERO};
use crate::ssa::Conventions;

/// Why such a function is left to the Python.
const FLOATS: Stop = Stop::NotRepeated("the function may hold floating-point numbers");

/// Whether a value is as wide as a floating-point number: `WIDTHS`.
fn fits(function: &Function, value: ValueId) -> Result<bool, Stop> {
    Ok(matches!(function.size_of(value)?, 4 | 8 | 10))
}

/// `low_part`: the value `value` has the low bytes of, where an operation
/// only widened or cut it.
fn low_part(function: &Function, value: ValueId) -> Option<ValueId> {
    let op = &function[function.maker(value)?];
    match op.kind {
        INT_ZEXT | INT_SEXT | COPY => op.operands.first().copied(),
        PIECE => op.operands.get(1).copied(),
        SUBPIECE if function.constant(*op.operands.get(1)?) == Some(ZERO) => {
            op.operands.first().copied()
        }
        _ => None,
    }
}

/// `Web`: every value these are the low bytes of or arrive as, and those of
/// them that some other operation made.
struct Web {
    members: FxHashSet<ValueId>,
    leaves: Vec<ValueId>,
}

impl Web {
    fn of(function: &Function, values: Vec<ValueId>) -> Result<Self, Stop> {
        let (mut members, mut leaves) = (FxHashSet::default(), Vec::new());
        let mut pending = values;
        while let Some(value) = pending.pop() {
            if !members.insert(value) {
                continue;
            }
            if let Def::Argument { block, index } = function[value].def {
                for edge in function.predecessors(block)? {
                    let handed = function.edge_operands(edge)?;
                    pending.push(*handed.get(index as usize).ok_or(FLOATS)?);
                }
            } else if let Some(inner) = low_part(function, value) {
                pending.push(inner);
            } else {
                leaves.push(value);
            }
        }
        Ok(Self { members, leaves })
    }

    /// Whether a leaf may be a floating-point number made to be where it is:
    /// `shows_real`, where no operation works on such numbers.
    fn shows_real(&self, function: &Function) -> Result<bool, Stop> {
        for leaf in &self.leaves {
            let kind = function.maker(*leaf).map(|maker| function[maker].kind);
            if matches!(kind, Some(LOAD | INT_AND | INT_OR | INT_XOR)) && fits(function, *leaf)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Whether something reads a member for itself, and not only to hand it
    /// on, to widen or to cut it: part of what `Web.readers` finds.
    fn is_read(&self, function: &Function) -> Result<bool, Stop> {
        for member in &self.members {
            if function.constant(*member).is_some() {
                continue;
            }
            for reader in function.readers(*member) {
                if !only_hands_on(function, reader.op)? {
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }
}

/// Whether an operation only hands on, widens or cuts what it reads, or
/// leaves it in a register for a call.
fn only_hands_on(function: &Function, op: OpId) -> Result<bool, Stop> {
    Ok(match function[op].kind {
        RETURN | BRANCH | SPLIT | INT_ZEXT | SUBPIECE | COPY | PIECE => true,
        CALL | CALLIND => matches!(function.carried(op)?.more, More::Registers { .. }),
        _ => false,
    })
}

/// Before the calls are cut down: stop at an operation on floating-point
/// numbers.
pub(crate) fn none_worked_out(function: &Function) -> Result<(), Stop> {
    let mut ops = function
        .blocks_in_order()
        .flat_map(|block| function.ops_of(block));
    if ops.any(|op| (FLOAT_EQUAL..=ROUND).contains(&function[op].kind)) {
        return Err(FLOATS);
    }
    Ok(())
}

/// Whether a constant may be a floating-point number somebody would write:
/// `plain_number`. The exponent of an address read as one is zero.
fn may_be_plain(function: &Function, value: ValueId) -> Result<bool, Stop> {
    let Some(known) = function.constant(value) else {
        return Ok(false);
    };
    let exponent = match function.size_of(value)? {
        4 => Number::from(0x7f80_0000_u32),
        8 => Number::from(0x7ff0_0000_0000_0000_u64),
        // The widest kind, which hardly any constant is of: any but zero.
        10 => known,
        _ => ZERO,
    };
    Ok(known & exponent != ZERO)
}

/// For a call whose callee does not say what it takes: stop when a value in
/// a floating-point register may have been put there for it, as
/// `passed_width` would find.
pub(crate) fn none_passed(function: &Function, values: &[ValueId]) -> Result<(), Stop> {
    for value in values {
        let web = Web::of(function, vec![*value])?;
        let mut number = web.shows_real(function)?;
        for leaf in &web.leaves {
            number |= may_be_plain(function, *leaf)?;
        }
        if number && !web.is_read(function)? {
            return Err(FLOATS);
        }
    }
    Ok(())
}

/// Before the returns are cut down: stop when the function may hand back a
/// floating-point number, as `result_width` would find.
pub(crate) fn none_returned(function: &Function, conventions: &Conventions) -> Result<(), Stop> {
    let (mut whole, mut real) = (Vec::new(), Vec::new());
    for block in function.blocks_in_order() {
        for op in function.ops_of(block) {
            if function[op].kind != RETURN {
                continue;
            }
            if let [first, second, ..] = function[op].operands[..] {
                whole.push(first);
                real.push(second);
            }
        }
    }
    let web = Web::of(function, real)?;
    if web.shows_real(function)? {
        return Err(FLOATS);
    }
    // A constant is the result only when nothing was made in the other register.
    let constant = |leaf: &ValueId| function.constant(*leaf).is_some();
    if web.leaves.iter().any(constant) {
        for leaf in Web::of(function, whole)?.leaves {
            if !untouched(function, conventions, leaf)? {
                return Ok(());
            }
        }
        return Err(FLOATS);
    }
    Ok(())
}

/// `untouched`: whether a value is what the result register held when the
/// function was entered.
fn untouched(function: &Function, conventions: &Conventions, value: ValueId) -> Result<bool, Stop> {
    let Some(maker) = function.maker(value) else {
        return Ok(false);
    };
    Ok(match function[maker].kind {
        UNDEF => true,
        INPUT => matches!(
            function.carried(maker)?.more,
            More::Place(place) if Some(place) == conventions.integer_result
        ),
        _ => false,
    })
}

/// Once the returns are cut down: stop when the function reads a number out
/// of a floating-point register it was given, or one a call left there.
pub(crate) fn none_read(function: &Function, conventions: &Conventions) -> Result<(), Stop> {
    for block in function.blocks_in_order() {
        for op in function.ops_of(block) {
            let value = match function[op].kind {
                INPUT => match function.carried(op)?.more {
                    More::Place(place)
                        if conventions.reals.iter().any(|real| {
                            (real.space, real.offset) == (place.space, place.offset)
                        }) =>
                    {
                        function.results(op).next()
                    }
                    _ => None,
                },
                CALL | CALLIND | HIGH_CALL => function.results(op).nth(1),
                _ => None,
            };
            if let Some(value) = value
                && is_read_as_number(function, value)?
            {
                return Err(FLOATS);
            }
        }
    }
    Ok(())
}

/// Whether `read_width` would find that a value's low bytes are read as a
/// number by themselves.
fn is_read_as_number(function: &Function, value: ValueId) -> Result<bool, Stop> {
    let mut seen = FxHashSet::default();
    let mut pending = vec![value];
    while let Some(value) = pending.pop() {
        if !seen.insert(value) {
            continue;
        }
        for reader in function.readers(value) {
            let read = match function[reader.op].kind {
                RETURN => continue,
                BRANCH | SPLIT => {
                    pending.extend(taken_from(function, reader.op, value)?);
                    continue;
                }
                SUBPIECE => function.result(reader.op),
                _ => value,
            };
            if fits(function, read)? {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

/// The arguments of blocks that a branch hands `value` to.
fn taken_from(function: &Function, branch: OpId, value: ValueId) -> Result<Vec<ValueId>, Stop> {
    let block = function[branch].block.ok_or(FLOATS)?;
    let mut taken = Vec::new();
    for edge in function.successor_edges(block) {
        let arguments = &function[function.successor(edge)?].args;
        for (argument, given) in arguments.iter().zip(function.edge_operands(edge)?) {
            if given == value {
                taken.push(*argument);
            }
        }
    }
    Ok(taken)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::carried::{Carried, Place};
    use crate::function::BlockId;
    use crate::function::testing::Build;
    use crate::kinds::opcode::INT_ADD;
    use crate::testing::{conventions, register};

    /// The types these functions have, by their place: 64 bits, and the 128
    /// of a whole floating-point register.
    const WIDTHS: &[i32] = &[64, 128];
    const QUAD: usize = 0;
    const WHOLE: usize = 1;
    /// The bits of 1.5, and a number that is no such thing.
    const ONE_AND_A_HALF: u64 = 0x3ff8_0000_0000_0000;
    const ADDRESS: u64 = 0x10_4020;

    /// What a register held when the function was entered.
    fn input(build: &mut Build, block: BlockId, place: Place, ty: usize) -> ValueId {
        let carried = Carried {
            at: None,
            more: More::Place(place),
        };
        let op = build.carrying(block, INPUT, carried, &[], &[ty], &[]);
        build.result(op)
    }

    fn leave(build: &mut Build, block: BlockId, values: &[ValueId]) {
        build.carrying(block, RETURN, Carried::default(), values, &[], &[]);
    }

    #[test]
    fn a_function_that_works_on_such_numbers_is_left_to_the_python() {
        let expected = [
            (INT_ADD, Ok(())),
            (FLOAT_EQUAL, Err(FLOATS)),
            (ROUND, Err(FLOATS)),
        ];
        for (kind, answer) in expected {
            let mut build = Build::new(WIDTHS);
            let block = build.block(&[]);
            let one = build.constant(block, 1, QUAD);
            build.op(block, kind, &[one, one], QUAD);
            assert_eq!(none_worked_out(&build.done()), answer);
        }
    }

    #[test]
    fn what_only_a_call_can_read_may_be_a_number_passed_to_it() {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let address = build.constant(block, ADDRESS, QUAD);
        let number = build.constant(block, ONE_AND_A_HALF, QUAD);
        let loaded = build.op(block, LOAD, &[address], QUAD);
        let added = build.op(block, LOAD, &[address], QUAD);
        build.op(block, INT_ADD, &[added, added], QUAD);
        let function = build.done();
        assert_eq!(none_passed(&function, &[address, added]), Ok(()));
        assert_eq!(none_passed(&function, &[number]), Err(FLOATS));
        assert_eq!(none_passed(&function, &[loaded]), Err(FLOATS));
    }

    /// What is said of a function that returns once: with a sum or what it
    /// was given in the register for whole numbers, and what `real` makes in
    /// the one for floating-point numbers.
    fn returned(sum: bool, real: fn(&mut Build, BlockId) -> ValueId) -> Result<(), Stop> {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let mut whole = input(&mut build, block, register(0, 8), QUAD);
        if sum {
            whole = build.op(block, INT_ADD, &[whole, whole], QUAD);
        }
        let real = real(&mut build, block);
        leave(&mut build, block, &[whole, real]);
        none_returned(&build.done(), &conventions())
    }

    #[test]
    fn a_number_made_where_results_go_may_be_the_result() {
        let given = |build: &mut Build, block| input(build, block, register(64, 16), WHOLE);
        let known = |build: &mut Build, block| build.constant(block, ONE_AND_A_HALF, QUAD);
        let loaded = |build: &mut Build, block| {
            let address = build.constant(block, ADDRESS, QUAD);
            build.op(block, LOAD, &[address], QUAD)
        };
        assert_eq!(returned(false, given), Ok(()));
        assert_eq!(returned(true, loaded), Err(FLOATS));
        // A constant may have been left there by chance, so it is the result
        // only of a function that has no other.
        assert_eq!(returned(false, known), Err(FLOATS));
        assert_eq!(returned(true, known), Ok(()));
    }

    /// What is said of a function whose second block is handed a whole
    /// register the function was given, and reads its low part if `cut`.
    fn handed_on(cut: bool) -> Result<(), Stop> {
        let mut build = Build::new(WIDTHS);
        let (first, second) = (build.block(&[]), build.block(&[WHOLE]));
        let given = input(&mut build, first, register(64, 16), WHOLE);
        build.branch(first, second, &[given]);
        if cut {
            let arrived = build.argument(second, 0);
            let none = build.constant(second, 0, QUAD);
            build.op(second, SUBPIECE, &[arrived, none], QUAD);
        }
        none_read(&build.done(), &conventions())
    }

    #[test]
    fn the_low_part_of_a_register_read_alone_may_be_a_parameter() {
        assert_eq!(handed_on(false), Ok(()));
        assert_eq!(handed_on(true), Err(FLOATS));
    }
}
