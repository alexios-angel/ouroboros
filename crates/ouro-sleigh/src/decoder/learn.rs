//! What an instruction has in common with others: how its form is made.

use smallvec::SmallVec;

use super::emit::{Source, emit_form};
use super::eval::Point;
use super::forms::{Form, Op};
use super::handles::table_of;
use super::node::NodeId;
use super::steps::{Step, Steps};
use super::{Instruction, View};
use crate::evidence::{Evidence, Reads};
use crate::image::{
    Constant, ConstantKind, HandleField, HandleTemplate, Image, Operand, Template, VarnodeTemplate,
};
use crate::pcode::{PcodeOp, Varnode};

/// A varnode of a form, and the steps to its offset when that is not always the same.
#[derive(PartialEq, Eq)]
struct Slot {
    varnode: Varnode,
    steps: Vec<Step>,
}

/// The varnodes of a form while it is made, each once.
#[derive(Default)]
struct Slots(Vec<Slot>);

impl Slots {
    /// The place of a varnode among them. A new one goes last.
    fn place(&mut self, slot: Slot) -> Option<u8> {
        let known = self.0.iter().position(|other| *other == slot);
        let place = known.unwrap_or(self.0.len());
        if known.is_none() {
            self.0.push(slot);
        }
        u8::try_from(place).ok()
    }

    /// The steps to all of them.
    fn steps(&self) -> SmallVec<[Step; 8]> {
        let moving = self.0.iter().enumerate();
        let moving = moving.filter(|(_, slot)| !slot.steps.is_empty());
        let steps = moving.flat_map(|(place, slot)| {
            let put = Step::Put(place as u8);
            slot.steps.iter().copied().chain([put])
        });
        steps.collect()
    }
}

impl Instruction {
    /// The form of the instructions whose bits under `known` are the same as this one's,
    /// which was read from `data` at `address`. `None` when they have none.
    pub(super) fn form(mut self, image: &Image, place: (&[u8], u64), known: u128) -> Option<Form> {
        let (data, address) = place;
        // What it changes for code elsewhere could fail with other numbers.
        if !self.commits.is_empty() {
            return None;
        }
        for node in self.tree.bottom_up() {
            let moves = self.view(image, data, address).moves(node, known)?;
            self.tree[node].moves = moves;
        }
        self.view(image, data, address).form(self.length)
    }
}

impl View<'_> {
    /// Note what the operands show of the instruction. A number shows nothing but the bits
    /// of the context that it is made from.
    pub(super) fn note_operands(&self, seen: &mut Evidence) -> Option<()> {
        for node in self.tree.bottom_up() {
            let Some(value) = self.operand_of(node).and_then(Operand::value) else {
                continue;
            };
            let reads = self.steps_to(value, Point::Node(node))?.reads;
            seen.read(if self.is_choice(node) {
                reads
            } else {
                Reads::of_context(reads.context)
            });
        }
        Some(())
    }

    /// Whether the operand at `node` is from a table which it may look past the end of, or
    /// whose entries differ in more than their numbers. Most registers do not. An entry that
    /// is left out shows when the instruction is decoded.
    fn is_choice(&self, node: NodeId) -> bool {
        let Some(table) = self.operand_of(node).and_then(table_of) else {
            return false;
        };
        let field = table.expression().and_then(|place| self.image.token(place));
        let is_there = field.is_some_and(|field| field.is_below(table.table_len()));
        !(is_there && table.is_even())
    }

    /// Whether the value of the handle of `node` is another one in other instructions
    /// whose bits under `known` are the same. Those below it are marked already. `None`
    /// when more of the handle is another one.
    fn moves(&self, node: NodeId, known: u128) -> Option<bool> {
        if self.tree[node].constructor.is_none() {
            let Some(value) = self.operand_of(node).and_then(Operand::value) else {
                return Some(false);
            };
            let reads = self.steps_to(value, Point::Node(node))?.reads;
            return Some(reads.more || reads.bytes & !known != 0);
        }
        let template = self.constructor(node).template();
        let Some(result) = template.and_then(Template::result) else {
            return Some(false);
        };
        let moves = match self.passed_on(result, node) {
            Some(child) => self.tree[child].moves,
            None => self.is_moving(&result.pointer_offset, node),
        };
        let mut others = others_of(result).into_iter();
        let more = others.any(|other| self.is_moving(&other, node));
        (!more).then_some(moves)
    }

    /// The form of the instruction, of which the nodes that move are marked.
    fn form(&self, length: u32) -> Option<Form> {
        let (made, blanks) = emit_form(*self).ok()?;
        let mut slots = Slots::default();
        let mut ops = SmallVec::new();
        for (place, op) in made.iter().enumerate() {
            let source = |input| blanks.get(&(place, input));
            ops.push(self.form_op(op, source, &mut slots)?);
        }
        let (mut steps, varnodes) = (slots.steps(), slots.0.iter().map(|slot| slot.varnode));
        let mut varnodes: SmallVec<_> = varnodes.collect();
        ops.shrink_to_fit();
        steps.shrink_to_fit();
        varnodes.shrink_to_fit();
        Some(Form {
            length,
            varnodes,
            steps,
            ops,
        })
    }

    /// An operation of a form. `source` tells for its output, which is `None`, and for each
    /// input what it is made from when it is a blank.
    fn form_op<'a>(
        &self,
        op: &PcodeOp,
        source: impl Fn(Option<usize>) -> Option<&'a Source>,
        slots: &mut Slots,
    ) -> Option<Op> {
        let mut place = |varnode: &Varnode, input| {
            let slot = self.slot(*varnode, source(input))?;
            slots.place(slot)
        };
        let mut inputs = [0; _];
        if op.inputs.len() > inputs.len() {
            return None;
        }
        for (input, varnode) in op.inputs.iter().enumerate() {
            inputs[input] = place(varnode, Some(input))?;
        }
        Some(Op {
            opcode: op.opcode,
            output: match &op.output {
                Some(varnode) => Some(place(varnode, None)?),
                None => None,
            },
            count: op.inputs.len() as u8,
            inputs,
        })
    }

    fn slot(&self, varnode: Varnode, source: Option<&Source>) -> Option<Slot> {
        let mut steps = Steps::default();
        let mut offset = varnode.offset;
        if let Some(source) = source {
            self.offset_steps(source, varnode, &mut steps)?;
            offset = 0;
        }
        Some(Slot {
            varnode: Varnode { offset, ..varnode },
            steps: steps.list,
        })
    }

    /// Whether a varnode of the template at `node` is another one in each instruction of
    /// a form.
    pub(super) fn is_blank(&self, varnode: &VarnodeTemplate, node: NodeId) -> bool {
        let mut parts = [varnode.space, varnode.offset, varnode.size].into_iter();
        parts.any(|part| self.is_moving(&part, node))
    }

    /// Whether what a constant stands for is another number in each of them. Of memory it is
    /// the temporary that it is loaded into, which stays.
    pub(super) fn is_moving(&self, constant: &Constant, node: NodeId) -> bool {
        match constant.kind() {
            ConstantKind::Start | ConstantKind::Next | ConstantKind::Next2 => true,
            ConstantKind::Handle => match constant.field() {
                HandleField::Space | HandleField::Size => false,
                HandleField::Offset | HandleField::OffsetPlus => {
                    let child = self.tree.child(node, constant.operand());
                    child.is_none_or(|child| {
                        let child = &self.tree[child];
                        child.moves && child.handle.pointer.is_none()
                    })
                }
            },
            _ => false,
        }
    }
}

/// All constants of a handle but the one that its value is made from.
fn others_of(result: &HandleTemplate) -> [Constant; 6] {
    [
        result.space,
        result.size,
        result.pointer_space,
        result.pointer_size,
        result.temp_space,
        result.temp_offset,
    ]
}
