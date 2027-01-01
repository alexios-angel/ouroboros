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
use ouro_core::number::Number;
use rustc_hash::FxHashSet;

use crate::Stop;
use crate::conventions::Conventions;
use crate::function::{BlockId, Def, Function, NewOp, OpId, Use, ValueId};
use crate::kinds::{High, Kind, Pcode, sorts};
use crate::make::{Before, compute, int_type};
use crate::place::Place;
use crate::web::{Stored, Web, gives_real, hands_on, is_width, low_part};
use crate::worklist::Values;

/// The widest register a number is kept in, for a register whose name may be
/// that of its low half: `XMM0_Qa`.
const WIDEST_REGISTER: u32 = 16;

impl Before<'_> {
    /// The low `width` bytes of a value.
    pub(crate) fn low(&mut self, mut value: ValueId, width: u32) -> Result<ValueId, Stop> {
        let function = &*self.function;
        while function.size_of(value)? != width
            && let Some(inner) = low_part(function, value)
            && function.size_of(inner)? >= width
        {
            value = inner;
        }
        if function.size_of(value)? <= width {
            return Ok(value);
        }
        self.cut(value, 0..width)
    }

    /// A value made `size` bytes wide, with zeros above it.
    pub(crate) fn widened(&mut self, value: ValueId, size: u32) -> Result<ValueId, Stop> {
        let made = compute(self.function, IntZExt, &[value], size.into())?;
        self.put(made)?;
        Ok(self.function.result(made))
    }

    /// Read only the low `width` bytes of `register`, which the operation at
    /// hand reads; the rest is taken to be zero.
    fn narrow_input(mut self, register: Place, width: u32) -> Result<(), Stop> {
        if register.size <= width {
            return Ok(());
        }
        let varnode = Place {
            size: width,
            ..register
        };
        let ty = int_type(self.function, width.into())?;
        let made = self.function.make(Pcode::Input { varnode }, &[], ty);
        self.put(made)?;
        let wide = self.widened(self.function.result(made), register.size)?;
        self.replace(wide)
    }

    /// Make the call at hand give back only its floating-point result, `width`
    /// bytes wide.
    pub(crate) fn with_real_result(mut self, width: u32) -> Result<(), Stop> {
        let real = self.function.results(self.op).nth(1);
        let real = real.ok_or(Stop::Malformed("a call without a result for a number"))?;
        let ty = int_type(self.function, width.into())?;
        let call = &self.function[self.op];
        let (mut kind, operands, at) = (call.kind.clone(), call.operands.clone(), call.at);
        if let Kind::Pcode(Pcode::Call { returns_real, .. } | Pcode::CallInd { returns_real, .. })
        | Kind::High(High::Call { returns_real, .. }) = &mut kind
        {
            *returns_real = true;
        }
        let made = self
            .function
            .create(NewOp::reading(kind, &operands).making(&[ty]).from(at));
        self.put(made)?;
        let mut wide = self.function.result(made);
        let size = self.function.size_of(real)?;
        if width < size {
            wide = self.widened(wide, size)?;
        }
        self.function.replace_all_uses_with(real, wide);
        self.forget(0)?;
        self.function.erase_op(self.op, true)
    }
}

/// Have every return hand back the low `width` bytes of the floating-point register.
pub(crate) fn return_reals(function: &mut Function, width: u32) -> Result<(), Stop> {
    for exit in function.exits() {
        let Some(real) = function[exit].operands.get(1).copied() else {
            continue;
        };
        let value = function.before(exit).low(real, width)?;
        let kind = Pcode::Return { returns_real: true };
        let at = function[exit].at;
        let made = function.create(NewOp::reading(kind, &[value]).from(at));
        function.insert_before(made, exit)?;
        function.erase_op(exit, true)?;
    }
    Ok(())
}

/// The low bytes of a value that `reader` cuts from it, when it does that.
fn cut_by(function: &Function, reader: Use) -> Option<ValueId> {
    let is_cut = function[reader.op].kind == SubPiece;
    let cut = is_cut.then(|| function.result(reader.op))?;
    low_part(function, cut).map(|_| cut)
}

/// The value that hands on the bytes of another where `reader` reads that: as they
/// are, widened, or below others.
fn carried(function: &Function, value: ValueId, reader: Use) -> Option<ValueId> {
    let made = function.results(reader.op).next();
    let below = made.filter(|made| low_part(function, *made) == Some(value));
    function.handed_on_as(reader).or(below)
}

/// Whether an operation uses the low `size` bytes of what it reads. What only hands
/// them on does not, nor does what cuts something from above them.
fn is_use(function: &Function, op: OpId, size: Number) -> bool {
    let held = &function[op];
    let start = held.operands.get(1);
    let start = start.and_then(|start| function.constant(*start));
    let is_above = held.kind == SubPiece && start.is_some_and(|start| start >= size);
    !is_above && !hands_on(&held.kind)
}

/// Whether something uses the bytes of a value, here or where it is handed on to.
fn is_used(function: &Function, value: ValueId) -> Result<bool, Stop> {
    let size = Number::from(function.size_of(value)?);
    let mut handed = Values::from(value);
    let mut is_used = false;
    while !is_used && let Some(value) = handed.next() {
        for reader in function.readers(value) {
            let on = carried(function, value, reader);
            is_used |= on.is_none() && is_use(function, reader.op, size);
            handed.add(on);
        }
    }
    Ok(is_used)
}

/// How many of a value's low bytes are read as a number by themselves. None
/// when none are, or when more are than a floating-point number has.
pub(crate) fn read_width(function: &Function, value: ValueId) -> Result<Option<u32>, Stop> {
    if !is_used(function, value)? {
        return Ok(None);
    }
    let mut widest = None;
    let mut handed = Values::from(value);
    while let Some(value) = handed.next() {
        for reader in function.readers(value) {
            handed.add(function.handed_on_as(reader));
            handed.add(cut_by(function, reader));
        }
        let mut kinds = function
            .readers(value)
            .map(|reader| &function[reader.op].kind);
        if kinds.any(|kind| !hands_on(kind) && *kind != SubPiece) {
            let width = function.size_of(value)?;
            widest = widest.max(Some(width).filter(|width| is_width(*width)));
        }
    }
    Ok(widest)
}

/// Whether the function reads a number out of a register such numbers are
/// passed in.
pub(crate) fn holds_reals(function: &Function, conventions: &Conventions) -> Result<bool, Stop> {
    for (op, varnode) in function.inputs() {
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
    for (op, varnode) in function.inputs() {
        if let Some(index) = place_in(varnode, &conventions.reals)
            && let Some(width) = read_width(function, function.result(op))?
        {
            let widest = found.entry(index).or_insert(0);
            *widest = width.max(*widest);
            function.before(op).narrow_input(varnode, width)?;
        }
    }
    Ok(found)
}

/// A call whose callee nothing is known of, in the function that makes it.
pub(crate) struct Passing<'f> {
    pub function: &'f Function,
    pub call: OpId,
    /// What the function stores.
    pub stored: &'f Stored,
}

impl Passing<'_> {
    /// How wide the floating-point number is that the caller put in a register
    /// for the call. None when what is there is left from other work.
    pub(crate) fn width(&self, value: ValueId) -> Result<Option<u32>, Stop> {
        let web = Web::of(self.function, vec![value])?;
        if self.is_left_over(&web)? {
            return Ok(None);
        }
        if let Some(width) = web.width()? {
            return Ok(Some(width));
        }
        for leaf in &web.leaves {
            if is_plain_number(self.function, *leaf)? {
                return Ok(Some(self.function.size_of(value)?));
            }
        }
        Ok(None)
    }

    /// Whether a web of values was made for other work than the call.
    fn is_left_over(&self, web: &Web<'_>) -> Result<bool, Stop> {
        // What an earlier call handed back may be kept for later, or be nothing that
        // anybody asked for.
        let is_kept = |leaf: &ValueId| {
            gives_real(self.function, *leaf)
                && (self.is_used_beside(*leaf) || self.is_passed_by(*leaf))
        };
        Ok(!web.readers().is_empty()
            || web.is_stored(self.stored)?
            || web.leaves.iter().any(is_kept))
    }

    /// Whether anything but the call, and what only widens or cuts for it, uses
    /// a value.
    fn is_used_beside(&self, value: ValueId) -> bool {
        let mut pending = vec![value];
        while let Some(value) = pending.pop() {
            for reader in self.function.readers(value).map(|read| read.op) {
                match self.function[reader].kind.opcode() {
                    Some(IntZExt | SubPiece | Copy) => pending.push(self.function.result(reader)),
                    _ if reader == self.call => {}
                    _ => return true,
                }
            }
        }
        false
    }

    /// Whether a way out of the function leads from where a value is made past the
    /// call. What is made for a call is made where that is sure to come.
    fn is_passed_by(&self, value: ValueId) -> bool {
        let function = self.function;
        let block_of = |op: OpId| function[op].block;
        let call = block_of(self.call);
        let made = function.maker(value).and_then(block_of);
        let mut pending: Vec<BlockId> = made.filter(|_| made != call).into_iter().collect();
        let mut seen = FxHashSet::default();
        while let Some(block) = pending.pop() {
            let ways = function.successors(block);
            if ways.is_empty() {
                return true;
            }
            let ways = ways.iter().copied();
            pending.extend(ways.filter(|way| Some(*way) != call && seen.insert(*way)));
        }
        false
    }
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

/// The argument of a block that a branch hands `value` on as, by the same way as the
/// reader hands on what arrives as `other`.
fn beside(function: &Function, reader: Use, other: ValueId, value: ValueId) -> Option<ValueId> {
    let Def::Argument { block, index } = function[other].def else {
        return None;
    };
    let same = function.readers(value).filter(|read| read.op == reader.op);
    let mut same = same.filter_map(|read| {
        let place = (index + read.index).checked_sub(reader.index)?;
        let arrives = function[block].args.get(place as usize)?;
        (function.handed_on_as(read) == Some(*arrives)).then_some(*arrives)
    });
    same.next()
}

/// Whether a function returns here, with `real` as the number it gives.
fn gives_back(function: &Function, op: OpId, real: ValueId) -> bool {
    let held = &function[op];
    let returns = matches!(held.kind, Kind::Pcode(Pcode::Return { .. }));
    returns && held.operands.get(1) == Some(&real)
}

/// Whether the first result of a call is only handed back, and always with the second
/// beside it. Then nothing was put into either register since, and the first may be
/// left there: something is in it whenever a function returns.
fn is_left_beside(function: &Function, call: OpId) -> bool {
    let mut results = function.results(call);
    let mut pending: Vec<_> = results.next().zip(results.next()).into_iter().collect();
    let mut seen = FxHashSet::default();
    let mut is_beside = true;
    while is_beside && let Some((left, real)) = pending.pop() {
        for reader in function.readers(left) {
            let on = function.handed_on_as(reader);
            let on = on.map(|on| (on, beside(function, reader, on, real).unwrap_or(real)));
            is_beside &= on.is_some() || gives_back(function, reader.op, real);
            pending.extend(on.filter(|both| seen.insert(*both)));
        }
    }
    is_beside
}

/// Take a call whose floating-point result alone is read to return one.
pub(crate) fn find_real_results(function: &mut Function) -> Result<(), Stop> {
    for call in function.all_of(sorts::CALLS) {
        let real = function.results(call).nth(1);
        if let Some(real) = real
            && is_left_beside(function, call)
            && let Some(width) = read_width(function, real)?
        {
            function.before(call).with_real_result(width)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests;
