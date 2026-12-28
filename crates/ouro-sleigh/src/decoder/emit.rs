//! Step three: fill in the p-code templates of an instruction's tree.

use ouro_core::Opcode;
use smallvec::smallvec;

use super::node::{Handle, NodeId, Pointer};
use super::{Stop, View};
use crate::Number;
use crate::image::{
    ConstantKind, HandleField, OpTemplate, TemplateOp, VarnodeShape, VarnodeTemplate,
};
use crate::pcode::{CONST_SPACE, Inputs, PcodeOp, Varnode};

/// The temporary that holds a computed address plus a constant sits this far
/// past the temporaries the specification itself uses.
const BITRANGE_EA: u64 = 0x100;

/// Why a template could not be filled in.
enum Halt {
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

/// Fills in the templates of one instruction. Repeats `_Emitter`.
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
}

/// Write the p-code of the instruction whose root is `root` into `ops`. Repeats `_Emitter.emit`.
pub(super) fn emit(view: View<'_>, root: NodeId, ops: &mut Vec<PcodeOp>) -> Result<(), Stop> {
    ops.clear();
    let unique = (view.address & view.image.unique_mask()) << 8;
    let mut emitter = Emitter {
        view,
        ops,
        labels: Vec::new(),
        references: Vec::new(),
        label_base: 0,
        label_count: 0,
        unique,
    };
    match emitter.build(root) {
        Ok(()) => emitter.resolve_labels(),
        Err(Halt::MissingSemantics) => {
            ops.clear();
            ops.push(PcodeOp {
                opcode: Opcode::Unimplemented,
                output: None,
                inputs: Inputs::new(),
            });
            Ok(())
        }
        Err(Halt::Stop(stop)) => Err(stop),
    }
}

impl<'a> Emitter<'a, '_> {
    /// Fill in the template of the constructor at `node`. Repeats `_Emitter.build`.
    fn build(&mut self, node: NodeId) -> Result<(), Halt> {
        let constructor = self.view.constructor(node);
        let template = constructor.template().ok_or(Halt::MissingSemantics)?;
        let outer_base = self.label_base;
        self.label_base = self.label_count;
        self.label_count += Number::from(template.label_count());
        for op in template.ops() {
            match op {
                TemplateOp::Build(index) => {
                    let operand = constructor.operand(index).ok_or(Stop::Unsupported(
                        "a template builds an operand its constructor does not have",
                    ))?;
                    if operand.subtable().is_some() {
                        self.build(self.view.child(node, index)?)?;
                    }
                }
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
                    return Err(
                        Stop::Unsupported("an operation of a number that names none").into(),
                    );
                }
                TemplateOp::Op(op) => self.dump(&op, node)?,
            }
        }
        self.label_base = outer_base;
        Ok(())
    }

    /// Fill in one operation. Memory it reads is loaded before it, and memory
    /// it writes is stored after it. Repeats `_Emitter.dump`.
    fn dump(&mut self, op: &OpTemplate<'_>, node: NodeId) -> Result<(), Stop> {
        let mut inputs = Inputs::new();
        for template in op.inputs {
            let varnode = self.location(template, node)?;
            if let Some((handle, pointer)) = self.memory(template, node)? {
                let (space, address) = self.pointer(template, handle, pointer)?;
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
        if let Some((handle, pointer)) = self.memory(output_template, node)? {
            let (space, address) = self.pointer(output_template, handle, pointer)?;
            self.ops.push(PcodeOp {
                opcode: Opcode::Store,
                output: None,
                inputs: smallvec![space, address, output],
            });
        }
        Ok(())
    }

    /// The varnode a template stands for at `node`. Repeats `_Emitter.location`.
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

    /// The handle a varnode template reads through, when that handle is memory.
    /// Repeats `_Emitter.dynamic`.
    fn memory(
        &self,
        template: &VarnodeTemplate,
        node: NodeId,
    ) -> Result<Option<(&'a Handle, &'a Pointer)>, Stop> {
        if !template.offset.is_handle() {
            return Ok(None);
        }
        let handle = self.view.child_handle(node, &template.offset)?;
        Ok(handle.pointer.as_ref().map(|pointer| (handle, pointer)))
    }

    /// The space constant and the address varnode of a memory handle.
    ///
    /// When the template adds a constant to the address, the sum is computed
    /// into a temporary first. Repeats `_Emitter.pointer`.
    fn pointer(
        &mut self,
        template: &VarnodeTemplate,
        handle: &Handle,
        pointer: &Pointer,
    ) -> Result<(Varnode, Varnode), Stop> {
        let size = small(pointer.size)?;
        let value = handle.value as u64;
        let offset = if pointer.space == CONST_SPACE {
            if size > 8 {
                // The Python looks the mask up in a table of nine, and fails past it.
                return Err(Stop::Unsupported(
                    "a constant address wider than eight bytes",
                ));
            }
            value & size_mask(size)
        } else {
            self.address_in(pointer.space, value)?
        };
        let mut address = Varnode {
            space: pointer.space,
            size,
            offset,
        };
        let plus = (template.offset.value() & 0xFFFF) as u64;
        if template.offset.field() == HandleField::OffsetPlus && plus != 0 {
            let image = self.view.image;
            let sum = Varnode {
                space: image.unique_space() as u32,
                size,
                offset: image.unique_base() + BITRANGE_EA,
            };
            let inputs = smallvec![address, Varnode::constant(plus, size)];
            self.ops.push(PcodeOp {
                opcode: Opcode::IntAdd,
                output: Some(sum),
                inputs,
            });
            address = sum;
        }
        Ok((Varnode::constant(u64::from(handle.space), 4), address))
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

/// A size as a varnode holds it. The Python would carry any number; one that
/// is not small is left to it.
fn small(size: Number) -> Result<u32, Stop> {
    u32::try_from(size)
        .map_err(|_| Stop::Unsupported("a varnode of a size that is not a small number"))
}

/// The mask of a value `size` bytes wide, for sizes up to eight.
fn size_mask(size: u32) -> u64 {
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
