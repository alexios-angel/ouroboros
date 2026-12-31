//! Evaluates pattern expressions.
//!
//! # Why 128 bits are enough
//!
//! A leaf is a field of at most 64 bits (signed or not), a 64-bit constant,
//! or an address just past 64 bits. `+`, `-`, `*`, `<<` and negation wrap
//! their result to a signed 64-bit number, so only the low 64 bits of what
//! they compute matter, and wrapping 128-bit arithmetic has those right. `&`,
//! `|`, `^`, `~`, `>>` and `/` never give a number longer than their longest
//! input. So no value is ever longer than 66 bits.

use super::node::NodeId;
use super::{Stop, View};
use crate::Number;
use crate::image::{BinaryOperator, ConstructorId, Expression, ExpressionId, wrap_signed_64};

/// How deep an expression may nest, which is far deeper than any does.
const MAX_NESTING: u32 = 64;

/// Where an expression is evaluated.
#[derive(Clone, Copy, Debug)]
pub(super) enum Point {
    /// At a node of the instruction's tree.
    Node(NodeId),
    /// At a place made up to work out one operand's value: it has an offset
    /// and a constructor, and nothing above or below it.
    Scratch {
        offset: u32,
        constructor: ConstructorId,
    },
}

/// An operand as an expression names it: by its constructor and its number there.
#[derive(Clone, Copy)]
pub(super) struct Named(pub ConstructorId, pub usize);

/// An evaluation at one point, so deep inside of others.
#[derive(Clone, Copy)]
struct Evaluation<'a> {
    view: &'a View<'a>,
    point: Point,
    nesting: u32,
}

impl Evaluation<'_> {
    fn value(&self, expression: ExpressionId) -> Result<Number, Stop> {
        let view = self.view;
        Ok(match view.image.expression(expression) {
            Expression::Token(field) => field.read(view.data, view.offset_of(self.point) as usize),
            Expression::Context(field) => field.read(view.context),
            Expression::Constant(value) => Number::from(value),
            Expression::Start => Number::from(view.address),
            Expression::End => view.next_address,
            Expression::Next2 => return Err(Stop::next2_is_not_available()),
            Expression::OperandValue {
                constructor,
                operand,
            } => match view.operand_at(Named(constructor, operand), self.point)? {
                Some((inner, point)) => Self { point, ..*self }.below(inner)?,
                None => 0,
            },
            Expression::Negate(inner) => wrap_signed_64(-self.below(inner)?),
            Expression::Not(inner) => !self.below(inner)?,
            Expression::Binary(operator, left, right) => {
                let left = self.below(left)?;
                binary(operator, left, self.below(right)?)?
            }
        })
    }

    /// The value of an expression inside of the one that is worked out.
    fn below(&self, inner: ExpressionId) -> Result<Number, Stop> {
        let nesting = self.nesting + 1;
        if nesting > MAX_NESTING {
            return Err(Stop::Damaged("an expression nests very deeply"));
        }
        Self { nesting, ..*self }.value(inner)
    }
}

/// Why an operand has no place.
fn outside() -> Stop {
    Stop::invalid("an operand is used outside its constructor")
}

impl View<'_> {
    /// The value of an expression at `point`.
    pub(super) fn eval(&self, expression: ExpressionId, point: Point) -> Result<Number, Stop> {
        let evaluation = Evaluation {
            view: self,
            point,
            nesting: 0,
        };
        evaluation.value(expression)
    }

    pub(super) fn offset_of(&self, point: Point) -> u32 {
        match point {
            Point::Node(node) => self.tree[node].offset,
            Point::Scratch { offset, .. } => offset,
        }
    }

    /// The expression that gives the value of an operand, whose constructor must be at or
    /// above `point`, and where it is evaluated. `None` when it has none; its value is then
    /// zero.
    pub(super) fn operand_at(
        &self,
        Named(constructor, index): Named,
        point: Point,
    ) -> Result<Option<(ExpressionId, Point)>, Stop> {
        let operand = self.image.constructor(constructor).operand(index);
        let operand = operand.ok_or(Stop::Damaged(
            "an expression names an operand its constructor does not have",
        ))?;
        let Some(expression) = operand.value() else {
            return Ok(None);
        };
        let offset = match (point, operand.base()) {
            (Point::Node(start), None) => {
                let found = self.above(start, constructor)?;
                add_offset(self.tree[found].offset, operand.offset())?
            }
            (Point::Node(start), Some(_)) => {
                let found = self.above(start, constructor)?;
                self.tree[self.child(found, index)?].offset
            }
            (
                Point::Scratch {
                    constructor: own, ..
                },
                _,
            ) if own != constructor => {
                return Err(outside());
            }
            (Point::Scratch { offset, .. }, None) => add_offset(offset, operand.offset())?,
            (Point::Scratch { .. }, Some(_)) => {
                return Err(Stop::Damaged("an operand is looked at before it is made"));
            }
        };
        let place = Point::Scratch {
            offset,
            constructor,
        };
        Ok(Some((expression, place)))
    }

    /// The node of `constructor` that is nearest above `start`, or `start` itself.
    fn above(&self, start: NodeId, constructor: ConstructorId) -> Result<NodeId, Stop> {
        let mut found = start;
        while self.tree[found].constructor != Some(constructor) {
            found = self.tree[found].parent.ok_or_else(outside)?;
        }
        Ok(found)
    }
}

/// `offset + more`, where both count bytes of one instruction.
pub(super) fn add_offset(offset: u32, more: i64) -> Result<u32, Stop> {
    u32::try_from(i64::from(offset) + more)
        .map_err(|_| Stop::Damaged("an offset far outside the instruction"))
}

/// What an operator gives.
pub(super) fn binary(
    operator: BinaryOperator,
    left: Number,
    right: Number,
) -> Result<Number, Stop> {
    // A shift moves by the low six bits of its right side.
    let amount = (right & 63) as u32;
    Ok(match operator {
        BinaryOperator::Add => wrap_signed_64(left.wrapping_add(right)),
        BinaryOperator::Subtract => wrap_signed_64(left.wrapping_sub(right)),
        BinaryOperator::Multiply => wrap_signed_64(left.wrapping_mul(right)),
        BinaryOperator::ShiftLeft => wrap_signed_64(left.wrapping_shl(amount)),
        BinaryOperator::ShiftRight => left >> amount,
        BinaryOperator::And => left & right,
        BinaryOperator::Or => left | right,
        BinaryOperator::Xor => left ^ right,
        BinaryOperator::Divide => {
            if right == 0 {
                return Err(Stop::invalid("a pattern divides by zero"));
            }
            let quotient = (left.unsigned_abs() / right.unsigned_abs()) as Number;
            if (left < 0) == (right < 0) {
                quotient
            } else {
                -quotient
            }
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const MAX: Number = i64::MAX as Number;

    #[test]
    fn arithmetic_wraps_to_64_bits() {
        assert_eq!(
            binary(BinaryOperator::Add, MAX, 1),
            Ok(Number::from(i64::MIN))
        );
        assert_eq!(binary(BinaryOperator::Subtract, 0, 1), Ok(-1));
        assert_eq!(binary(BinaryOperator::Multiply, MAX, 2), Ok(-2));
        assert_eq!(
            binary(BinaryOperator::ShiftLeft, 1, 63),
            Ok(Number::from(i64::MIN))
        );
        // An unsigned 64-bit field does not fit a signed word; its square still wraps right.
        let wide = Number::from(u64::MAX);
        assert_eq!(binary(BinaryOperator::Multiply, wide, wide), Ok(1));
    }

    #[test]
    fn shifts_use_the_low_six_bits_of_the_amount() {
        assert_eq!(binary(BinaryOperator::ShiftLeft, 1, 64), Ok(1));
        assert_eq!(binary(BinaryOperator::ShiftRight, 0x100, 68), Ok(0x10));
        assert_eq!(binary(BinaryOperator::ShiftRight, -8, 1), Ok(-4));
        assert_eq!(binary(BinaryOperator::ShiftRight, 8, -1), Ok(0));
    }

    #[test]
    fn bit_operators_do_not_wrap() {
        let wide = Number::from(u64::MAX);
        assert_eq!(binary(BinaryOperator::And, wide, -1), Ok(wide));
        assert_eq!(binary(BinaryOperator::Or, wide, 0), Ok(wide));
        assert_eq!(binary(BinaryOperator::Xor, wide, 1), Ok(wide - 1));
    }

    #[test]
    fn division_rounds_toward_zero() {
        assert_eq!(binary(BinaryOperator::Divide, 7, 2), Ok(3));
        assert_eq!(binary(BinaryOperator::Divide, -7, 2), Ok(-3));
        assert_eq!(binary(BinaryOperator::Divide, 7, -2), Ok(-3));
        assert_eq!(binary(BinaryOperator::Divide, -7, -2), Ok(3));
        assert!(matches!(
            binary(BinaryOperator::Divide, 1, 0),
            Err(Stop::Invalid(_))
        ));
    }
}
