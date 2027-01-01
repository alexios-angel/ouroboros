//! Some operations of a [`Pcode`](super::Pcode), for those who read them.

use ouro_core::Opcode;

use super::{Head, Op, PcodeOp, Varnode};

/// Some operations of a list, which follow one another.
#[derive(Clone, Copy, Debug)]
pub struct Ops<'a> {
    pub(super) heads: &'a [Head],
    /// Those of the whole list. Where they are and how many is not copied: an
    /// operation was often added just before, and the processor would have to
    /// wait until both are written.
    pub(super) varnodes: &'a Vec<Varnode>,
}

impl<'a> Ops<'a> {
    /// How many they are.
    #[must_use]
    pub const fn count(self) -> usize {
        self.heads.len()
    }

    /// The operation at a place, if there are as many.
    #[must_use]
    pub fn get(self, place: usize) -> Option<Op<'a>> {
        self.heads.get(place).map(|head| self.op(*head))
    }

    /// The first ones, up to the operation at a place.
    #[must_use]
    pub fn before(self, place: usize) -> Self {
        Self {
            heads: &self.heads[..place],
            ..self
        }
    }

    /// Each of them in order.
    #[must_use]
    pub fn iter(self) -> impl DoubleEndedIterator<Item = Op<'a>> + ExactSizeIterator + Clone {
        self.heads.iter().map(move |head| self.op(*head))
    }

    /// What each of them does, in order.
    pub fn opcodes(self) -> impl Iterator<Item = Opcode> {
        self.heads.iter().map(|head| head.opcode)
    }

    /// What they write and read, one operation after the other.
    #[must_use]
    pub fn varnodes(self) -> &'a [Varnode] {
        let (Some(first), Some(last)) = (self.heads.first(), self.heads.last()) else {
            return &[];
        };
        let end = last.start + u32::from(last.count);
        &self.varnodes[first.start as usize..end as usize]
    }

    fn op(self, head: Head) -> Op<'a> {
        let varnodes = &self.varnodes[head.start as usize..][..usize::from(head.count)];
        let (output, inputs) = varnodes.split_at(usize::from(head.has_output));
        Op {
            opcode: head.opcode,
            output: output.first(),
            inputs,
        }
    }
}

impl<'a> From<&'a PcodeOp> for Op<'a> {
    fn from(op: &'a PcodeOp) -> Self {
        Self {
            opcode: op.opcode,
            output: op.output.as_ref(),
            inputs: &op.inputs,
        }
    }
}

impl From<Op<'_>> for PcodeOp {
    fn from(op: Op<'_>) -> Self {
        Self {
            opcode: op.opcode,
            output: op.output.copied(),
            inputs: op.inputs.into(),
        }
    }
}
