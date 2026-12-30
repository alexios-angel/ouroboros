//! Where the values in a register come from, and what else reads them.

use ouro_core::Opcode::{
    self, Ceil, Copy, FloatAbs, FloatAdd, FloatDiv, FloatEqual, FloatLess, FloatLessEqual,
    FloatMult, FloatNan, FloatNeg, FloatNotEqual, FloatSqrt, FloatSub, FloatToFloat, Floor, IntAdd,
    IntAnd, IntOr, IntSExt, IntToFloat, IntXor, IntZExt, Piece, Round, SubPiece, Trunc,
};
use ouro_core::number::{ZERO, mask};
use rustc_hash::FxHashSet;

use crate::function::{Def, Function, OpId, Operands, Use, ValueId};
use crate::inputs::inputs_of;
use crate::kinds::{High, Kind, Pcode};
use crate::place::Place;
use crate::stop::Stop;
use crate::worklist::Values;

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

/// Whether a computation reads floating-point numbers.
pub(crate) const fn reads_reals(opcode: Opcode) -> bool {
    (makes_real(opcode) && !matches!(opcode, IntToFloat))
        || matches!(
            opcode,
            FloatEqual | FloatNotEqual | FloatLess | FloatLessEqual | FloatNan | Trunc
        )
}

/// The computation that makes a value, if one does.
pub(crate) fn opcode_of(function: &Function, value: ValueId) -> Option<Opcode> {
    function[function.maker(value)?].kind.opcode()
}

/// The value `value` has the low bytes of, where an operation only widened or
/// cut it.
pub(crate) fn low_part(function: &Function, value: ValueId) -> Option<ValueId> {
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
pub(crate) struct Web<'a> {
    pub function: &'a Function,
    /// The stack pointer.
    pointer: Place,
    members: FxHashSet<ValueId>,
    pub leaves: Vec<ValueId>,
}

impl<'a> Web<'a> {
    pub(crate) fn of(
        function: &'a Function,
        values: Vec<ValueId>,
        pointer: Place,
    ) -> Result<Self, Stop> {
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
    pub(crate) fn readers(&self) -> Vec<OpId> {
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

    /// What a reader of a value hands it on as: the argument of a block, or
    /// the value widened, cut or put beside another.
    fn handed_on(&self, reader: Use) -> Option<ValueId> {
        let function = self.function;
        let argument = function.handed_on_as(reader);
        argument.or_else(|| carries(&function[reader.op].kind).then(|| function.result(reader.op)))
    }

    /// Whether an operation only ends the function, or makes another value of
    /// the web, as a sum in a loop does.
    fn is_on_the_way(&self, op: OpId) -> bool {
        let made = self.function.results(op).next();
        matches!(self.function[op].kind, Kind::Pcode(Pcode::Return { .. }))
            || made.is_some_and(|made| self.members.contains(&made))
    }

    /// What a value is handed on or cut from.
    fn made_of(&self, value: ValueId) -> Result<Vec<ValueId>, Stop> {
        let function = self.function;
        Ok(match function[value].def {
            Def::Argument { block, index } => function.arriving(block, index)?,
            Def::Result { op, .. } if carries(&function[op].kind) => function[op].operands.to_vec(),
            Def::Result { .. } => Vec::new(),
        })
    }

    /// The leaves that are made for nothing but to be handed back.
    pub(crate) fn made_for_the_return(&self) -> Result<Vec<ValueId>, Stop> {
        let mut handed = Values::default();
        handed.add(self.leaves.iter().copied());
        let mut used = Values::default();
        while let Some(value) = handed.next() {
            let readers = self.function.readers(value);
            handed.add(readers.filter_map(|reader| self.handed_on(reader)));
            let mut readers = self.function.readers(value);
            let is_use = |reader| self.handed_on(reader).is_none();
            if readers.any(|reader| is_use(reader) && !self.is_on_the_way(reader.op)) {
                used.add([value]);
            }
        }
        // What a value that is used was handed on from is used as well.
        while let Some(value) = used.next() {
            let from = self.made_of(value)?.into_iter();
            used.add(from.filter(|from| handed.met(*from)));
        }
        let leaves = self.leaves.iter().copied();
        Ok(leaves.filter(|leaf| !used.met(*leaf)).collect())
    }

    /// How wide the floating-point number is that the web shows, if it shows one.
    pub(crate) fn width(&self) -> Result<Option<u32>, Stop> {
        let mut widest = None;
        for leaf in &self.leaves {
            if shows_real(self.function, *leaf)? {
                widest = widest.max(Some(self.function.size_of(*leaf)?));
            }
        }
        Ok(widest)
    }

    /// Whether a value of the web is stored outside the frame. When nothing but
    /// a constant shows a number, it is if anything stores the same one: one
    /// zero serves all who need it.
    pub(crate) fn is_stored(&self) -> Result<bool, Stop> {
        let function = self.function;
        if self.width()?.is_none() && self.is_a_constant_stored()? {
            return Ok(true);
        }
        let is_kept = |op: &OpId| function[*op].kind == Pcode::Store && !self.is_in_frame(*op);
        Ok(self.readers().iter().any(is_kept))
    }

    /// Whether anything stores a constant of the web.
    fn is_a_constant_stored(&self) -> Result<bool, Stop> {
        for op in self.function.every_op() {
            if self.stores_a_constant(op)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Whether an operation stores a constant of the web, or a wider one that
    /// has it in its low bytes.
    fn stores_a_constant(&self, op: OpId) -> Result<bool, Stop> {
        let function = self.function;
        let stored = function[op].operands.get(1);
        let stored = stored.filter(|_| function[op].kind == Pcode::Store);
        let known = stored.and_then(|stored| Some((*stored, function.constant(*stored)?)));
        let Some((stored, number)) = known else {
            return Ok(false);
        };
        for leaf in &self.leaves {
            let size = function.size_of(*leaf)?;
            let low = mask(size).map(|mask| number & mask);
            if size <= function.size_of(stored)? && low == function.constant(*leaf) {
                return Ok(true);
            }
        }
        Ok(false)
    }
}

/// Whether an operation only widens or cuts what it reads, or puts it beside
/// something else.
const fn carries(kind: &Kind) -> bool {
    matches!(kind.opcode(), Some(IntZExt | SubPiece | Copy | Piece))
}

/// Whether an operation only hands on what it reads: a branch, a return, or a
/// call that is yet to be told which registers it reads.
pub(crate) fn hands_on(kind: &Kind) -> bool {
    match kind {
        Kind::Pcode(Pcode::Call { inputs, .. } | Pcode::CallInd { inputs, .. }) => inputs.is_some(),
        Kind::Pcode(Pcode::Return { .. }) | Kind::Cf(_) => true,
        _ => false,
    }
}

/// Whether a value is the floating-point result of a call.
pub(crate) fn gives_real(function: &Function, value: ValueId) -> bool {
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

/// Whether a value is a constant, or what the program holds at an address it
/// states, or the low bytes of that.
fn is_stated(function: &Function, mut value: ValueId) -> bool {
    while let Some(whole) = low_part(function, value) {
        value = whole;
    }
    let maker = function.maker(value).map(|maker| &function[maker]);
    let load = maker.filter(|op| op.kind == Pcode::Load);
    let address = load.and_then(|load| load.operands.first());
    function.constant(*address.unwrap_or(&value)).is_some()
}

/// Whether a value is another one with its sign changed, taken away or taken
/// from a third. That is done to the bits of a number, some of which are
/// masked.
fn has_a_new_sign(function: &Function, value: ValueId) -> bool {
    let is_masked = |sides: Operands| sides.iter().any(|side| is_stated(function, *side));
    let is_mask = |side: &ValueId| {
        is_stated(function, *side) || inputs_of(function, *side, IntAnd).is_some_and(is_masked)
    };
    let mut bits = [IntAnd, IntOr, IntXor].into_iter();
    let sides = bits.find_map(|opcode| inputs_of(function, value, opcode));
    sides.is_some_and(|sides| sides.iter().any(is_mask))
}

/// Whether a value, found in a floating-point register, is a number made to
/// be there.
pub(crate) fn shows_real(function: &Function, value: ValueId) -> Result<bool, Stop> {
    if !is_width(function.size_of(value)?) {
        return Ok(false);
    }
    let is_made =
        opcode_of(function, value).is_some_and(makes_real) || has_a_new_sign(function, value);
    let maker = function.maker(value);
    let is_loaded = maker.is_some_and(|maker| function[maker].kind == Pcode::Load);
    Ok(is_made || is_loaded || gives_real(function, value))
}
