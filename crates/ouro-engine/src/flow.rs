//! Where control can go from one instruction.

use ouro_core::Opcode;
use ouro_core::number::{Number, signed};
use ouro_sleigh::pcode::{CONST_SPACE, Op, Ops, Varnode};
use smallvec::{SmallVec, smallvec};

/// Where control can go from one instruction, as its p-code says.
#[derive(Default, Debug, PartialEq, Eq)]
pub(crate) struct Flow {
    /// Whether the instruction after it can run next.
    pub falls: bool,
    /// The addresses it jumps to, on a condition or in any case.
    pub jumps: SmallVec<[u64; 2]>,
    /// The functions it calls.
    pub calls: SmallVec<[u64; 1]>,
    /// The places in memory that hold where a jump or a call of it goes.
    pub slots: SmallVec<[u64; 1]>,
    /// Whether it jumps to an address that was worked out.
    pub computes_jump: bool,
    /// Whether it returns.
    pub returns: bool,
}

/// What can run after an operation of an instruction.
struct Next {
    /// Whether the operation after it can.
    following: bool,
    /// How many operations away the one is that it jumps to, if it jumps
    /// within the instruction.
    away: Option<i64>,
}

/// Whether an operation can send control to anywhere but the one after it.
const fn is_jump(opcode: Opcode) -> bool {
    use Opcode::{Branch, BranchInd, CBranch, Call, CallInd, Return};
    matches!(
        opcode,
        Branch | CBranch | BranchInd | Call | CallInd | Return
    )
}

impl Flow {
    /// Read the flow of an instruction from its p-code. Memory is in the space
    /// `ram`. None for an instruction that only goes on to the next, as nearly
    /// all do.
    ///
    /// A branch may stay within the instruction, so the operations are walked
    /// as a small graph.
    pub fn of(ops: Ops<'_>, ram: u32) -> Option<Self> {
        if !ops.opcodes().any(is_jump) {
            return None;
        }
        let mut flow = Self::default();
        let mut seen: SmallVec<[bool; 32]> = smallvec![false; ops.count()];
        let mut work: SmallVec<[usize; 8]> = smallvec![0];
        while let Some(at) = work.pop() {
            let Some(op) = ops.get(at) else {
                flow.falls = true;
                continue;
            };
            if std::mem::replace(&mut seen[at], true) {
                continue;
            }
            let next = flow.note(op, ram);
            work.extend(next.following.then_some(at + 1));
            work.extend(
                next.away
                    .and_then(|away| at.checked_add_signed(away as isize)),
            );
        }
        Some(flow)
    }

    /// Note what one operation does.
    fn note(&mut self, op: Op<'_>, ram: u32) -> Next {
        let following = !matches!(
            op.opcode,
            Opcode::Branch | Opcode::BranchInd | Opcode::Return
        );
        let mut away = None;
        if let Some(target) = op.inputs.first() {
            match op.opcode {
                Opcode::Branch | Opcode::CBranch => away = self.jump(*target),
                Opcode::Call => self.calls.push(target.offset),
                Opcode::BranchInd | Opcode::CallInd if target.space == ram => {
                    self.slots.push(target.offset);
                }
                _ => {}
            }
        }
        self.computes_jump |= op.opcode == Opcode::BranchInd;
        self.returns |= op.opcode == Opcode::Return;
        Next { following, away }
    }

    /// Note a jump to an address. For one that stays within the instruction,
    /// say how many operations away it goes.
    fn jump(&mut self, target: Varnode) -> Option<i64> {
        if target.space == CONST_SPACE {
            return signed(Number::from(target.offset), target.size);
        }
        self.jumps.push(target.offset);
        None
    }
}

#[cfg(test)]
mod tests {
    use ouro_sleigh::pcode::{Pcode, PcodeOp};

    use super::*;

    const RAM: u32 = 3;

    fn flow_of(ops: &[PcodeOp]) -> Flow {
        Flow::of(ops.iter().collect::<Pcode>().all(), RAM).expect("a flow")
    }

    fn op(opcode: Opcode, space: u32, offset: u64) -> PcodeOp {
        let target = Varnode {
            space,
            size: 8,
            offset,
        };
        PcodeOp {
            opcode,
            output: None,
            inputs: smallvec![target],
        }
    }

    #[test]
    fn an_instruction_that_only_computes_goes_on_to_the_next() {
        let ops: Pcode = [&op(Opcode::Copy, RAM, 1)].into_iter().collect();
        assert_eq!(Flow::of(ops.all(), RAM), None);
    }

    #[test]
    fn a_jump_on_a_condition_goes_both_ways() {
        let flow = flow_of(&[op(Opcode::CBranch, RAM, 64)]);
        assert!(flow.falls);
        assert_eq!(flow.jumps[..], [64]);
        let flow = flow_of(&[op(Opcode::Branch, RAM, 64)]);
        assert!(!flow.falls);
    }

    #[test]
    fn a_jump_within_the_instruction_can_skip_its_return() {
        // As on a processor where every instruction can have a condition.
        let back = (-1_i64) as u64;
        let ops = [
            op(Opcode::CBranch, CONST_SPACE, 2),
            op(Opcode::Return, 4, 0),
        ];
        let flow = flow_of(&ops);
        assert!(flow.falls && flow.returns && flow.jumps.is_empty());
        let ops = [
            op(Opcode::Copy, 4, 0),
            op(Opcode::Branch, CONST_SPACE, back),
        ];
        assert!(!flow_of(&ops).falls, "it never gets out");
    }

    #[test]
    fn a_slot_is_noted_for_memory_only() {
        let flow = flow_of(&[op(Opcode::BranchInd, RAM, 16)]);
        assert!(flow.computes_jump && !flow.falls);
        assert_eq!(flow.slots[..], [16]);
        let flow = flow_of(&[op(Opcode::CallInd, 4, 16)]);
        assert!(flow.falls && flow.slots.is_empty());
    }
}
