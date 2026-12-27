//! Constructors: the lines of a specification, each one way to read some bytes.
//!
//! ```text
//! constructor      min_length, separator, flow_through, operand_count, operands,
//!                  context_change_count, context_changes, piece_count, pieces, template
//! operand          offset, base, min_length, subtable, symbol, expression
//! context change   position, shift, mask, expression
//! piece            kind (0 text, 1 operand), text or operand index
//! ```

use bytemuck::{Pod, Zeroable};

use super::{ConstructorId, ExpressionId, Image, Subtable, Symbol, Template, reference};

#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct ConstructorRecord {
    /// The fewest bytes the constructor's own pattern takes.
    min_length: i64,
    /// Which piece parts the mnemonic from the operands; negative when none does.
    separator: i64,
    /// The operand that is printed in this constructor's place; negative when there is none.
    flow_through: i64,
    operand_count: i64,
    operands: i64,
    context_change_count: i64,
    context_changes: i64,
    piece_count: i64,
    pieces: i64,
    /// Reference to the p-code template, or zero when the specification gives none.
    template: i64,
}

/// One operand of a constructor.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
pub struct OperandRecord {
    /// Where the operand starts, in bytes after its base.
    offset: i64,
    /// The earlier operand this one starts after, or negative for the constructor's own start.
    base: i64,
    min_length: i64,
    /// Reference to the decision tree of the operand's subtable, or zero.
    subtable: i64,
    /// Reference to the symbol that defines the operand, or zero.
    symbol: i64,
    /// Reference to the expression that defines the operand, or zero.
    expression: i64,
}

/// A change a constructor makes to the context while it is being matched.
///
/// The context becomes
/// `(context & !(mask << position)) | (((value << shift) & mask) << position)`,
/// where `value` is what the expression gives.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
pub struct ContextChange {
    position: i64,
    shift: i64,
    mask: i64,
    expression: i64,
}

#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct PieceRecord {
    kind: i64,
    value: i64,
}

/// One piece of how a constructor is printed.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Piece<'a> {
    /// Text printed as it is.
    Text(&'a str),
    /// The operand with this index, printed in its own way.
    Operand(usize),
}

/// One constructor of a language.
#[derive(Clone, Copy)]
pub struct Constructor<'a> {
    image: &'a Image,
    id: ConstructorId,
    record: &'a ConstructorRecord,
}

impl<'a> Constructor<'a> {
    pub(super) fn new(image: &'a Image, id: ConstructorId) -> Self {
        Self {
            image,
            id,
            record: image.record(id.0 as usize),
        }
    }

    /// What tells this constructor from every other.
    #[must_use]
    pub fn id(self) -> ConstructorId {
        self.id
    }

    /// The fewest bytes the constructor's own pattern takes.
    #[must_use]
    pub fn min_length(self) -> i64 {
        self.record.min_length
    }

    /// The operands, in the order they are resolved.
    #[must_use]
    pub fn operands(self) -> impl ExactSizeIterator<Item = Operand<'a>> {
        let records: &[OperandRecord] = self.image.records(
            self.record.operands as usize,
            self.record.operand_count as usize,
        );
        records.iter().map(move |record| Operand {
            image: self.image,
            record,
        })
    }

    /// How many operands the constructor has.
    #[must_use]
    pub fn operand_count(self) -> usize {
        self.record.operand_count as usize
    }

    /// Operand `index`, or `None` when the constructor has fewer.
    #[must_use]
    pub fn operand(self, index: usize) -> Option<Operand<'a>> {
        (index < self.operand_count()).then(|| Operand {
            image: self.image,
            record: self
                .image
                .record(self.record.operands as usize + index * super::words_of::<OperandRecord>()),
        })
    }

    /// The changes to the context, in the order they are made.
    #[must_use]
    pub fn context_changes(self) -> &'a [ContextChange] {
        self.image.records(
            self.record.context_changes as usize,
            self.record.context_change_count as usize,
        )
    }

    /// The child that is printed in this constructor's place, when it has one.
    #[must_use]
    pub fn flow_through(self) -> Option<usize> {
        usize::try_from(self.record.flow_through).ok()
    }

    /// Every piece, in the order it is printed.
    #[must_use]
    pub fn pieces(self) -> Pieces<'a> {
        let records: &[PieceRecord] = self.image.records(
            self.record.pieces as usize,
            self.record.piece_count as usize,
        );
        Pieces {
            image: self.image,
            records: records.iter(),
        }
    }

    /// The pieces that print the mnemonic: those before the separator, or all
    /// of them when the constructor has none.
    #[must_use]
    pub fn pieces_before_separator(self) -> Pieces<'a> {
        let all = self.pieces();
        match usize::try_from(self.record.separator) {
            Ok(separator) => all.slice(0, separator),
            Err(_) => all,
        }
    }

    /// The pieces that print the operands: those after the separator, or none
    /// when the constructor has none.
    #[must_use]
    pub fn pieces_after_separator(self) -> Pieces<'a> {
        let all = self.pieces();
        match usize::try_from(self.record.separator) {
            Ok(separator) => all.slice(separator + 1, usize::MAX),
            Err(_) => all.slice(0, 0),
        }
    }

    /// The p-code template, or `None` when the specification gives the constructor no semantics.
    #[must_use]
    pub fn template(self) -> Option<Template<'a>> {
        reference(self.record.template).map(|at| Template::new(self.image, at))
    }
}

/// Some of the pieces a constructor is printed with, in order.
#[derive(Clone)]
pub struct Pieces<'a> {
    image: &'a Image,
    records: std::slice::Iter<'a, PieceRecord>,
}

impl Pieces<'_> {
    /// The pieces from `start` up to `end`, both cut to how many there are.
    fn slice(self, start: usize, end: usize) -> Self {
        let records = self.records.as_slice();
        let end = end.min(records.len());
        Self {
            image: self.image,
            records: records[start.min(end)..end].iter(),
        }
    }
}

impl<'a> Iterator for Pieces<'a> {
    type Item = Piece<'a>;

    fn next(&mut self) -> Option<Piece<'a>> {
        let piece = self.records.next()?;
        Some(if piece.kind == 0 {
            Piece::Text(self.image.text(piece.value))
        } else {
            Piece::Operand(piece.value as usize)
        })
    }
}

/// One operand of a constructor: a subtable, a symbol or an expression.
#[derive(Clone, Copy)]
pub struct Operand<'a> {
    image: &'a Image,
    record: &'a OperandRecord,
}

impl<'a> Operand<'a> {
    /// Where the operand starts, in bytes after its base.
    #[must_use]
    pub fn offset(self) -> i64 {
        self.record.offset
    }

    /// The earlier operand this one starts after; `None` for the constructor's own start.
    #[must_use]
    pub fn base(self) -> Option<usize> {
        usize::try_from(self.record.base).ok()
    }

    /// How many bytes the operand takes when it is not a subtable.
    #[must_use]
    pub fn min_length(self) -> i64 {
        self.record.min_length
    }

    /// The table of constructors the operand is read with, when it is one.
    #[must_use]
    pub fn subtable(self) -> Option<Subtable<'a>> {
        reference(self.record.subtable).map(|tree| Subtable::new(self.image, tree))
    }

    /// The symbol that defines the operand, when one does.
    #[must_use]
    pub fn symbol(self) -> Option<Symbol<'a>> {
        reference(self.record.symbol).map(|at| Symbol::new(self.image, at))
    }

    /// The expression that defines the operand, when one does.
    #[must_use]
    pub fn expression(self) -> Option<ExpressionId> {
        reference(self.record.expression).map(|at| ExpressionId(at as u32))
    }
}

impl ContextChange {
    /// The expression whose value goes into the context.
    #[must_use]
    pub fn expression(&self) -> ExpressionId {
        ExpressionId(self.expression as u32)
    }

    /// The context after this change, given what the expression came to.
    #[must_use]
    pub fn apply(&self, context: u64, value: crate::Number) -> u64 {
        let mask = self.mask as u64;
        // Only the bits under the mask are kept, so bits a wide value loses to the shift do not matter.
        let field = ((value << self.shift) as u64) & mask;
        (context & !(mask << self.position)) | (field << self.position)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_context_change_replaces_only_its_field() {
        let change = ContextChange {
            position: 32,
            shift: 4,
            mask: 0xF0,
            expression: 0,
        };
        assert_eq!(
            change.apply(0xFFFF_FFFF_FFFF_FFFF, 0x3),
            0xFFFF_FF3F_FFFF_FFFF
        );
        assert_eq!(change.apply(0, -1), 0x0000_00F0_0000_0000);
    }
}
