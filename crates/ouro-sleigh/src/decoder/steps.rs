//! Numbers of an instruction, written down as steps that work them out.
//!
//! What a template or an expression stands for is found by a walk through the tree
//! of the instruction. All instructions of one form take the same walk, so it is
//! made once and noted. The steps then give the number for each of them, from its
//! bytes and its address, and no tree is needed.

use smallvec::SmallVec;

use super::View;
use super::emit::{Source, size_mask};
use super::eval::{Named, Point, binary};
use super::handles::table_of;
use super::node::NodeId;
use crate::Number;
use crate::evidence::Reads;
use crate::image::{
    BinaryOperator, Constant, ConstantKind, Expression, ExpressionId, HandleField, HandleTemplate,
    Image, SymbolId, Template, wrap_signed_64,
};
use crate::pcode::{CONST_SPACE, Varnode};

/// One step. All work on the same number.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Step {
    /// The number is a field of the bytes: the token field with this id, for a constructor
    /// whose bytes start here.
    Token(ExpressionId, u8),
    /// It is the instruction's address, or that of the one after it.
    Address,
    Next,
    /// It is the constant with this id.
    Constant(ExpressionId),
    Number(i32),
    /// It becomes the entry with that number of the symbol's table.
    Entry(SymbolId),
    Negate,
    Not,
    /// Set it aside for an operator.
    Save,
    /// It becomes what the operator makes of the number set aside last and of itself.
    Binary(BinaryOperator),
    /// Keep so many of its lowest bits.
    Keep(u8),
    /// Drop so many of its lowest bits.
    Drop(u8),
    Add(u16),
    /// It is done, and is the one with this place among the numbers of the instruction.
    Put(u8),
}

impl Step {
    /// What the number is after a step that works on nothing else. `None` when that fails.
    fn next(self, number: Number, place: Place<'_>) -> Option<Number> {
        Some(match self {
            Self::Token(field, base) => place.image.token(field)?.read(place.data, base.into()),
            Self::Address => place.address.into(),
            Self::Next => place.next_address,
            Self::Constant(constant) => place.image.constant(constant)?.into(),
            Self::Number(value) => value.into(),
            Self::Entry(table) => place.image.symbol(table).number_at(number)?.into(),
            Self::Negate => wrap_signed_64(-number),
            Self::Not => !number,
            Self::Keep(bits) => number & ((1 << bits) - 1),
            Self::Drop(bits) => number >> bits,
            Self::Add(more) => number + Number::from(more),
            Self::Save | Self::Binary(_) | Self::Put(_) => return None,
        })
    }
}

/// Steps while they are written down.
pub(super) struct Steps<'a> {
    view: View<'a>,
    pub list: Vec<Step>,
    /// What they look at.
    pub reads: Reads,
}

/// An instruction whose numbers are worked out.
#[derive(Clone, Copy)]
pub(super) struct Place<'a> {
    pub image: &'a Image,
    pub data: &'a [u8],
    pub address: u64,
    pub next_address: Number,
}

/// Do the steps, and put each number where it is told. `None` when that fails.
pub(super) fn run(steps: &[Step], place: Place<'_>, numbers: &mut [u64]) -> Option<()> {
    let mut number: Number = 0;
    let mut aside: SmallVec<[Number; 4]> = SmallVec::new();
    for step in steps {
        match *step {
            Step::Save => aside.push(number),
            Step::Binary(operator) => number = binary(operator, aside.pop()?, number).ok()?,
            Step::Put(place) => *numbers.get_mut(usize::from(place))? = number as u64,
            step => number = step.next(number, place)?,
        }
    }
    Some(())
}

/// The step that keeps what is under a mask of only lowest bits.
fn keep(mask: u64) -> Option<Step> {
    let bits = mask.trailing_ones();
    (bits == mask.count_ones()).then_some(Step::Keep(bits as u8))
}

/// The step from the offset of a handle in `space` to the offset with a constant's "plus".
/// `None` when they are the same.
fn plus(constant: &Constant, space: u32) -> Option<Step> {
    let plus = constant.value();
    if space == CONST_SPACE {
        let bits = 8 * (plus >> 16).clamp(0, 15) as u8;
        (bits != 0).then_some(Step::Drop(bits))
    } else {
        let more = plus as u16;
        (more != 0).then_some(Step::Add(more))
    }
}

impl<'a> Steps<'a> {
    /// No steps yet, for the instruction of `view`.
    pub(super) fn new(view: View<'a>) -> Self {
        Self {
            view,
            list: Vec::new(),
            reads: Reads::default(),
        }
    }

    fn push(&mut self, step: Step) {
        self.list.push(step);
    }

    /// Add the steps to the value of an expression at `point`. `None` when it may have none
    /// in some instructions.
    pub(super) fn expression(&mut self, expression: ExpressionId, point: Point) -> Option<()> {
        let last = match self.view.image.expression(expression) {
            Expression::OperandValue {
                constructor,
                operand,
            } => match self
                .view
                .operand_at(Named(constructor, operand), point)
                .ok()?
            {
                Some((inner, point)) => return self.expression(inner, point),
                None => Step::Number(0),
            },
            Expression::Negate(inner) => {
                self.expression(inner, point)?;
                Step::Negate
            }
            Expression::Not(inner) => {
                self.expression(inner, point)?;
                Step::Not
            }
            Expression::Binary(BinaryOperator::Divide, ..) => return None,
            Expression::Binary(operator, left, right) => {
                self.expression(left, point)?;
                self.push(Step::Save);
                self.expression(right, point)?;
                Step::Binary(operator)
            }
            _ => return self.leaf(expression, point),
        };
        self.push(last);
        Some(())
    }

    /// Add the step that begins with the value of an expression which has none inside it.
    fn leaf(&mut self, leaf: ExpressionId, point: Point) -> Option<()> {
        let base = self.view.offset_of(point);
        let (step, reads) = match self.view.image.expression(leaf) {
            Expression::Token(field) => {
                let bits = field.bits(base as usize);
                let step = Step::Token(leaf, u8::try_from(base).ok()?);
                (step, Reads::of_bytes(bits))
            }
            Expression::Context(field) => {
                let value = i32::try_from(field.read(self.view.context)).ok()?;
                (Step::Number(value), Reads::of_context(field.bits()))
            }
            Expression::Constant(_) => (Step::Constant(leaf), Reads::default()),
            Expression::Start => (Step::Address, Reads::anything()),
            Expression::End => (Step::Next, Reads::anything()),
            _ => return None,
        };
        self.push(step);
        self.reads = self.reads.and(reads);
        Some(())
    }

    /// Add the steps to the offset of a varnode.
    pub(super) fn offset(&mut self, source: &Source, varnode: Varnode) -> Option<()> {
        match source {
            Source::Address(node) => self.value(*node)?,
            Source::Template(template, node) => {
                let mut others = [template.space, template.size].into_iter();
                if others.any(|other| self.view.is_moving(&other, *node)) {
                    return None;
                }
                self.constant(&template.offset, *node)?;
            }
        }
        self.push(keep(self.view.mask_of(varnode)?)?);
        Some(())
    }

    /// Add the steps to what a constant stands for that is another number in each
    /// instruction of a form.
    fn constant(&mut self, constant: &Constant, node: NodeId) -> Option<()> {
        match constant.kind() {
            ConstantKind::Start => self.push(Step::Address),
            ConstantKind::Next => self.push(Step::Next),
            ConstantKind::Handle => {
                let child = self.view.tree.child(node, constant.operand())?;
                self.value(child)?;
                if constant.field() == HandleField::OffsetPlus {
                    let space = self.view.tree[child].handle.space;
                    self.list.extend(plus(constant, space));
                }
            }
            _ => return None,
        }
        Some(())
    }

    /// Add the steps to the value of the handle of `node`.
    fn value(&mut self, node: NodeId) -> Option<()> {
        if self.view.tree[node].constructor.is_none() {
            let operand = self.view.operand_of(node)?;
            self.expression(operand.value()?, Point::Node(node))?;
            let entry = table_of(operand).map(|table| Step::Entry(table.id()));
            self.list.extend(entry);
            return Some(());
        }
        let template = self.view.constructor(node).template();
        let result = template.and_then(Template::result)?;
        if let Some(child) = self.view.passed_on(result, node) {
            return self.value(child);
        }
        self.constant(&result.pointer_offset, node)?;
        let handle = &self.view.tree[node].handle;
        if handle.pointer.is_none() {
            self.push(keep(self.view.space_mask(handle.space).ok()?)?);
        }
        Some(())
    }
}

impl View<'_> {
    /// What the value of an expression at `point` depends on. `None` when it may have none
    /// in some instructions.
    pub(super) fn reads_of(&self, expression: ExpressionId, point: Point) -> Option<Reads> {
        let mut steps = Steps::new(*self);
        steps.expression(expression, point)?;
        Some(steps.reads)
    }

    /// The bits that the offset of a varnode may have.
    fn mask_of(&self, varnode: Varnode) -> Option<u64> {
        if varnode.space == CONST_SPACE {
            return Some(size_mask(varnode.size.min(8)));
        }
        // A temporary would get bits of the address too.
        let is_temporary = i64::from(varnode.space) == self.image.unique_space();
        let mask = self.space_mask(varnode.space).ok();
        mask.filter(|_| !is_temporary)
    }

    /// The child of `node` whose handle is passed on as the node's own: its value, and what
    /// holds the address when it is memory.
    pub(super) fn passed_on(&self, result: &HandleTemplate, node: NodeId) -> Option<NodeId> {
        let value = &result.pointer_offset;
        let is_passed_on = result.pointer_space.kind() == ConstantKind::Real && value.is_handle();
        self.tree
            .child(node, value.operand())
            .filter(|_| is_passed_on)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::image::testing::{image, with_empty_subtable};

    /// The number that steps make which need no language.
    fn result(steps: &[Step]) -> Option<u64> {
        let mut numbers = [0];
        let image = image(with_empty_subtable(), "");
        let place = Place {
            image: &image,
            data: &[],
            address: 0x1000,
            next_address: 0x1004,
        };
        run(&[steps, &[Step::Put(0)]].concat(), place, &mut numbers)?;
        Some(numbers[0])
    }

    #[test]
    fn an_operator_has_the_number_set_aside_on_its_left() {
        let minus = Step::Binary(BinaryOperator::Subtract);
        let steps = [Step::Next, Step::Save, Step::Address, minus];
        assert_eq!(result(&steps), Some(4));
        // The one set aside last comes first: 9 - (5 - 2).
        let inner = [Step::Number(5), Step::Save, Step::Number(2), minus];
        let outer = [&[Step::Number(9), Step::Save], &inner[..], &[minus]].concat();
        assert_eq!(result(&outer), Some(6));
        assert_eq!(result(&[minus]), None);
    }

    #[test]
    fn bits_are_kept_and_dropped_from_the_lowest_up() {
        let number = Step::Number(-2);
        assert_eq!(result(&[number, Step::Keep(16)]), Some(0xFFFE));
        assert_eq!(result(&[number, Step::Keep(64)]), Some(u64::MAX - 1));
        assert_eq!(result(&[number, Step::Drop(1), Step::Add(3)]), Some(2));
        assert_eq!(result(&[number, Step::Negate]), Some(2));
        assert_eq!(result(&[number, Step::Not]), Some(1));
    }

    #[test]
    fn only_a_mask_of_lowest_bits_is_a_step() {
        assert!(keep(0xFFFF) == Some(Step::Keep(16)));
        assert!(keep(u64::MAX) == Some(Step::Keep(64)));
        assert!(keep(0xFF00).is_none());
    }
}
