//! Which registers of a function carry floating-point numbers in and out.
//!
//! A calling convention passes whole numbers in one set of registers and
//! floating-point numbers in another, and hands each kind back in a register
//! of its own. Nothing in the code of a function says which of them its
//! caller looks at, so it is read off how their values are used: a
//! parameter's low bytes are read as a number. Which register holds the
//! result is worked out in [`crate::given`].
//!
//! ponytail: rules of thumb. A function that hands its only parameter
//! straight back is taken to return nothing, and a whole vector passed or
//! returned in a register is not seen at all. Types read from debug
//! information would settle both.

use std::collections::BTreeMap;

use ouro_core::Opcode::{Copy, IntZExt, SubPiece};
use ouro_core::floating;
use rustc_hash::FxHashSet;

use crate::Stop;
use crate::function::{Function, NewOp, OpId, Use, ValueId};
use crate::kinds::{High, Kind, Pcode};
use crate::make::{compute, constant_of, int_type};
use crate::pairs::forget;
use crate::place::Place;
use crate::ssa::Conventions;
use crate::web::{Web, gives_real, is_width, low_part};
use ouro_core::number::ZERO;

/// The widest register a number is kept in, for a register whose name may be
/// that of its low half: `XMM0_Qa`.
const WIDEST_REGISTER: u32 = 16;

/// The low `width` bytes of a value, worked out before `op`.
pub(crate) fn cut(
    function: &mut Function,
    value: ValueId,
    width: u32,
    op: OpId,
) -> Result<ValueId, Stop> {
    let mut value = value;
    while function.size_of(value)? != width
        && let Some(inner) = low_part(function, value)
        && function.size_of(inner)? >= width
    {
        value = inner;
    }
    if function.size_of(value)? <= width {
        return Ok(value);
    }
    let zero = constant_of(function, ZERO, 4)?;
    let inputs = [value, function.result(zero)];
    let made = compute(function, SubPiece, &inputs, width.into())?;
    function.insert_all_before(&[zero, made], op)?;
    Ok(function.result(made))
}

/// Have every return hand back the low `width` bytes of the floating-point register.
pub(crate) fn return_reals(function: &mut Function, width: u32) -> Result<(), Stop> {
    for exit in function.exits() {
        let Some(real) = function[exit].operands.get(1).copied() else {
            continue;
        };
        let value = cut(function, real, width, exit)?;
        let kind = Pcode::Return { returns_real: true };
        let at = function[exit].at;
        let made = function.create(NewOp::reading(kind, &[value]).from(at));
        function.insert_before(made, exit)?;
        function.erase_op(exit, true)?;
    }
    Ok(())
}

/// What `reader` reads of a value as a number by itself: all of it, or the
/// low bytes it cuts from it. None for one that hands it on or reads others.
fn read_by(function: &Function, value: ValueId, reader: Use) -> Option<ValueId> {
    match function[reader.op].kind {
        Kind::Cf(_) | Kind::Pcode(Pcode::Return { .. }) => None,
        Kind::Compute(SubPiece) => {
            let cut = function.result(reader.op);
            let is_low = reader.index == 0 && low_part(function, cut).is_some();
            is_low.then_some(cut)
        }
        _ => Some(value),
    }
}

/// How many of a value's low bytes are read as a number by themselves. None
/// when none are, or when more are than a floating-point number has.
fn read_width(function: &Function, value: ValueId) -> Result<Option<u32>, Stop> {
    let mut widest = None;
    let mut seen = FxHashSet::default();
    let mut pending = vec![value];
    while let Some(value) = pending.pop() {
        if !seen.insert(value) {
            continue;
        }
        for reader in function.readers(value) {
            pending.extend(function.handed_on_as(reader));
            let read = read_by(function, value, reader);
            let width = read.map(|read| function.size_of(read)).transpose()?;
            widest = widest.max(width.filter(|width| is_width(*width)));
        }
    }
    Ok(widest)
}

/// Whether the function reads a number out of a register such numbers are
/// passed in.
pub(crate) fn holds_reals(function: &Function, conventions: &Conventions) -> Result<bool, Stop> {
    for op in function.ops_in_order() {
        let Kind::Pcode(Pcode::Input { varnode }) = function[op].kind else {
            continue;
        };
        let start = |place: &Place| (place.space, place.offset);
        let mut reals = conventions.reals.iter();
        if reals.any(|real| start(real) == start(&varnode))
            && read_width(function, function.result(op))?.is_some()
        {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Which of `registers` the place `read` is the start of.
fn place_in(read: Place, registers: &[Place]) -> Option<usize> {
    registers.iter().position(|home| {
        (home.space, home.offset) == (read.space, read.offset)
            && read.size <= home.size.max(WIDEST_REGISTER)
    })
}

/// Which registers for floating-point numbers the function reads a parameter
/// from, and how many bytes wide each is. The reads are cut to that width.
pub(crate) fn real_parameters(
    function: &mut Function,
    conventions: &Conventions,
) -> Result<BTreeMap<usize, u32>, Stop> {
    let mut found = BTreeMap::new();
    for op in function.ops_in_order() {
        let Kind::Pcode(Pcode::Input { varnode }) = function[op].kind else {
            continue;
        };
        if let Some(index) = place_in(varnode, &conventions.reals)
            && let Some(width) = read_width(function, function.result(op))?
        {
            let widest = found.entry(index).or_insert(0);
            *widest = width.max(*widest);
            narrow_input(function, op, varnode, width)?;
        }
    }
    Ok(found)
}

/// Read only the low `width` bytes of a register; the rest is taken to be zero.
fn narrow_input(
    function: &mut Function,
    op: OpId,
    register: Place,
    width: u32,
) -> Result<(), Stop> {
    if register.size <= width {
        return Ok(());
    }
    let varnode = Place {
        size: width,
        ..register
    };
    let ty = int_type(function, width.into())?;
    let made = function.make(Pcode::Input { varnode }, &[], ty);
    let narrow = function.result(made);
    let wide = compute(function, IntZExt, &[narrow], register.size.into())?;
    function.insert_all_before(&[made, wide], op)?;
    function.replace_all_uses_with(function.result(op), function.result(wide));
    function.erase_op(op, true)
}

/// How wide the floating-point number is that a caller put in a register for
/// `call`, whose callee nothing is known of. None when what is there is left
/// from other work.
pub(crate) fn passed_width(
    function: &Function,
    value: ValueId,
    pointer: Place,
    call: OpId,
) -> Result<Option<u32>, Stop> {
    let web = Web::of(function, vec![value], pointer)?;
    // What an earlier call handed back may be kept for later.
    let is_kept =
        |leaf: &ValueId| gives_real(function, *leaf) && is_used_beside(function, *leaf, call);
    if !web.readers().is_empty() || web.is_stored() || web.leaves.iter().any(is_kept) {
        return Ok(None);
    }
    if let Some(width) = web.width()? {
        return Ok(Some(width));
    }
    for leaf in &web.leaves {
        if is_plain_number(function, *leaf)? {
            return Ok(Some(function.size_of(value)?));
        }
    }
    Ok(None)
}

/// Whether a constant's bits are those of a floating-point number somebody
/// would write. An address moved through the register is not: its bits are of
/// one next to nothing.
fn is_plain_number(function: &Function, value: ValueId) -> Result<bool, Stop> {
    let size = function.size_of(value)?;
    let known = function
        .constant(value)
        .and_then(|known| u128::try_from(known).ok());
    let number = known.and_then(|known| floating::decode(known, size));
    Ok(number.is_some_and(|number| number.is_finite() && number.abs() > 1e-37))
}

/// Whether anything but `call`, and what only widens or cuts for it, uses a value.
fn is_used_beside(function: &Function, value: ValueId, call: OpId) -> bool {
    let mut pending = vec![value];
    while let Some(value) = pending.pop() {
        for reader in function.readers(value).map(|read| read.op) {
            match function[reader].kind.opcode() {
                Some(IntZExt | SubPiece | Copy) => pending.push(function.result(reader)),
                _ if reader == call => {}
                _ => return true,
            }
        }
    }
    false
}

/// Make a call hand back only its floating-point result, `width` bytes wide.
pub(crate) fn with_real_result(
    function: &mut Function,
    call: OpId,
    width: u32,
) -> Result<(), Stop> {
    let real = function.results(call).nth(1);
    let real = real.ok_or(Stop::Malformed("a call without a result for a number"))?;
    let mut kind = function[call].kind.clone();
    if let Kind::Pcode(Pcode::Call { returns_real, .. } | Pcode::CallInd { returns_real, .. })
    | Kind::High(High::Call { returns_real, .. }) = &mut kind
    {
        *returns_real = true;
    }
    let ty = int_type(function, width.into())?;
    let (operands, at) = (function[call].operands.clone(), function[call].at);
    let made = function.create(NewOp::reading(kind, &operands).making(&[ty]).from(at));
    function.insert_before(made, call)?;
    let mut wide = function.result(made);
    let size = function.size_of(real)?;
    if width < size {
        let zext = compute(function, IntZExt, &[wide], size.into())?;
        function.insert_before(zext, call)?;
        wide = function.result(zext);
    }
    function.replace_all_uses_with(real, wide);
    forget(function, call, 0)?;
    function.erase_op(call, true)
}

/// Take a call whose floating-point result alone is read to return one.
pub(crate) fn find_real_results(function: &mut Function) -> Result<(), Stop> {
    for op in function.ops_in_order() {
        let real = function.results(op).nth(1);
        if let Some(real) = real
            && function[op].kind.is_call()
            && !function.is_read(function.result(op))
            && let Some(width) = read_width(function, real)?
        {
            with_real_result(function, op, width)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests;
