//! The p-code of many instructions in little room.
//!
//! It is written once for each instruction of a program and read many times. So
//! the varnodes of all operations stand in one list, with no room between them
//! for those that an operation has not.

use std::ops::Range;

use ouro_core::Opcode;

use super::{CONST_SPACE, Op, Ops, Varnode};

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

    /// Have those of some operations that jump to an address or call one do so
    /// where `to` says, if it says anything of that address.
    pub fn redirect(&mut self, places: Range<usize>, to: impl Fn(u64) -> Option<u64>) {
        let goes = |opcode| matches!(opcode, Opcode::Branch | Opcode::CBranch | Opcode::Call);
        for head in self.heads[places].iter().filter(|head| goes(head.opcode)) {
            let target = &mut self.varnodes[head.start as usize];
            // A constant says how many operations away it is.
            if target.space != CONST_SPACE {
                target.offset = to(target.offset).unwrap_or(target.offset);
            }
        }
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
        assert_eq!(added.before(1).varnodes(), [ONE, TWO, ONE]);
        assert_eq!(added.varnodes(), again.varnodes);
        assert!(added.before(0).varnodes().is_empty());
    }

    #[test]
    fn jumps_and_calls_can_be_led_elsewhere() {
        let at = |offset| Varnode {
            space: 3,
            ..Varnode::constant(offset, 8)
        };
        let told = |call, loaded| {
            [
                (Opcode::Call, at(call)),
                (Opcode::CBranch, Varnode::constant(1, 8)),
                (Opcode::Branch, at(3)),
                (Opcode::BranchInd, at(loaded)),
                (Opcode::Call, at(1)),
            ]
        };
        let pcode = |ops: [(Opcode, Varnode); 5]| {
            let ops = ops.map(|(opcode, target)| PcodeOp {
                opcode,
                output: None,
                inputs: [target].into_iter().collect(),
            });
            ops.iter().collect::<Pcode>()
        };
        let mut led = pcode(told(1, 1));
        // The last one is none of those that are asked about.
        led.redirect(0..4, |target| (target == 1).then_some(2));
        assert!(led.all().iter().eq(pcode(told(2, 1)).all().iter()));
    }
}
