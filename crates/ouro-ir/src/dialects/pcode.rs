//! P-code, but for its computations.

use crate::attribute::Name;
use crate::place::Place;
use ouro_core::number::Number;

dialect! {
    /// What p-code is decoded to besides its computations, and what the
    /// steps to SSA form make of it.
    Pcode {
        /// A number.
        Const { value: Number } = "pcode.const" () -> ("result"), Computes;
        /// Whether a flag is set, as the one bit a branch wants.
        Bool = "pcode.bool" ("input") -> ("result"), Computes;
        /// Memory read through a pointer.
        Load = "pcode.load" ("address") -> ("result"), Acts;
        /// Memory written through a pointer.
        Store = "pcode.store" ("address", "value") -> (), Acts;
        /// What a register or a temporary holds now.
        Read { varnode: Place } = "pcode.read" () -> ("result"), Acts;
        /// A value put into a register or a temporary.
        Write { varnode: Place } = "pcode.write" ("value") -> (), Acts;
        /// What a register or a stack slot held when the function was entered.
        Input { varnode: Place } = "pcode.input" () -> ("result"), Computes;
        /// A value nothing is known about, such as a register after a call that overwrote it.
        Undef = "pcode.undef" () -> ("result"), Computes;
        /// A call of a known address.
        ///
        /// As decoded it reads and makes nothing. In SSA form `inputs` and
        /// `outputs` name the registers its arguments arrive in and those its
        /// results come back in. Once it is cut down to the arguments its
        /// callee takes, `inputs` is gone.
        Call {
            target: u64,
            inputs: Option<Vec<Place>>,
            outputs: Option<Vec<Place>>,
            reals: Option<Vec<u32>>,
            returns_real: bool,
        } = "pcode.call" ("*arguments") -> ("*res"), Acts;
        /// A call of an address that was worked out: the first operand.
        CallInd {
            inputs: Option<Vec<Place>>,
            outputs: Option<Vec<Place>>,
            reals: Option<Vec<u32>>,
            returns_real: bool,
        } = "pcode.callind" ("callee", "*arguments") -> ("*res"), Acts;
        /// Something the processor does that p-code has no operation for.
        CallOther { userop: Name } = "pcode.callother" ("*inputs") -> ("*res"), Acts;
        /// Go to one block, as decoded. It hands nothing on.
        Branch = "pcode.branch" () -> (), Ends;
        /// Go to one of two blocks by a flag, as decoded.
        CBranch = "pcode.cbranch" ("cond") -> (), Ends;
        /// A computed jump. `targets` holds the address each successor stands for.
        BranchInd { targets: Vec<u64> } = "pcode.branchind" ("target") -> (), Ends;
        /// Leave the function. In SSA form it reads the values handed back.
        Return { returns_real: bool } = "pcode.return" ("*values") -> (), Ends;
    }
}

/// What a `pcode.callother` has for a name when it stands for an instruction
/// with no p-code.
pub const NO_PCODE: &str = "unimplemented";

impl Pcode {
    /// A return as decoded.
    pub const RETURN: Self = Self::Return {
        returns_real: false,
    };

    /// A call of a known address as decoded: it reads and makes nothing yet.
    #[must_use]
    pub fn call(target: u64) -> Self {
        Self::Call {
            target,
            inputs: None,
            outputs: None,
            reals: None,
            returns_real: false,
        }
    }

    /// A call of an address that was worked out, as decoded.
    #[must_use]
    pub fn computed_call() -> Self {
        Self::CallInd {
            inputs: None,
            outputs: None,
            reals: None,
            returns_real: false,
        }
    }

    /// A call that says which registers it reads and which it sets.
    /// Anything else stays what it is.
    #[must_use]
    pub fn with_registers(mut self, reads: &[Place], sets: &[Place]) -> Self {
        if let Self::Call {
            inputs, outputs, ..
        }
        | Self::CallInd {
            inputs, outputs, ..
        } = &mut self
        {
            *inputs = Some(reads.to_vec());
            *outputs = Some(sets.to_vec());
        }
        self
    }
}
