//! P-code templates: the operations a constructor stands for, with blanks.
//!
//! The blanks are *constants*, filled in from the instruction being decoded:
//! its address, its operands' handles, the language's address spaces.
//!
//! ```text
//! template   label_count, result, op_count, then the operations back to back
//! result     seven constants: space, size, pointer_space, pointer_offset,
//!            pointer_size, temp_space, temp_offset
//! operation  opcode, has_output, input_count, argument, then the output
//!            varnode when it has one, then the input varnodes
//! varnode    three constants: space, offset, size
//! constant   tag, value
//! ```
//!
//! `argument` is the operand a build directive runs, or the number a label
//! directive defines; any other operation leaves it zero. A
//! constant's `tag` packs three things: its kind in bits 0 to 7, the field of
//! a handle it selects in bits 8 to 15, and an operand index from bit 16 up.

use bytemuck::{Pod, Zeroable};
use ouro_core::Opcode;

use super::{Image, reference, words_of};

const BUILD: i64 = 60;
const DELAY_SLOT: i64 = 61;
const LABEL: i64 = 65;
const CROSS_BUILD: i64 = 66;

#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct TemplateRecord {
    /// How many labels the template defines.
    label_count: i64,
    /// Reference to the handle the constructor exports, or zero when it exports none.
    result: i64,
    op_count: i64,
}

#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct OpRecord {
    opcode: i64,
    has_output: i64,
    input_count: i64,
    argument: i64,
}

/// A blank in a template.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
pub struct Constant {
    tag: i64,
    value: i64,
}

/// What a [`Constant`] is filled in from.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum ConstantKind {
    /// A number written in the specification.
    Real,
    /// A field of an operand's handle.
    Handle,
    /// The instruction's address.
    Start,
    /// The address after the instruction.
    Next,
    /// The address after the following instruction.
    Next2,
    /// The index of the space instructions live in.
    CurrentSpace,
    /// The size of an address in that space.
    CurrentSpaceSize,
    /// The index of a space the specification names.
    SpaceId,
    /// The number of a label, to be replaced by a distance in operations.
    Relative,
    /// One of the four kinds that only a flow override gives a value to.
    FlowOverride(u8),
}

/// Which field of a handle a [`ConstantKind::Handle`] constant selects.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum HandleField {
    /// The space of the varnode, or of the temporary that memory is loaded into.
    Space,
    /// Its offset.
    Offset,
    /// Its size.
    Size,
    /// Its offset, moved by the amount the constant carries.
    OffsetPlus,
}

impl Constant {
    /// What the constant is filled in from.
    ///
    /// # Panics
    ///
    /// When the image is damaged and the kind is one this crate does not know.
    #[must_use]
    pub fn kind(&self) -> ConstantKind {
        match self.tag & 0xFF {
            0 => ConstantKind::Real,
            1 => ConstantKind::Handle,
            2 => ConstantKind::Start,
            3 => ConstantKind::Next,
            4 => ConstantKind::Next2,
            5 => ConstantKind::CurrentSpace,
            6 => ConstantKind::CurrentSpaceSize,
            7 => ConstantKind::SpaceId,
            8 => ConstantKind::Relative,
            kind @ 9..=12 => ConstantKind::FlowOverride(kind as u8),
            kind => panic!("the image holds a template constant of unknown kind {kind}"),
        }
    }

    /// Whether the constant is a field of an operand's handle.
    #[must_use]
    pub fn is_handle(&self) -> bool {
        self.tag & 0xFF == 1
    }

    /// Which operand's handle a [`ConstantKind::Handle`] constant reads.
    #[must_use]
    pub fn operand(&self) -> usize {
        (self.tag >> 16) as usize
    }

    /// Which field of that handle it reads.
    ///
    /// # Panics
    ///
    /// When the image is damaged and the field is one this crate does not know.
    #[must_use]
    pub fn field(&self) -> HandleField {
        match (self.tag >> 8) & 0xFF {
            0 => HandleField::Space,
            1 => HandleField::Offset,
            2 => HandleField::Size,
            3 => HandleField::OffsetPlus,
            field => panic!("the image holds a handle constant with unknown field {field}"),
        }
    }

    /// The number a constant carries beside its kind: a space's index, or a handle's "plus".
    #[must_use]
    pub fn value(&self) -> i64 {
        self.value
    }

    /// The number a [`ConstantKind::Real`] or [`ConstantKind::Relative`]
    /// constant is, which is 64 bits with no sign.
    #[must_use]
    pub fn real(&self) -> u64 {
        self.value as u64
    }
}

/// A varnode with blanks: three constants.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
pub struct VarnodeTemplate {
    /// The address space.
    pub space: Constant,
    /// The offset in that space, or the value when the space is the constant one.
    pub offset: Constant,
    /// The size in bytes.
    pub size: Constant,
}

/// The ways a varnode template is most often filled in.
///
/// Telling them apart first lets the decoder fill in the usual ones in one
/// step, where each of the three constants would otherwise be worked out on
/// its own.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum VarnodeShape {
    /// Space, offset and size are all written in the specification: a
    /// register, a temporary or a number.
    Fixed,
    /// The varnode is what p-code sees of the operand with this index, whole.
    Operand(usize),
    /// Anything else.
    Mixed,
}

impl VarnodeTemplate {
    /// Which of the usual shapes the template has.
    #[must_use]
    pub fn shape(&self) -> VarnodeShape {
        /// The tags of the space, offset and size fields of operand zero's handle.
        const SPACE_OF_HANDLE: i64 = 1;
        const OFFSET_OF_HANDLE: i64 = 1 | 1 << 8;
        const SIZE_OF_HANDLE: i64 = 1 | 2 << 8;
        const SPACE_ID: i64 = 7;
        const REAL: i64 = 0;

        let (space, offset, size) = (self.space.tag, self.offset.tag, self.size.tag);
        if space == SPACE_ID && offset == REAL && size == REAL {
            return VarnodeShape::Fixed;
        }
        // The operand's index is the tag from bit 16 up, and must be the same in all three.
        let operand = space & !0xFFFF;
        if space == operand | SPACE_OF_HANDLE
            && offset == operand | OFFSET_OF_HANDLE
            && size == operand | SIZE_OF_HANDLE
        {
            return VarnodeShape::Operand(self.space.operand());
        }
        VarnodeShape::Mixed
    }
}

/// The handle a constructor exports, with blanks.
///
/// When `pointer_space` is a real constant the handle is a varnode: `space`,
/// `pointer_offset` and `size`. Otherwise it is memory in `space` at the
/// address held by the varnode (`pointer_space`, `pointer_offset`,
/// `pointer_size`), and p-code loads it into the temporary (`temp_space`,
/// `temp_offset`).
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
pub struct HandleTemplate {
    /// The space of the varnode, or the space the memory is in.
    pub space: Constant,
    /// The size of the value.
    pub size: Constant,
    /// The space of the varnode that holds the address.
    pub pointer_space: Constant,
    /// The varnode's offset, or the offset of the varnode that holds the address.
    pub pointer_offset: Constant,
    /// The size of the varnode that holds the address.
    pub pointer_size: Constant,
    /// The space of the temporary that the memory is loaded into.
    pub temp_space: Constant,
    /// The offset of that temporary.
    pub temp_offset: Constant,
}

/// One p-code operation with blanks.
#[derive(Clone, Copy)]
pub struct OpTemplate<'a> {
    /// What the operation does.
    pub opcode: Opcode,
    /// Where the result goes, when the operation has one.
    pub output: Option<&'a VarnodeTemplate>,
    /// What the operation reads.
    pub inputs: &'a [VarnodeTemplate],
}

/// One entry of a template: an operation, or a directive to the decoder.
#[derive(Clone, Copy)]
pub enum TemplateOp<'a> {
    /// Put the p-code of this operand here.
    Build(usize),
    /// This place is the label with this number.
    Label(i64),
    /// Put the following instruction here. Not supported.
    DelaySlot,
    /// Put p-code at another instruction. Not supported.
    CrossBuild,
    /// An operation of a number that p-code has no name for.
    Unnamed,
    /// A p-code operation.
    Op(OpTemplate<'a>),
}

/// What a record is, by its number: a directive, or an operation of p-code.
fn named<'a>(
    record: &OpRecord,
    output: Option<&'a VarnodeTemplate>,
    inputs: &'a [VarnodeTemplate],
) -> TemplateOp<'a> {
    match record.opcode {
        BUILD => TemplateOp::Build(record.argument as usize),
        LABEL => TemplateOp::Label(record.argument),
        DELAY_SLOT => TemplateOp::DelaySlot,
        CROSS_BUILD => TemplateOp::CrossBuild,
        number => match u32::try_from(number).ok().and_then(Opcode::from_number) {
            Some(opcode) => TemplateOp::Op(OpTemplate {
                opcode,
                output,
                inputs,
            }),
            None => TemplateOp::Unnamed,
        },
    }
}

/// The p-code template of one constructor.
#[derive(Clone, Copy)]
pub struct Template<'a> {
    image: &'a Image,
    at: usize,
    record: &'a TemplateRecord,
}

impl<'a> Template<'a> {
    pub(super) fn new(image: &'a Image, at: usize) -> Self {
        Self {
            image,
            at,
            record: image.record(at),
        }
    }

    /// How many labels the template defines.
    #[must_use]
    pub fn label_count(self) -> i64 {
        self.record.label_count
    }

    /// The handle the constructor exports, when it exports one.
    #[must_use]
    pub fn result(self) -> Option<&'a HandleTemplate> {
        reference(self.record.result).map(|at| self.image.record(at))
    }

    /// The operations and directives, in order.
    pub fn ops(self) -> impl Iterator<Item = TemplateOp<'a>> {
        let image = self.image;
        let mut at = self.at + words_of::<TemplateRecord>();
        (0..self.record.op_count).map(move |_| {
            let record: &OpRecord = image.record(at);
            at += words_of::<OpRecord>();
            let output = (record.has_output != 0).then(|| {
                let output: &VarnodeTemplate = image.record(at);
                at += words_of::<VarnodeTemplate>();
                output
            });
            let inputs: &[VarnodeTemplate] = image.records(at, record.input_count as usize);
            at += inputs.len() * words_of::<VarnodeTemplate>();
            named(record, output, inputs)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_tag_packs_kind_field_and_operand() {
        let constant = Constant {
            tag: 1 | 3 << 8 | 5 << 16,
            value: 7,
        };
        assert_eq!(constant.kind(), ConstantKind::Handle);
        assert!(constant.is_handle());
        assert_eq!(constant.field(), HandleField::OffsetPlus);
        assert_eq!(constant.operand(), 5);
        assert_eq!(constant.value(), 7);
        assert_eq!(
            Constant { tag: 11, value: 0 }.kind(),
            ConstantKind::FlowOverride(11)
        );
    }

    fn varnode(space: i64, offset: i64, size: i64) -> VarnodeTemplate {
        let constant = |tag| Constant { tag, value: 0 };
        VarnodeTemplate {
            space: constant(space),
            offset: constant(offset),
            size: constant(size),
        }
    }

    #[test]
    fn the_usual_shapes_are_told_from_the_tags() {
        // Kinds: 0 real, 1 handle, 3 next, 7 space id. Handle fields: 0 space, 1 offset, 2 size.
        let handle = |field: i64, operand: i64| 1 | field << 8 | operand << 16;
        assert_eq!(varnode(7, 0, 0).shape(), VarnodeShape::Fixed);
        assert_eq!(
            varnode(handle(0, 3), handle(1, 3), handle(2, 3)).shape(),
            VarnodeShape::Operand(3)
        );
        // A jump target, an operand's offset with a size of its own, two operands mixed.
        assert_eq!(varnode(7, 3, 0).shape(), VarnodeShape::Mixed);
        assert_eq!(varnode(7, handle(1, 3), 0).shape(), VarnodeShape::Mixed);
        assert_eq!(
            varnode(handle(0, 3), handle(1, 4), handle(2, 3)).shape(),
            VarnodeShape::Mixed
        );
        // An operand's offset moved by a "plus" is not the operand whole.
        assert_eq!(
            varnode(handle(0, 3), handle(3, 3), handle(2, 3)).shape(),
            VarnodeShape::Mixed
        );
    }
}
