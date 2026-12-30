//! Step three: fill in the p-code templates of an instruction's tree.

use std::collections::BTreeMap;

use ouro_core::Opcode;
use smallvec::smallvec;

use super::node::{NodeId, Tree};
use super::{Stop, View, small};
use crate::Number;
use crate::image::{
    ConstantKind, HandleField, Image, OpTemplate, TemplateOp, VarnodeShape, VarnodeTemplate,
};
use crate::pcode::{CONST_SPACE, Inputs, PcodeOp, Varnode};

/// The temporary that holds a computed address plus a constant sits this far
/// past the temporaries the specification itself uses.
const BITRANGE_EA: u64 = 0x100;

/// Why a template could not be filled in.
pub(super) enum Halt {
    /// A constructor of the instruction has no p-code template. The whole
    /// instruction then stands for one "unimplemented" operation.
    MissingSemantics,
    Stop(Stop),
}

impl From<Stop> for Halt {
    fn from(stop: Stop) -> Self {
        Self::Stop(stop)
    }
}

/// A jump to a label, waiting for the label's place to be known.
struct LabelReference {
    /// The operation whose first input names the label.
    op: usize,
    label: Number,
}

/// The varnodes in the p-code of a form of instructions that are other ones in each of
/// them. Each is found by the place of its operation, and by which input of that it is;
/// `None` means the output.
pub(super) type Blanks = BTreeMap<(usize, Option<usize>), Source>;

/// What a varnode is made from.
pub(super) enum Source {
    /// A template of the constructor at a node.
    Template(VarnodeTemplate, NodeId),
    /// The handle of a node that is memory: the varnode holds its address.
    Address(NodeId),
}

/// Fills in the templates of one instruction.
struct Emitter<'a, 'ops> {
    view: View<'a>,
    ops: &'ops mut Vec<PcodeOp>,
    /// Each label defined so far, with the index of the operation that follows it.
    labels: Vec<(Number, usize)>,
    references: Vec<LabelReference>,
    /// Labels are numbered from zero in every template. This is added to the
    /// numbers of the template being filled in, so that no two share one.
    label_base: Number,
    label_count: Number,
    /// What is mixed into the offset of every temporary, so that two
    /// instructions never share one.
    unique: u64,
    /// The blanks met so far, when the p-code is for a form of instructions.
    blanks: Option<Blanks>,
}

/// Write the p-code of the instruction whose root is `root` into `ops`.
pub(super) fn emit(view: View<'_>, root: NodeId, ops: &mut Vec<PcodeOp>) -> Result<(), Stop> {
    ops.clear();
    Emitter::new(view, ops).emit(root)
}

/// The p-code of a form of instructions, made from one of them, and the blanks in
/// it. Its temporaries have nothing mixed in.
pub(super) fn emit_form(view: View<'_>) -> Result<(Vec<PcodeOp>, Blanks), Stop> {
    let mut ops = Vec::new();
    let mut emitter = Emitter::new(view, &mut ops);
    emitter.unique = 0;
    emitter.blanks = Some(Blanks::new());
    emitter.emit(Tree::ROOT)?;
    let blanks = emitter.blanks.unwrap_or_default();
    Ok((ops, blanks))
}

impl<'a, 'ops> Emitter<'a, 'ops> {
    fn new(view: View<'a>, ops: &'ops mut Vec<PcodeOp>) -> Self {
        Self {
            view,
            ops,
            labels: Vec::new(),
            references: Vec::new(),
            label_base: 0,
            label_count: 0,
            unique: own_bits(view.image, view.address),
            blanks: None,
        }
    }

    /// Fill in the templates of all constructors from `root` down.
    fn emit(&mut self, root: NodeId) -> Result<(), Stop> {
        match self.build(root) {
            Ok(()) => self.resolve_labels(),
            Err(Halt::MissingSemantics) => {
                self.ops.clear();
                self.ops.push(PcodeOp {
                    opcode: Opcode::Unimplemented,
                    output: None,
                    inputs: Inputs::new(),
                });
                self.blanks.iter_mut().for_each(Blanks::clear);
                Ok(())
            }
            Err(Halt::Stop(stop)) => Err(stop),
        }
    }

    /// Fill in the template of the constructor at `node`.
    fn build(&mut self, node: NodeId) -> Result<(), Halt> {
        let constructor = self.view.constructor(node);
        let template = constructor.template().ok_or(Halt::MissingSemantics)?;
        let outer_base = self.label_base;
        self.label_base = self.label_count;
        self.label_count += Number::from(template.label_count());
        for op in template.ops() {
            match op {
                TemplateOp::Build(index) => self.build_operand(node, index)?,
                TemplateOp::Label(number) => self
                    .labels
                    .push((Number::from(number) + self.label_base, self.ops.len())),
                // ponytail: delay slots and crossbuilds need the neighbouring
                // instructions; x86 and AArch64 have neither. Add them when the
                // Python does, with the first language that has them.
                TemplateOp::DelaySlot | TemplateOp::CrossBuild => {
                    return Err(
                        Stop::invalid("delay slots and crossbuilds are not supported yet").into(),
                    );
                }
                TemplateOp::Unnamed => {
                    return Err(Stop::Damaged("an operation of a number that names none").into());
                }
                TemplateOp::Op(op) => self.dump(&op, node)?,
            }
        }
        self.label_base = outer_base;
        Ok(())
    }

    /// Fill in the template of an operand of the constructor at `node`, if it has one.
    fn build_operand(&mut self, node: NodeId, index: usize) -> Result<(), Halt> {
        let operand = self.view.constructor(node).operand(index);
        let operand = operand.ok_or(Stop::Damaged(
            "a template builds an operand its constructor does not have",
        ))?;
        if operand.subtable().is_some() {
            self.build(self.view.child(node, index)?)?;
        }
        Ok(())
    }

    /// Fill in one operation. Memory it reads is loaded before it, and memory
    /// it writes is stored after it.
    fn dump(&mut self, op: &OpTemplate<'_>, node: NodeId) -> Result<(), Stop> {
        let mut inputs = Inputs::new();
        for template in op.inputs {
            let varnode = self.location(template, node)?;
            if let Some((space, address)) = self.pointer(template, node)? {
                self.ops.push(PcodeOp {
                    opcode: Opcode::Load,
                    output: Some(varnode),
                    inputs: smallvec![space, address],
                });
            }
            inputs.push(varnode);
        }
        if op
            .inputs
            .first()
            .is_some_and(|first| first.offset.kind() == ConstantKind::Relative)
        {
            let label = Number::from(inputs[0].offset) + self.label_base;
            self.references.push(LabelReference {
                op: self.ops.len(),
                label,
            });
        }
        self.note_blanks(op, node);
        let Some(output_template) = op.output else {
            self.ops.push(PcodeOp {
                opcode: op.opcode,
                output: None,
                inputs,
            });
            return Ok(());
        };
        let output = self.location(output_template, node)?;
        self.ops.push(PcodeOp {
            opcode: op.opcode,
            output: Some(output),
            inputs,
        });
        if let Some((space, address)) = self.pointer(output_template, node)? {
            self.ops.push(PcodeOp {
                opcode: Opcode::Store,
                output: None,
                inputs: smallvec![space, address, output],
            });
        }
        Ok(())
    }

    /// For a form of instructions, note the blanks that the operation which comes next has
    /// from its template.
    fn note_blanks(&mut self, op: &OpTemplate<'_>, node: NodeId) {
        let Some(blanks) = &mut self.blanks else {
            return;
        };
        let inputs = op.inputs.iter().enumerate();
        let inputs = inputs.map(|(index, template)| (Some(index), template));
        let varnodes = op.output.map(|template| (None, template));
        let varnodes = varnodes.into_iter().chain(inputs);
        let moving = varnodes.filter(|(_, template)| self.view.is_blank(template, node));
        let op = self.ops.len();
        blanks.extend(
            moving.map(|(input, template)| ((op, input), Source::Template(*template, node))),
        );
    }

    /// The same for an input that holds the address of memory.
    fn note_address(&mut self, node: NodeId, input: usize) {
        if let Some(blanks) = &mut self.blanks
            && self.view.tree[node].moves
        {
            blanks.insert((self.ops.len(), Some(input)), Source::Address(node));
        }
    }

    /// The varnode a template stands for at `node`.
    fn location(&self, template: &VarnodeTemplate, node: NodeId) -> Result<Varnode, Stop> {
        let view = &self.view;
        // The two usual shapes are filled in at once. What they give is what
        // the last arm would, constant by constant.
        let (space, size, offset) = match template.shape() {
            VarnodeShape::Fixed => (
                template.space.value() as u32,
                small(Number::from(template.size.real()))?,
                Number::from(template.offset.real()),
            ),
            VarnodeShape::Operand(operand) => {
                let handle = view.operand_handle_at(node, operand)?;
                let (space, offset) = handle.seen();
                (space, small(handle.size)?, offset)
            }
            VarnodeShape::Mixed => (
                view.fix_space(&template.space, node)?,
                small(view.fix(&template.size, node)?)?,
                view.fix(&template.offset, node)?,
            ),
        };
        let offset = offset as u64;
        let offset = if space == CONST_SPACE {
            offset & size_mask(size.min(8))
        } else {
            self.address_in(space, offset)?
        };
        Ok(Varnode {
            space,
            size,
            offset,
        })
    }

    /// `offset` as an address in `space`: a temporary gets this instruction's
    /// own bits mixed in, and anything else is cut to what the space can address.
    fn address_in(&self, space: u32, offset: u64) -> Result<u64, Stop> {
        if i64::from(space) == self.view.image.unique_space() {
            Ok(offset | self.unique)
        } else {
            Ok(offset & self.view.space_mask(space)?)
        }
    }

    /// The space constant and the address varnode of the memory that a varnode template
    /// reads or writes. `None` when it is no memory.
    ///
    /// When the template adds a constant to the address, the sum is computed
    /// into a temporary first.
    fn pointer(
        &mut self,
        template: &VarnodeTemplate,
        node: NodeId,
    ) -> Result<Option<(Varnode, Varnode)>, Stop> {
        if !template.offset.is_handle() {
            return Ok(None);
        }
        let child = self.view.child(node, template.offset.operand())?;
        let handle = &self.view.tree[child].handle;
        let Some(pointer) = &handle.pointer else {
            return Ok(None);
        };
        let size = small(pointer.size)?;
        let mut address = Varnode {
            space: pointer.space,
            size,
            offset: self.address_in(pointer.space, handle.value as u64)?,
        };
        let plus = (template.offset.value() & 0xFFFF) as u64;
        let is_sum = template.offset.field() == HandleField::OffsetPlus && plus != 0;
        self.note_address(child, usize::from(!is_sum));
        if is_sum {
            address = self.sum(address, plus);
        }
        let space = Varnode::constant(u64::from(handle.space), 4);
        Ok(Some((space, address)))
    }

    /// Add a constant to an address. The sum is put into a temporary.
    fn sum(&mut self, address: Varnode, plus: u64) -> Varnode {
        let image = self.view.image;
        let sum = Varnode {
            space: image.unique_space() as u32,
            size: address.size,
            offset: image.unique_base() + BITRANGE_EA,
        };
        self.ops.push(PcodeOp {
            opcode: Opcode::IntAdd,
            output: Some(sum),
            inputs: smallvec![address, Varnode::constant(plus, address.size)],
        });
        sum
    }

    /// Turn every jump to a label into a distance in operations.
    fn resolve_labels(&mut self) -> Result<(), Stop> {
        for reference in &self.references {
            // A label defined twice is where it was defined last.
            let (_, target) = self
                .labels
                .iter()
                .rfind(|(label, _)| *label == reference.label)
                .ok_or_else(|| Stop::invalid("a template jumps to a label it does not define"))?;
            let jump = &mut self.ops[reference.op].inputs[0];
            jump.offset = label_distance(reference.op, *target, jump.size);
        }
        Ok(())
    }
}

/// What is mixed into the offsets of an instruction's temporaries.
fn own_bits(image: &Image, address: u64) -> u64 {
    (address & image.unique_mask()) << 8
}

/// Give the temporaries of a form the bits of the instruction at `address`. Those of the
/// specification lie below the base.
pub(super) fn own(varnodes: &mut [Varnode], image: &Image, address: u64) {
    let bits = own_bits(image, address);
    for varnode in varnodes {
        let is_temporary = i64::from(varnode.space) == image.unique_space();
        if is_temporary && varnode.offset < image.unique_base() {
            varnode.offset |= bits;
        }
    }
}

/// The mask of a value `size` bytes wide, for sizes up to eight.
pub(super) fn size_mask(size: u32) -> u64 {
    if size >= 8 {
        u64::MAX
    } else {
        (1 << (8 * size)) - 1
    }
}

/// How many operations lie from the jump at `from` to the label at `to`,
/// as a number `size` bytes wide.
fn label_distance(from: usize, to: usize, size: u32) -> u64 {
    (to as u64).wrapping_sub(from as u64) & size_mask(size)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_size_mask_covers_its_bytes() {
        assert_eq!(size_mask(0), 0);
        assert_eq!(size_mask(1), 0xFF);
        assert_eq!(size_mask(4), 0xFFFF_FFFF);
        assert_eq!(size_mask(8), u64::MAX);
    }

    #[test]
    fn a_backward_jump_is_a_negative_distance_in_its_size() {
        assert_eq!(label_distance(2, 5, 4), 3);
        assert_eq!(label_distance(5, 2, 4), 0xFFFF_FFFD);
        assert_eq!(label_distance(5, 2, 1), 0xFD);
        assert_eq!(label_distance(5, 2, 8), u64::MAX - 2);
    }
}
