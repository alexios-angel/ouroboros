//! Pattern expressions: the arithmetic a specification does on an instruction's bits.
//!
//! An expression is a small tree. Each node starts with its kind:
//!
//! ```text
//! 1  token field     big_endian, signed, byte_start, byte_count, shift, mask, top_bit
//! 2  context field   signed, shift, mask, top_bit
//! 3  constant        value
//! 4  start           the instruction's address
//! 5  end             the address after the instruction
//! 6  next2           the address after the following instruction
//! 7  operand value   constructor, operand index
//! 8  negate          expression
//! 9  not             expression
//! 10 to 18           + - * << >> & | ^ /, each with left and right
//! ```

use bytemuck::{Pod, Zeroable};

use super::{ConstructorId, ExpressionId, Image};
use crate::context::Context;
use crate::evidence::Bits;
use crate::{Number, bytes};

const FIRST_BINARY: i64 = 10;

/// A field of the instruction's bytes.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
pub struct TokenField {
    kind: i64,
    big_endian: i64,
    signed: i64,
    /// Where the token's bytes start, counted from the constructor's first byte.
    byte_start: i64,
    byte_count: i64,
    /// How far right to move the token so that the field ends at bit zero.
    shift: i64,
    mask: i64,
    /// The field's highest bit, which is its sign when it is signed.
    top_bit: i64,
}

/// A field of the context register.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
pub struct ContextField {
    kind: i64,
    signed: i64,
    shift: i64,
    mask: i64,
    top_bit: i64,
}

/// An operator with two operands.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum BinaryOperator {
    /// `+`, wrapped to 64 bits.
    Add,
    /// `-`, wrapped to 64 bits.
    Subtract,
    /// `*`, wrapped to 64 bits.
    Multiply,
    /// `<<` by the low six bits of the right side, wrapped to 64 bits.
    ShiftLeft,
    /// `>>` by the low six bits of the right side.
    ShiftRight,
    /// `&`
    And,
    /// `|`
    Or,
    /// `^`
    Xor,
    /// `/`, rounded toward zero.
    Divide,
}

const BINARY_OPERATORS: [BinaryOperator; 9] = [
    BinaryOperator::Add,
    BinaryOperator::Subtract,
    BinaryOperator::Multiply,
    BinaryOperator::ShiftLeft,
    BinaryOperator::ShiftRight,
    BinaryOperator::And,
    BinaryOperator::Or,
    BinaryOperator::Xor,
    BinaryOperator::Divide,
];

/// One node of a pattern expression.
#[derive(Clone, Copy)]
pub enum Expression<'a> {
    /// A field of the instruction's bytes.
    Token(&'a TokenField),
    /// A field of the context register.
    Context(&'a ContextField),
    /// A number written in the specification.
    Constant(i64),
    /// The instruction's address.
    Start,
    /// The address after the instruction.
    End,
    /// The address after the following instruction.
    Next2,
    /// The value of an operand of a constructor further up the tree.
    OperandValue {
        /// The constructor that owns the operand.
        constructor: ConstructorId,
        /// Which of its operands.
        operand: usize,
    },
    /// `-x`, wrapped to 64 bits.
    Negate(ExpressionId),
    /// `~x`
    Not(ExpressionId),
    /// Two expressions and the operator between them.
    Binary(BinaryOperator, ExpressionId, ExpressionId),
}

impl Image {
    /// The token field with this id, if it is one.
    pub(crate) fn token(&self, id: ExpressionId) -> Option<&TokenField> {
        match self.expression(id) {
            Expression::Token(field) => Some(field),
            _ => None,
        }
    }

    /// The constant with this id, if it is one.
    pub(crate) fn constant(&self, id: ExpressionId) -> Option<i64> {
        match self.expression(id) {
            Expression::Constant(value) => Some(value),
            _ => None,
        }
    }

    /// The expression node with this id.
    ///
    /// # Panics
    ///
    /// When the image is damaged and the node has a kind this crate does not know.
    #[must_use]
    pub fn expression(&self, id: ExpressionId) -> Expression<'_> {
        let at = id.0 as usize;
        let word = |index: usize| self.words[at + index];
        let below = |index: usize| ExpressionId(word(index) as u32);
        match word(0) {
            1 => Expression::Token(self.record(at)),
            2 => Expression::Context(self.record(at)),
            3 => Expression::Constant(word(1)),
            4 => Expression::Start,
            5 => Expression::End,
            6 => Expression::Next2,
            7 => Expression::OperandValue {
                constructor: ConstructorId(word(1) as u32),
                operand: word(2) as usize,
            },
            8 => Expression::Negate(below(1)),
            9 => Expression::Not(below(1)),
            kind => {
                let operator = usize::try_from(kind - FIRST_BINARY)
                    .ok()
                    .and_then(|index| BINARY_OPERATORS.get(index));
                let operator = operator.unwrap_or_else(|| {
                    panic!("the image holds an expression of unknown kind {kind}")
                });
                Expression::Binary(*operator, below(1), below(2))
            }
        }
    }
}

impl TokenField {
    /// The bits of an instruction that [`Self::read`] looks at. `None` when some lie too
    /// far behind for a [`Bits`].
    pub(crate) fn bits(&self, base: usize) -> Option<Bits> {
        let field = (self.mask as u64) << self.shift;
        let count = self.byte_count as usize;
        let field = if self.big_endian != 0 {
            field
        } else {
            field.swap_bytes() >> (64 - 8 * count)
        };
        Bits::before(base + self.byte_start as usize + count, field, 0)
    }

    /// Whether the field is always one of the first `count` numbers.
    pub(crate) fn is_below(&self, count: usize) -> bool {
        self.signed == 0 && (self.mask as u64) < count as u64
    }

    /// The field's value in the instruction bytes that start at `base`.
    ///
    /// Bytes past the end of `data` read as zero.
    #[must_use]
    pub fn read(&self, data: &[u8], base: usize) -> Number {
        let (start, count) = (base + self.byte_start as usize, self.byte_count as usize);
        let token = if self.big_endian != 0 {
            bytes::big_endian(data, start, count)
        } else {
            bytes::little_endian(data, start, count)
        };
        extend_sign(
            (token >> self.shift) & self.mask as u64,
            self.signed != 0,
            self.top_bit,
            self.mask,
        )
    }
}

impl ContextField {
    /// The bits of the context that [`Self::read`] looks at.
    pub(crate) fn bits(&self) -> Context {
        Context::field(self.shift, self.mask)
    }

    /// The field's value in this context.
    #[must_use]
    pub fn read(&self, context: Context) -> Number {
        extend_sign(
            context.bits_from(self.shift) & self.mask as u64,
            self.signed != 0,
            self.top_bit,
            self.mask,
        )
    }
}

/// A field's bits as a number: negative when the field is signed and its top bit is set.
fn extend_sign(field: u64, signed: bool, top_bit: i64, mask: i64) -> Number {
    let number = Number::from(field);
    if signed && field >> top_bit != 0 {
        number - (Number::from(mask as u64) + 1)
    } else {
        number
    }
}

/// Keep the low 64 bits of a number and read them as signed, as SLEIGH's arithmetic does.
#[must_use]
pub fn wrap_signed_64(number: Number) -> Number {
    Number::from(number as i64)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn token(
        big_endian: bool,
        signed: bool,
        byte_count: i64,
        shift: i64,
        mask: i64,
        top_bit: i64,
    ) -> TokenField {
        TokenField {
            kind: 1,
            big_endian: big_endian.into(),
            signed: signed.into(),
            byte_start: 1,
            byte_count,
            shift,
            mask,
            top_bit,
        }
    }

    #[test]
    fn a_token_field_is_cut_out_of_its_bytes() {
        let data = [0xAA, 0x34, 0x12];
        assert_eq!(token(false, false, 2, 0, 0xFFFF, 15).read(&data, 0), 0x1234);
        assert_eq!(token(true, false, 2, 0, 0xFFFF, 15).read(&data, 0), 0x3412);
        assert_eq!(token(false, false, 2, 4, 0xF, 3).read(&data, 0), 0x3);
    }

    #[test]
    fn a_signed_field_with_its_top_bit_set_is_negative() {
        let data = [0x00, 0xFE];
        assert_eq!(token(false, true, 1, 0, 0xFF, 7).read(&data, 0), -2);
        assert_eq!(token(false, false, 1, 0, 0xFF, 7).read(&data, 0), 0xFE);
        // All 64 bits, unsigned, do not fit a signed word, and must stay positive.
        let data = [0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF];
        assert_eq!(
            token(false, false, 8, 0, -1, 63).read(&data, 0),
            Number::from(u64::MAX)
        );
        assert_eq!(token(false, true, 8, 0, -1, 63).read(&data, 0), -1);
    }

    #[test]
    fn a_context_field_is_cut_out_of_the_context() {
        let field = ContextField {
            kind: 2,
            signed: 0,
            shift: 60,
            mask: 0b111,
            top_bit: 2,
        };
        assert_eq!(field.read(Context(0xA000_0000_0000_0000)), 0b010);
        // Two bits on each side of the register's middle, read as a signed number.
        let field = ContextField {
            kind: 2,
            signed: 1,
            shift: 62,
            mask: 0b1111,
            top_bit: 3,
        };
        assert_eq!(field.read(Context(0b1010 << 62)), -6);
    }

    #[test]
    fn wrapping_keeps_the_low_64_bits() {
        assert_eq!(wrap_signed_64(Number::from(u64::MAX)), -1);
        assert_eq!(wrap_signed_64(1 << 64), 0);
        assert_eq!(wrap_signed_64(-5), -5);
        assert_eq!(wrap_signed_64(1 << 63), Number::from(i64::MIN));
    }
}
