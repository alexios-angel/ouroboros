//! What an instruction has in common with others: how its form is made.

use smallvec::SmallVec;

use super::emit::{Blanks, emit_form, has_own_bits};
use super::eval::Point;
use super::fields::Fields;
use super::forms::{Blank, FIRST_NUMBER, Form, MOST_NUMBERS, NOTHING, OWN_BITS};
use super::handles::table_of;
use super::needs::Needs;
use super::node::NodeId;
use super::steps::{Step, Steps};
use super::{Instruction, View};
use crate::evidence::{Evidence, Reads};
use crate::image::{
    Constant, ConstantKind, HandleField, HandleTemplate, Image, Operand, Template, VarnodeTemplate,
};
use crate::pcode::{Pcode, PcodeOp, Varnode};

/// A varnode in some operations: the place of its operation, and which input of that it
/// is. `None` means the output.
type At = (usize, Option<usize>);

/// All varnodes of some operations, the output of each before its inputs.
fn varnodes_in(ops: &[PcodeOp]) -> impl Iterator<Item = (At, &Varnode)> {
    ops.iter().enumerate().flat_map(|(place, op)| {
        let output = op.output.iter().map(|output| (None, output));
        let varnodes = output.chain((0..).map(Some).zip(&op.inputs));
        varnodes.map(move |(input, varnode)| ((place, input), varnode))
    })
}

/// The numbers that a form has put into its varnodes, while it is made.
struct Numbered<'a> {
    view: View<'a>,
    /// What the varnodes are made from that are other ones in each instruction.
    sources: Blanks,
    /// The steps to each number that has to be worked out.
    steps: Vec<Vec<Step>>,
}

impl Numbered<'_> {
    /// The varnode of a form that stands for the one at a place.
    fn blank(&mut self, at: At, varnode: &Varnode) -> Option<Blank> {
        let number = match self.sources.get(&at) {
            Some(source) => {
                let mut steps = Steps::new(self.view);
                steps.offset(source, *varnode)?;
                self.place(steps.list)?
            }
            None if has_own_bits(self.view.image, varnode) => OWN_BITS,
            None => NOTHING,
        };
        Blank::of(varnode, number)
    }

    /// The place of the number that these steps lead to. A new one goes last.
    fn place(&mut self, steps: Vec<Step>) -> Option<u8> {
        let known = self.steps.iter().position(|other| *other == steps);
        let place = usize::from(FIRST_NUMBER) + known.unwrap_or(self.steps.len());
        if known.is_none() {
            self.steps.push(steps);
        }
        (place < MOST_NUMBERS).then_some(place as u8)
    }

    /// What works them out: those that are only fields, and the steps to the others, one
    /// after the other.
    fn split(&self) -> (Fields, Box<[Step]>) {
        let (mut fields, mut others) = (Fields::default(), Vec::new());
        for (place, steps) in (FIRST_NUMBER..).zip(&self.steps) {
            if !fields.add(place, steps, self.view.image) {
                others.extend(steps);
                others.push(Step::Put(place));
            }
        }
        fields.list.shrink_to_fit();
        fields.entries.shrink_to_fit();
        (fields, others.into())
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
            let reads = self.reads_of(value, Point::Node(node))?;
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
            let reads = self.reads_of(value, Point::Node(node))?;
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
        let (made, sources) = emit_form(*self).ok()?;
        let pcode: Pcode = made.iter().collect();
        let mut numbered = Numbered {
            view: *self,
            sources,
            steps: Vec::new(),
        };
        let varnodes = varnodes_in(&made);
        let varnodes = varnodes.map(|(place, varnode)| numbered.blank(place, varnode));
        let mut varnodes: SmallVec<_> = varnodes.collect::<Option<_>>()?;
        varnodes.shrink_to_fit();
        let (fields, steps) = numbered.split();
        Some(Form {
            length,
            heads: pcode.heads().into(),
            varnodes,
            fields,
            steps,
            needs: Needs::everything(),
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
