//! What an operation is.

use ouro_core::Opcode;

use crate::attribute::{Attributes, Name};
pub use crate::dialects::{Carried, Cf, Described, Does, High, NO_PCODE, Pcode, Scf, Upstream};
use crate::web::makes_real;

mod named;

/// What an operation is, with all it carries but its address.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub enum Kind {
    /// A computation of p-code: it works one value out of its inputs and
    /// does nothing else.
    Compute(Opcode),
    /// What else p-code is made of.
    Pcode(Pcode),
    /// What is known by name.
    High(High),
    /// Branches that hand values on.
    Cf(Cf),
    /// Control flow that holds what it runs.
    Scf(Scf),
    /// What structuring needs besides.
    Upstream(Upstream),
    /// An operation this crate knows nothing of.
    Open(Box<Open>),
    /// An operation of the Python's own tree, which holds what it carries.
    Foreign(Foreign),
}

/// An operation this crate knows nothing of but what it says of itself: a
/// prototype may use what has no entry in a table yet. A pass has to take it
/// that it may do anything, unless it says that it does nothing.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub struct Open {
    /// Its name in the text form.
    pub name: Name,
    /// What it carries.
    pub attributes: Attributes,
    /// What it does besides making its results.
    pub does: Does,
}

/// An operation of the Python's own tree, or one of the tables that was not
/// written with all it needs.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Foreign {
    /// Its class, by the number `passes/pcode/flat.py` gave it.
    pub class: u32,
    /// What it does besides making its results.
    pub does: Does,
}

impl PartialEq<Opcode> for Kind {
    fn eq(&self, other: &Opcode) -> bool {
        matches!(self, Self::Compute(held) if held == other)
    }
}

impl From<Opcode> for Kind {
    fn from(held: Opcode) -> Self {
        Self::Compute(held)
    }
}

impl Kind {
    /// What it does besides making its results.
    ///
    /// An operation that holds regions does what they do. That is asked of
    /// the operation, and what is said here is for one whose regions act.
    #[must_use]
    pub const fn does(&self) -> Does {
        match self {
            Self::Compute(_) => Does::Computes,
            Self::Pcode(held) => held.does(),
            Self::High(held) => held.does(),
            Self::Cf(held) => held.does(),
            Self::Scf(held) => held.does(),
            Self::Upstream(held) => held.does(),
            Self::Open(held) => held.does,
            Self::Foreign(held) => held.does,
        }
    }

    /// Its computation, when it is one.
    #[must_use]
    pub const fn opcode(&self) -> Option<Opcode> {
        match self {
            Self::Compute(opcode) => Some(*opcode),
            _ => None,
        }
    }

    /// Whether one operation of this kind may stand in for another that reads
    /// the same: it only works something out, whenever it is asked.
    pub(crate) const fn may_repeat(&self) -> bool {
        matches!(
            self,
            Self::Compute(_) | Self::Pcode(Pcode::Const { .. } | Pcode::Bool)
        )
    }

    /// Whether it is a call.
    pub(crate) const fn is_call(&self) -> bool {
        matches!(
            self,
            Self::Pcode(Pcode::Call { .. } | Pcode::CallInd { .. }) | Self::High(High::Call { .. })
        )
    }

    /// The one of [`sorts`] it is of, or none of them.
    pub(crate) const fn sort(&self) -> u8 {
        match self {
            Self::Pcode(Pcode::Load) => sorts::LOADS,
            Self::Pcode(Pcode::Store) => sorts::STORES,
            Self::Pcode(Pcode::Read { .. } | Pcode::Write { .. }) => sorts::PLACES,
            Self::Pcode(Pcode::CallOther { .. }) => sorts::SYSTEM_CALLS,
            Self::Compute(Opcode::Piece) => sorts::PIECES,
            Self::Compute(opcode) if makes_real(*opcode) => sorts::REALS,
            call if call.is_call() => sorts::CALLS,
            _ => 0,
        }
    }
}

/// The sorts of operations that some step looks for, a bit each. Each block has it noted
/// which of them may be in it: [`Function::all_of`](crate::function::Function::all_of).
pub(crate) mod sorts {
    /// What [`Kind::is_call`](super::Kind::is_call) says is one.
    pub(crate) const CALLS: u8 = 1;
    /// What the system or the processor does by a name.
    pub(crate) const SYSTEM_CALLS: u8 = 1 << 1;
    pub(crate) const LOADS: u8 = 1 << 2;
    pub(crate) const STORES: u8 = 1 << 3;
    /// Reads and writes of a register or a slot of the stack by its place.
    pub(crate) const PLACES: u8 = 1 << 4;
    /// Computations of a floating-point number.
    pub(crate) const REALS: u8 = 1 << 5;
    /// What puts a value together of two parts.
    pub(crate) const PIECES: u8 = 1 << 6;
}

/// Whether the two inputs of a computation may change places.
#[must_use]
pub const fn is_commutative(opcode: Opcode) -> bool {
    use Opcode::{
        BoolAnd, BoolOr, BoolXor, IntAdd, IntAnd, IntCarry, IntEqual, IntMult, IntNotEqual, IntOr,
        IntSCarry, IntXor,
    };
    matches!(
        opcode,
        IntAdd
            | IntMult
            | IntAnd
            | IntOr
            | IntXor
            | IntEqual
            | IntNotEqual
            | BoolAnd
            | BoolOr
            | BoolXor
            | IntCarry
            | IntSCarry
    )
}

/// Whether a computation's result can only be zero or one.
#[must_use]
pub const fn is_truth(opcode: Opcode) -> bool {
    use Opcode::{
        BoolAnd, BoolNot, BoolOr, BoolXor, FloatEqual, FloatLess, FloatLessEqual, FloatNan,
        FloatNotEqual, IntCarry, IntEqual, IntLess, IntLessEqual, IntNotEqual, IntSBorrow,
        IntSCarry, IntSLess, IntSLessEqual,
    };
    matches!(
        opcode,
        IntEqual
            | IntNotEqual
            | IntLess
            | IntLessEqual
            | IntSLess
            | IntSLessEqual
            | IntCarry
            | IntSCarry
            | IntSBorrow
            | BoolNot
            | BoolAnd
            | BoolOr
            | BoolXor
            | FloatEqual
            | FloatNotEqual
            | FloatLess
            | FloatLessEqual
            | FloatNan
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_kind_is_told_by_its_operation() {
        let (sum, load) = (Kind::from(Opcode::IntAdd), Kind::from(Pcode::Load));
        assert_eq!(sum, Opcode::IntAdd);
        assert_eq!(load, Pcode::Load);
        assert_ne!(load, Opcode::Load);
        assert_eq!(Kind::from(Pcode::Store).does(), Does::Acts);
        assert_eq!(sum.opcode(), Some(Opcode::IntAdd));
        assert_eq!(Kind::from(Pcode::Undef).opcode(), None);
    }
}
