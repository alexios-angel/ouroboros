//! Which registers of a function carry floating-point numbers in and out.
//!
//! A calling convention passes whole numbers in one set of registers and
//! floating-point numbers in another, and hands each kind back in a register
//! of its own. Nothing in the code of a function says which of them its
//! caller looks at, so it is read off how their values are used: a
//! parameter's low bytes are read as a number, and a result is made for the
//! return while the other result register holds what is left of earlier work.
//!
//! ponytail: rules of thumb. A function that hands its only parameter
//! straight back is taken to return nothing, one that stores a number and
//! also returns it is taken to only store it, and a whole vector passed or
//! returned in a register is not seen at all. Types read from debug
//! information would settle all three.

use std::collections::BTreeMap;

use ouro_core::Opcode::{
    self, Ceil, Copy, FloatAbs, FloatAdd, FloatDiv, FloatMult, FloatNeg, FloatSqrt, FloatSub,
    FloatToFloat, Floor, IntAdd, IntAnd, IntOr, IntSExt, IntToFloat, IntXor, IntZExt, Piece, Round,
    SubPiece,
};
use ouro_core::floating;
use rustc_hash::FxHashSet;

use crate::Stop;
use crate::function::{Def, Function, NewOp, OpId, Use, ValueId};
use crate::kinds::{High, Kind, Pcode};
use crate::make::{compute, constant_of, int_type};
use crate::pairs::{forget, is_untouched};
use crate::place::Place;
use crate::rules::inputs_of;
use crate::ssa::Conventions;
use ouro_core::number::ZERO;

/// The widest register a number is kept in, for a register whose name may be
/// that of its low half: `XMM0_Qa`.
const WIDEST_REGISTER: u32 = 16;

/// The widths a floating-point number has: a float, a double and the x87's own.
pub(crate) const fn is_width(size: u32) -> bool {
    matches!(size, 4 | 8 | 10)
}

/// Whether a computation's result is a floating-point number.
pub(crate) const fn makes_real(opcode: Opcode) -> bool {
    matches!(
        opcode,
        FloatAdd
            | FloatSub
            | FloatMult
            | FloatDiv
            | FloatNeg
            | FloatAbs
            | FloatSqrt
            | IntToFloat
            | FloatToFloat
            | Ceil
            | Floor
            | Round
    )
}

/// The computation that makes a value, if one does.
pub(crate) fn opcode_of(function: &Function, value: ValueId) -> Option<Opcode> {
    function[function.maker(value)?].kind.opcode()
}

/// The value `value` has the low bytes of, where an operation only widened or
/// cut it.
fn low_part(function: &Function, value: ValueId) -> Option<ValueId> {
    let op = &function[function.maker(value)?];
    let index = match op.kind.opcode()? {
        IntZExt | IntSExt | Copy => 0,
        Piece => 1,
        SubPiece if function.constant(*op.operands.get(1)?) == Some(ZERO) => 0,
        _ => return None,
    };
    op.operands.get(index).copied()
}

/// Where some values come from: every value they are the low bytes of or
/// arrive as, and the leaves, which some other operation made.
struct Web<'a> {
    function: &'a Function,
    /// The stack pointer.
    pointer: Place,
    members: FxHashSet<ValueId>,
    leaves: Vec<ValueId>,
}

impl<'a> Web<'a> {
    fn of(function: &'a Function, values: Vec<ValueId>, pointer: Place) -> Result<Self, Stop> {
        let mut web = Self {
            function,
            pointer,
            members: FxHashSet::default(),
            leaves: Vec::new(),
        };
        let mut pending = values;
        while let Some(value) = pending.pop() {
            if !web.members.insert(value) {
                continue;
            }
            if let Def::Argument { block, index } = function[value].def {
                pending.extend(function.arriving(block, index)?);
            } else if let Some(inner) = low_part(function, value) {
                pending.push(inner);
            } else {
                web.leaves.push(value);
            }
        }
        Ok(web)
    }

    /// What reads a value of the web for itself: not to hand it on, widened
    /// or cut, nor to leave it in a register for a call or a return.
    fn readers(&self) -> Vec<OpId> {
        let function = self.function;
        let members = self.members.iter().copied();
        let members = members.filter(|value| function.constant(*value).is_none());
        let mut pending: Vec<_> = members.collect();
        let mut seen: FxHashSet<_> = pending.iter().copied().collect();
        let mut found = Vec::new();
        while let Some(value) = pending.pop() {
            let readers = function.readers(value).map(|read| read.op);
            let (carriers, others): (Vec<_>, Vec<_>) =
                readers.partition(|reader| carries(&function[*reader].kind));
            let carried = carriers.into_iter().map(|carrier| function.result(carrier));
            pending.extend(carried.filter(|value| seen.insert(*value)));
            let others = others.into_iter();
            found.extend(others.filter(|reader| !hands_on(&function[*reader].kind)));
        }
        found
    }

    /// The readers but for those that only keep a value in the function's own frame.
    fn readers_outside_the_frame(&self) -> Vec<OpId> {
        let mut readers = self.readers();
        readers.retain(|reader| !self.is_in_frame(*reader));
        readers
    }

    /// Whether an operation only keeps a value in the function's own frame.
    fn is_in_frame(&self, op: OpId) -> bool {
        let function = self.function;
        if function[op].kind != Pcode::Store {
            return false;
        }
        let mut address = function[op].operands.first().copied();
        while let Some(sides) = address.and_then(|sum| inputs_of(function, sum, IntAdd)) {
            address = sides.first().copied();
        }
        let maker = address.and_then(|address| function.maker(address));
        let varnode = self.pointer;
        maker.is_some_and(|maker| function[maker].kind == Pcode::Input { varnode })
    }

    /// The operations that read a constant of the web, and at which place.
    fn readers_of_constants(&self) -> impl Iterator<Item = (OpId, u32)> {
        let function = self.function;
        let leaves = self.leaves.iter();
        let constants = leaves.filter(|leaf| function.constant(**leaf).is_some());
        constants
            .flat_map(|leaf| function.readers(*leaf))
            .map(|read| (read.op, read.index))
    }

    /// Whether something reads a value of the web for itself, or a constant
    /// of it, or is handed one by a branch.
    fn is_used(&self) -> Result<bool, Stop> {
        let function = self.function;
        let mut constants = self.readers_of_constants();
        if !self.readers_outside_the_frame().is_empty()
            || constants.any(|(op, _)| !hands_on(&function[op].kind))
        {
            return Ok(true);
        }
        for value in &self.members {
            if self.is_handed_out(*value)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Whether a branch hands a value of the web to a variable that is not in it.
    fn is_handed_out(&self, value: ValueId) -> Result<bool, Stop> {
        let function = self.function;
        for reader in function.readers(value) {
            let taken = taken_from(function, reader.op, value)?;
            if taken.iter().any(|value| !self.members.contains(value)) {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Whether the function makes every value of the web and reads it for
    /// nothing but to make another and to hand it on. A compiler leaves out
    /// what nobody reads, so somebody after the function does.
    fn is_only_handed_on(&self) -> Result<bool, Stop> {
        let function = self.function;
        for leaf in &self.leaves {
            let is_made = shows_real(function, *leaf)? && !gives_real(function, *leaf);
            if function.constant(*leaf).is_none() && !is_made {
                return Ok(false);
            }
        }
        let makes_another = |op: &OpId| {
            let mut results = function.results(*op);
            results
                .next()
                .is_some_and(|made| self.members.contains(&made))
        };
        Ok(self.readers().iter().all(makes_another))
    }

    /// How wide the floating-point number is that the web shows, if it shows one.
    fn width(&self) -> Result<Option<u32>, Stop> {
        let mut widest = None;
        for leaf in &self.leaves {
            if shows_real(self.function, *leaf)? {
                widest = widest.max(Some(self.function.size_of(*leaf)?));
            }
        }
        Ok(widest)
    }

    /// Whether a value of the web is stored outside the frame. When all it
    /// comes from are constants, it is if anything stores the same number: one
    /// zero serves all who need it.
    fn is_stored(&self) -> bool {
        let stores = |op: OpId| self.function[op].kind == Pcode::Store;
        let is_constant = |leaf: &ValueId| self.function.constant(*leaf).is_some();
        let mut constants = self.readers_of_constants();
        self.leaves.iter().all(is_constant) && constants.any(|(op, index)| stores(op) && index == 1)
            || self.readers_outside_the_frame().into_iter().any(stores)
    }
}

/// Whether an operation only widens or cuts what it reads, or puts it beside
/// something else.
const fn carries(kind: &Kind) -> bool {
    matches!(kind.opcode(), Some(IntZExt | SubPiece | Copy | Piece))
}

/// Whether an operation only hands on what it reads: a branch, a return, or a
/// call that is yet to be told which registers it reads.
fn hands_on(kind: &Kind) -> bool {
    match kind {
        Kind::Pcode(Pcode::Call { inputs, .. } | Pcode::CallInd { inputs, .. }) => inputs.is_some(),
        Kind::Pcode(Pcode::Return { .. }) | Kind::Cf(_) => true,
        _ => false,
    }
}

/// Whether a value is the floating-point result of a call.
fn gives_real(function: &Function, value: ValueId) -> bool {
    let maker = function.maker(value).map(|maker| &function[maker].kind);
    matches!(
        maker,
        Some(
            Kind::Pcode(
                Pcode::Call {
                    returns_real: true,
                    ..
                } | Pcode::CallInd {
                    returns_real: true,
                    ..
                }
            ) | Kind::High(High::Call {
                returns_real: true,
                ..
            })
        )
    )
}

/// Whether a value, found in a floating-point register, is a number made to
/// be there.
fn shows_real(function: &Function, value: ValueId) -> Result<bool, Stop> {
    if !is_width(function.size_of(value)?) {
        return Ok(false);
    }
    // A sign is changed or taken away with an operation on a number's bits.
    let is_made = opcode_of(function, value)
        .is_some_and(|opcode| makes_real(opcode) || matches!(opcode, IntAnd | IntOr | IntXor));
    let maker = function.maker(value);
    let is_loaded = maker.is_some_and(|maker| function[maker].kind == Pcode::Load);
    Ok(is_made || is_loaded || gives_real(function, value))
}

/// How wide the floating-point number is that the function hands back. None
/// when it hands back a whole number, or nothing.
pub(crate) fn result_width(
    function: &Function,
    conventions: &Conventions,
) -> Result<Option<u32>, Stop> {
    let mut exits = function.exits();
    exits.retain(|exit| function[*exit].operands.len() > 1);
    if exits.is_empty() {
        return Ok(None);
    }
    let handed = |index: usize| {
        let values = exits.iter().map(|exit| function[*exit].operands[index]);
        Web::of(function, values.collect(), conventions.pointer)
    };
    let (whole, real) = (handed(0)?, handed(1)?);
    let mut made = whole.leaves.clone();
    made.retain(|leaf| !is_untouched(function, *leaf, conventions.integer_result));
    let Some(width) = real.width()? else {
        let is_alone = made.is_empty() && is_a_small_constant(&real)?;
        return Ok((is_alone && !real.is_stored()).then_some(8));
    };
    let is_the_result = if made.is_empty() {
        !real.is_stored()
    } else {
        outweighs(&real, &whole, made)?
    };
    Ok(is_the_result.then_some(width))
}

/// Whether a function that leaves `made` of its own in the register for whole
/// numbers, beside a number in the other one, hands back the number.
fn outweighs(real: &Web<'_>, whole: &Web<'_>, mut made: Vec<ValueId>) -> Result<bool, Stop> {
    let function = real.function;
    // The register for whole numbers may only have been the way to the other one.
    let is_constant = |leaf: ValueId| function.constant(leaf).is_some();
    made.retain(|leaf| is_constant(*leaf) || !real.leaves.contains(leaf));
    let is_real = |leaf: &ValueId| opcode_of(function, *leaf).is_some_and(makes_real);
    if made.is_empty()
        || made.iter().any(is_real)
        || (whole.is_used()? && real.is_only_handed_on()?)
    {
        return Ok(true);
    }
    let is_called = |leaf: &ValueId| {
        let maker = function.maker(*leaf);
        maker.is_some_and(|maker| function[maker].kind.is_call())
    };
    let is_left_over = made.iter().all(is_called) || !whole.readers_outside_the_frame().is_empty();
    Ok(real.readers_outside_the_frame().is_empty() && is_left_over)
}

/// Whether a web shows a constant, and none that is of another width than
/// numbers have.
fn is_a_small_constant(web: &Web<'_>) -> Result<bool, Stop> {
    let mut found = false;
    for leaf in &web.leaves {
        let known = web.function.constant(*leaf);
        found |= known.is_some();
        let is_zero = known.unwrap_or(ZERO) == ZERO;
        if !is_zero && !is_width(web.function.size_of(*leaf)?) {
            return Ok(false);
        }
    }
    Ok(found)
}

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

/// The arguments of blocks that `branch` hands `value` to. Any other operation
/// hands it to none.
pub(crate) fn taken_from(
    function: &Function,
    branch: OpId,
    value: ValueId,
) -> Result<Vec<ValueId>, Stop> {
    if !matches!(function[branch].kind, Kind::Cf(_)) {
        return Ok(Vec::new());
    }
    let block = function[branch].block;
    let block = block.ok_or(Stop::Malformed("a branch in no block"))?;
    let mut taken = Vec::new();
    for edge in function.successor_edges(block) {
        let arguments = &function[function.successor(edge)?].args;
        let given = function.edge_operands(edge)?;
        let both = arguments.iter().zip(given);
        taken.extend(
            both.filter(|(_, given)| *given == value)
                .map(|(argument, _)| *argument),
        );
    }
    Ok(taken)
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
            pending.extend(taken_from(function, reader.op, value)?);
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
