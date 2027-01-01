//! What a rule is given to build its answer with.

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::function::{Function, OpId, ValueId};
use crate::{Stop, known_bits, mba};
use ouro_core::Opcode;
use ouro_core::number::{Number, mask};

/// What rules have worked out about the function as it stands, for the next
/// rule that asks. Each group keeps its own.
#[derive(Default)]
pub(crate) struct Kept {
    /// What the rules of `known_bits` keep.
    pub bits: known_bits::Kept,
    /// What the rule of `mba` keeps.
    pub shapes: mba::Kept,
    /// Constants that anything may read, by their number and size. Only `direct` knows
    /// any, which puts all of them before everything else.
    pub constants: FxHashMap<(u64, u32), ValueId>,
}

impl Kept {
    /// Forget what is about the function, which is another now.
    pub(crate) fn clear(&mut self) {
        self.bits.clear();
        self.shapes.clear();
        self.constants.clear();
    }

    /// Forget what was worked out from a value, whose readers are to read another.
    pub(crate) fn forget(&mut self, function: &Function, value: ValueId) {
        self.bits.forget(function, value);
        self.shapes.clear();
    }
}

/// What a rule answers: a value to stand in for the computation, or nothing.
pub(crate) type Answer = Result<Option<ValueId>, Stop>;

/// The operations a rule made for its answer, in the order it made them.
pub(crate) type Made = SmallVec<[OpId; 4]>;

/// One rule.
pub(crate) type Rule = fn(&mut Builder<'_>, OpId) -> Answer;

/// Makes the operations a rule's answer is built from.
pub(crate) struct Builder<'a> {
    pub function: &'a mut Function,
    /// The computation being rewritten.
    pub opcode: Opcode,
    /// Its width in bytes.
    pub size: u32,
    /// What was made, in the order it was made.
    pub made: Made,
    /// What the rules keep for as long as the function stays as it is.
    pub kept: &'a mut Kept,
    /// The most variables an expression may have. Only the rule of the group
    /// `mba` reads it.
    pub variables: usize,
}

impl<'a> Builder<'a> {
    /// The one builder that serves every rule asked of an operation.
    pub(crate) fn of(
        function: &'a mut Function,
        kept: &'a mut Kept,
        variables: usize,
        (op, opcode): (OpId, Opcode),
    ) -> Result<Self, Stop> {
        let size = function.size_of(function.result(op))?;
        Ok(Self {
            function,
            opcode,
            size,
            made: Made::new(),
            kept,
            variables,
        })
    }

    /// A constant as wide as the computation.
    pub(crate) fn constant(&mut self, value: Number) -> ValueId {
        self.constant_of(value, self.size)
    }

    /// A constant of the low `size` bytes of a number. One wider than a number
    /// is the number as it is, so whoever asks for one sees to it that nothing
    /// went round at 512 bits.
    pub(crate) fn constant_of(&mut self, value: Number, size: u32) -> ValueId {
        let value = mask(size).map_or(value, |mask| value & mask);
        let known = u64::try_from(value).ok();
        let known = known.and_then(|number| self.kept.constants.get(&(number, size)));
        if let Some(made) = known {
            return *made;
        }
        let ty = self.function.int_type(size);
        let made = self.function.make_constant(ty, value);
        self.made.push(made);
        self.function.result(made)
    }

    /// A computation as wide as the one being rewritten.
    pub(crate) fn op(&mut self, opcode: Opcode, inputs: &[ValueId]) -> ValueId {
        self.op_of(opcode, inputs, self.size)
    }

    /// A computation `size` bytes wide.
    pub(crate) fn op_of(&mut self, opcode: Opcode, inputs: &[ValueId], size: u32) -> ValueId {
        let ty = self.function.int_type(size);
        let made = self.function.make(opcode, inputs, ty);
        self.made.push(made);
        self.function.result(made)
    }

    /// Take out again what a rule built and then gave up on, or built on the
    /// way to an answer nobody takes: each lets go of what it reads, the last
    /// made first.
    pub(crate) fn take_back(&mut self) -> Result<(), Stop> {
        while let Some(made) = self.made.pop() {
            self.function.erase_op(made, false)?;
        }
        Ok(())
    }
}
