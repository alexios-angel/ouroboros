//! Constructors: the lines of a specification, each one way to read some bytes.
//!
//! ```text
//! constructor      min_length, separator, flow_through, operand_count, operands,
//!                  context_change_count, context_changes, piece_count, pieces, template
//! operand          offset, base, min_length, subtable, symbol, expression, code
//! context change   kind, mask (2 words), shift, source
//! piece            kind (0 text, 1 operand), text or operand index
//! ```
//!
//! What a context change does depends on its kind:
//!
//! ```text
//! 0   the bits of the mask become the value of the expression `source`, moved left by `shift`
//! 1   the bits of the mask, as they are then, reach the code at operand number `source`
//! 2   the same for the code at the symbol `source`
//! ```

use bytemuck::{Pod, Zeroable};

use super::{
    ConstructorId, ContextWords, ExpressionId, Image, Subtable, Symbol, Template, reference,
};
use crate::context::Context;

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
    /// Not zero when the specification says that the operand is an address in code.
    code: i64,
}

#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct ContextChangeRecord {
    kind: i64,
    mask: ContextWords,
    shift: i64,
    source: i64,
}

/// What a constructor does to the context while it is being matched.
#[derive(Clone, Copy)]
pub enum ContextChange<'a> {
    /// The bits of `mask` become the expression's value, moved left by `shift`.
    Set {
        /// The bits that change.
        mask: Context,
        /// How far left the value goes to reach them.
        shift: u32,
        /// What the value is.
        expression: ExpressionId,
    },
    /// The bits of `mask`, as they are at this point, reach the code at `place`.
    Commit {
        /// The bits that reach other code.
        mask: Context,
        /// What stands for the address of that code.
        place: Place<'a>,
    },
}

/// What a constructor names an address by.
#[derive(Clone, Copy)]
pub enum Place<'a> {
    /// One of its operands, by its index.
    Operand(usize),
    /// A symbol, such as the address after the instruction.
    Symbol(Symbol<'a>),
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
    ///
    /// # Panics
    ///
    /// When the image is damaged and a change has a kind this crate does not know.
    pub fn context_changes(self) -> impl Iterator<Item = ContextChange<'a>> {
        let image = self.image;
        let records: &[ContextChangeRecord] = image.records(
            self.record.context_changes as usize,
            self.record.context_change_count as usize,
        );
        records.iter().map(|record| {
            let (mask, source) = (record.mask.get(), record.source as usize);
            let place = match record.kind {
                0 => {
                    return ContextChange::Set {
                        mask,
                        shift: record.shift as u32,
                        expression: ExpressionId(source as u32),
                    };
                }
                1 => Place::Operand(source),
                2 => Place::Symbol(Symbol::new(image, source)),
                kind => panic!("the image holds a context change of unknown kind {kind}"),
            };
            ContextChange::Commit { mask, place }
        })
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

    /// Whether the specification says that the operand is an address in code.
    #[must_use]
    pub fn is_code(self) -> bool {
        self.record.code != 0
    }

    /// The expression that defines the operand, when one does.
    #[must_use]
    pub fn expression(self) -> Option<ExpressionId> {
        reference(self.record.expression).map(|at| ExpressionId(at as u32))
    }

    /// The expression that the operand's value is worked out from: its own, or its symbol's.
    #[must_use]
    pub fn value(self) -> Option<ExpressionId> {
        self.expression().or_else(|| self.symbol()?.expression())
    }
}
