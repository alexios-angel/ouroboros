//! Where the values in a register come from, and what else reads them.

use ouro_core::Opcode::{
    self, Ceil, Copy, FloatAbs, FloatAdd, FloatDiv, FloatMult, FloatNeg, FloatSqrt, FloatSub,
    FloatToFloat, Floor, IntAdd, IntAnd, IntOr, IntSExt, IntToFloat, IntXor, IntZExt, Piece, Round,
    SubPiece,
};
use ouro_core::number::ZERO;
use rustc_hash::FxHashSet;

use crate::function::{Def, Function, OpId, ValueId};
use crate::inputs::inputs_of;
use crate::kinds::{High, Kind, Pcode};
use crate::place::Place;
use crate::stop::Stop;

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

    /// The readers but for those that only keep a value in the function's own frame.
    pub(crate) fn readers_outside_the_frame(&self) -> Vec<OpId> {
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
    pub(crate) fn is_used(&self) -> bool {
        let function = self.function;
        let mut constants = self.readers_of_constants();
        if !self.readers_outside_the_frame().is_empty()
            || constants.any(|(op, _)| !hands_on(&function[op].kind))
        {
            return true;
        }
        self.members.iter().any(|value| self.is_handed_out(*value))
    }

    /// Whether a branch hands a value of the web to a variable that is not in it.
    fn is_handed_out(&self, value: ValueId) -> bool {
        let readers = self.function.readers(value);
        let mut taken = readers.filter_map(|reader| self.function.handed_on_as(reader));
        taken.any(|value| !self.members.contains(&value))
    }

    /// Whether the function makes every value of the web and reads it for
    /// nothing but to make another and to hand it on. A compiler leaves out
    /// what nobody reads, so somebody after the function does.
    pub(crate) fn is_only_handed_on(&self) -> Result<bool, Stop> {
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
    pub(crate) fn width(&self) -> Result<Option<u32>, Stop> {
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
    pub(crate) fn is_stored(&self) -> bool {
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

/// Whether a value, found in a floating-point register, is a number made to
/// be there.
pub(crate) fn shows_real(function: &Function, value: ValueId) -> Result<bool, Stop> {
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
