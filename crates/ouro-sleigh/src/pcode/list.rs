//! The p-code of many instructions in little room.
//!
//! It is written once for each instruction of a program and read many times. So
//! the varnodes of all operations stand in one list, with no room between them
//! for those that an operation has not.

use std::ops::Range;

use ouro_core::Opcode;

use super::{Op, Ops, Varnode};

/// The p-code of some instructions, one operation after the other.
#[derive(Clone, Default, Debug)]
pub struct Pcode {
    heads: Vec<Head>,
    varnodes: Vec<Varnode>,
}

/// What an operation does, and where its varnodes are.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Head {
    pub opcode: Opcode,
    /// Whether the first of its varnodes is where the result goes.
    pub has_output: bool,
    /// How many varnodes it has.
    pub count: u16,
    /// Where the first of them is in the list.
    pub start: u32,
}

impl Pcode {
    /// Forget all operations.
    pub fn clear(&mut self) {
        self.heads.clear();
        self.varnodes.clear();
    }

    /// How many operations there are.
    #[must_use]
    pub fn count(&self) -> usize {
        self.heads.len()
    }

    /// Those of them with these places.
    #[must_use]
    pub fn ops(&self, places: Range<usize>) -> Ops<'_> {
        Ops {
            heads: &self.heads[places],
            varnodes: &self.varnodes,
        }
    }

    /// All of them.
    #[must_use]
    pub fn all(&self) -> Ops<'_> {
        self.ops(0..self.count())
    }

    /// Hold these operations and no others. Their varnodes stand next to each
    /// other as well.
    pub fn set(&mut self, ops: Ops<'_>) {
        self.clear();
        let (Some(first), Some(last)) = (ops.heads.first(), ops.heads.last()) else {
            return;
        };
        let (from, to) = (first.start, last.start + u32::from(last.count));
        let varnodes = &ops.varnodes[from as usize..to as usize];
        self.varnodes.extend_from_slice(varnodes);
        self.heads.extend(ops.heads.iter().map(|head| Head {
            start: head.start - from,
            ..*head
        }));
    }

    /// Add one operation.
    pub fn push(&mut self, op: Op<'_>) {
        self.heads.push(Head {
            opcode: op.opcode,
            has_output: op.output.is_some(),
            count: op.inputs.len() as u16 + u16::from(op.output.is_some()),
            start: self.varnodes.len() as u32,
        });
        self.varnodes.extend(op.output);
        self.varnodes.extend_from_slice(op.inputs);
    }

    /// What each operation does, and where its varnodes are.
    pub(crate) fn heads(&self) -> &[Head] {
        &self.heads
    }

    /// Add operations, and the varnodes that these tell the places of.
    pub(crate) fn add(&mut self, heads: &[Head], varnodes: impl Iterator<Item = Varnode>) {
        let before = self.varnodes.len() as u32;
        self.heads.extend(heads.iter().map(|head| Head {
            start: before + head.start,
            ..*head
        }));
        self.varnodes.extend(varnodes);
    }
}

impl<'a, One: Into<Op<'a>>> Extend<One> for Pcode {
    fn extend<Many: IntoIterator<Item = One>>(&mut self, ops: Many) {
        ops.into_iter().for_each(|op| self.push(op.into()));
    }
}

impl<'a, One: Into<Op<'a>>> FromIterator<One> for Pcode {
    fn from_iter<Many: IntoIterator<Item = One>>(ops: Many) -> Self {
        let mut pcode = Self::default();
        pcode.extend(ops);
        pcode
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pcode::PcodeOp;

    #[test]
    fn operations_come_back_as_they_were_added() {
        const ONE: Varnode = Varnode::constant(1, 4);
        const TWO: Varnode = Varnode::constant(2, 8);
        let op = |opcode, output, inputs| Op {
            opcode,
            output,
            inputs,
        };
        let told = [
            op(Opcode::IntAdd, Some(&ONE), &[TWO, ONE]),
            op(Opcode::Return, None, &[TWO]),
            op(Opcode::Unimplemented, None, &[]),
        ];
        let mut pcode: Pcode = told.into_iter().collect();
        assert!(pcode.all().iter().eq(told));
        let again = pcode.clone();
        pcode.add(&again.heads, again.varnodes.iter().copied());
        assert_eq!(pcode.count(), 6);
        assert!(pcode.ops(0..3).iter().eq(told));
        let added = pcode.ops(3..6);
        assert!(added.iter().rev().eq(told.iter().rev().copied()));
        assert_eq!((added.get(1), added.get(3)), (Some(told[1]), None));
        assert!(added.before(1).iter().eq([told[0]]));
        assert!(added.opcodes().eq(told.map(|op| op.opcode)));
        assert_eq!(Op::from(&PcodeOp::from(told[0])), told[0]);
        let mut own = Pcode::default();
        own.set(added);
        assert!(own.all().iter().eq(told));
        assert_eq!(own.varnodes, again.varnodes);
        own.set(added.before(0));
        assert_eq!((own.count(), own.varnodes.len()), (0, 0));
    }
}
