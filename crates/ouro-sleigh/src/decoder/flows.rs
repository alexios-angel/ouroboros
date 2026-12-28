//! Where control can go from an instruction, as the templates of its
//! constructors say. The p-code alone does not tell a branch to the next
//! instruction from one that only happens to go there.

use ouro_core::Opcode;

use super::emit::Halt;
use super::node::{NodeId, Tree};
use super::{Stop, View};
use crate::image::{Constant, ConstantKind, Constructor, OpTemplate, TemplateOp};

/// What one operation does to control. Its number is the sum of the flags that
/// Ghidra's prototype of an instruction notes of the operation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u32)]
pub enum Flow {
    /// A conditional branch to a place in the instruction.
    BranchWithin = 0,
    /// A call of a function whose address was worked out.
    CallIndirect = 0x02,
    /// A call.
    Call = 0x08,
    /// A conditional branch out of the instruction.
    BranchOut = 0x10,
    /// A jump to a place in the instruction.
    JumpWithin = 0x20,
    /// A return.
    Return = 0x21,
    /// A jump to an address that was worked out.
    JumpIndirect = 0x24,
    /// A jump out of the instruction.
    JumpOut = 0x30,
    /// A jump or a conditional branch to the instruction that follows.
    ToNext = 0x40,
    /// A label, which something in the instruction goes to.
    Label = 0x100,
}

/// Where control can go from an instruction.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Flows {
    /// What each label, and each operation that sends control elsewhere, does, in the
    /// order of the p-code.
    pub kinds: Vec<Flow>,
    /// The address that each branch and call out of the instruction names: `None` for
    /// one that is not in the space instructions live in.
    pub targets: Vec<Option<u64>>,
}

/// Whether operand `index` is a constructor of its own, with operations to note.
fn is_built(constructor: Constructor<'_>, index: usize) -> bool {
    let operand = constructor.operand(index);
    operand.is_some_and(|operand| operand.subtable().is_some())
}

impl View<'_> {
    pub(super) fn flows(&self) -> Result<Flows, Stop> {
        let mut flows = Flows::default();
        match self.note(Tree::ROOT, &mut flows) {
            // What comes before a constructor with no semantics is noted all the same.
            Ok(()) | Err(Halt::MissingSemantics) => Ok(flows),
            Err(Halt::Stop(stop)) => Err(stop),
        }
    }

    /// Note the operations of the constructor at `node`, and of those it builds.
    fn note(&self, node: NodeId, flows: &mut Flows) -> Result<(), Halt> {
        let constructor = self.constructor(node);
        for op in constructor.template().ok_or(Halt::MissingSemantics)?.ops() {
            match op {
                TemplateOp::Build(index) if is_built(constructor, index) => {
                    self.note(self.child(node, index)?, flows)?;
                }
                TemplateOp::Label(_) => flows.kinds.push(Flow::Label),
                TemplateOp::Op(op) => self.note_op(&op, node, flows)?,
                TemplateOp::Build(_)
                | TemplateOp::DelaySlot
                | TemplateOp::CrossBuild
                | TemplateOp::Unnamed => {}
            }
        }
        Ok(())
    }

    fn note_op(&self, op: &OpTemplate<'_>, node: NodeId, flows: &mut Flows) -> Result<(), Stop> {
        let Some(to) = op.inputs.first().map(|to| &to.offset) else {
            return Ok(());
        };
        let within = matches!(to.kind(), ConstantKind::Start | ConstantKind::Relative);
        let kind = match op.opcode {
            Opcode::BranchInd => Flow::JumpIndirect,
            Opcode::CallInd => Flow::CallIndirect,
            Opcode::Return => Flow::Return,
            Opcode::Call => Flow::Call,
            Opcode::Branch | Opcode::CBranch if to.kind() == ConstantKind::Next => Flow::ToNext,
            Opcode::Branch if within => Flow::JumpWithin,
            Opcode::Branch => Flow::JumpOut,
            Opcode::CBranch if within => Flow::BranchWithin,
            Opcode::CBranch => Flow::BranchOut,
            _ => return Ok(()),
        };
        flows.kinds.push(kind);
        if matches!(kind, Flow::Call | Flow::JumpOut | Flow::BranchOut) {
            self.note_target(to, node, flows)?;
        }
        Ok(())
    }

    /// Note where a branch or call out of the instruction goes. As Ghidra does, note
    /// nothing for memory at a computed address, nor for a number in the template.
    fn note_target(&self, to: &Constant, node: NodeId, flows: &mut Flows) -> Result<(), Stop> {
        match to.kind() {
            ConstantKind::Next2 => Err(Stop::next2_is_not_available()),
            ConstantKind::Handle => {
                let handle = self.child_handle(node, to)?;
                if handle.pointer.is_none() {
                    // ponytail: a script's addresses are of the default space. Follow
                    // other spaces when a language `ouro` reads has code in two.
                    let in_code = i64::from(handle.space) == self.image.default_space().index;
                    let address = handle.value as u64 & self.space_mask(handle.space)?;
                    flows.targets.push(in_code.then_some(address));
                }
                Ok(())
            }
            _ => Ok(()),
        }
    }
}
