//! Symbols: the named things an operand can stand for, other than a subtable.
//!
//! ```text
//! symbol   kind, filled, expression, name, a, b, c
//! ```
//!
//! What `a`, `b` and `c` hold depends on the kind:
//!
//! ```text
//! 0 varnode        space, offset, size
//! 1 varnode list   length, table of symbol references (zero: left out)
//! 2 value map      length, table of values (0xBADBEEF: left out)
//! 3 start, 4 end, 5 next2, 6 epsilon, 7 plain value
//! 8 name list      length, table of text references (-1: left out)
//! ```

use bytemuck::{Pod, Zeroable};

use super::{ExpressionId, Image, SymbolId, reference};
use crate::Number;

/// The value a specification's compiler stores where a value map has no entry.
pub const MISSING_VALUE: i64 = 0xBAD_BEEF;

#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct SymbolRecord {
    kind: i64,
    /// Zero when a table has entries left out, which the decoder must then check for.
    filled: i64,
    /// Reference to the expression that gives the symbol's value or its place in a table, or zero.
    expression: i64,
    name: i64,
    a: i64,
    b: i64,
    c: i64,
}

/// What kind of thing a symbol is.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum SymbolKind {
    /// A fixed register or place in memory.
    Varnode,
    /// One of a list of varnodes, picked by the expression.
    VarnodeList,
    /// One of a list of numbers, picked by the expression.
    ValueMap,
    /// The instruction's address.
    Start,
    /// The address after the instruction.
    End,
    /// The address after the following instruction.
    Next2,
    /// The constant zero.
    Epsilon,
    /// The expression's own value: a field of the instruction or of the context.
    Plain,
    /// One of a list of names, picked by the expression. Its value is the expression's.
    NameList,
}

/// One symbol of a language.
#[derive(Clone, Copy)]
pub struct Symbol<'a> {
    image: &'a Image,
    at: usize,
    record: &'a SymbolRecord,
}

impl<'a> Symbol<'a> {
    pub(super) fn new(image: &'a Image, at: usize) -> Self {
        Self {
            image,
            at,
            record: image.record(at),
        }
    }

    /// What tells this symbol from every other.
    #[must_use]
    pub fn id(self) -> SymbolId {
        SymbolId(self.at as u32)
    }

    /// What kind of symbol this is.
    ///
    /// # Panics
    ///
    /// When the image is damaged and the kind is one this crate does not know.
    #[must_use]
    pub fn kind(self) -> SymbolKind {
        match self.record.kind {
            0 => SymbolKind::Varnode,
            1 => SymbolKind::VarnodeList,
            2 => SymbolKind::ValueMap,
            3 => SymbolKind::Start,
            4 => SymbolKind::End,
            5 => SymbolKind::Next2,
            6 => SymbolKind::Epsilon,
            7 => SymbolKind::Plain,
            8 => SymbolKind::NameList,
            kind => panic!("the image holds a symbol of unknown kind {kind}"),
        }
    }

    /// The symbol's name in the specification.
    #[must_use]
    pub fn name(self) -> &'a str {
        self.image.text(self.record.name)
    }

    /// The expression that gives the symbol's value, or its place in the symbol's table.
    #[must_use]
    pub fn expression(self) -> Option<ExpressionId> {
        reference(self.record.expression).map(|at| ExpressionId(at as u32))
    }

    /// Whether every entry of the symbol's table is there.
    #[must_use]
    pub fn is_filled(self) -> bool {
        self.record.filled != 0
    }

    /// The space, offset and size of a [`SymbolKind::Varnode`].
    #[must_use]
    pub fn varnode(self) -> (i64, i64, i64) {
        (self.record.a, self.record.b, self.record.c)
    }

    /// How many entries the table of a list or map has.
    #[must_use]
    pub fn table_len(self) -> usize {
        self.record.a as usize
    }

    fn table(self) -> &'a [i64] {
        self.image.records(self.record.b as usize, self.table_len())
    }

    /// Whether entry `index` of the table is there. `index` must be below [`Self::table_len`].
    #[must_use]
    pub fn has_entry(self, index: usize) -> bool {
        let missing = match self.kind() {
            SymbolKind::ValueMap => MISSING_VALUE,
            SymbolKind::NameList => -1,
            _ => 0,
        };
        self.table()[index] != missing
    }

    /// Entry `index` of a [`SymbolKind::VarnodeList`]; `None` when the list leaves it out.
    #[must_use]
    pub fn varnode_at(self, index: usize) -> Option<Symbol<'a>> {
        reference(self.table()[index]).map(|at| Symbol::new(self.image, at))
    }

    /// Entry `index` of a [`SymbolKind::ValueMap`], which is [`MISSING_VALUE`] when left out.
    #[must_use]
    pub fn value_at(self, index: usize) -> i64 {
        self.table()[index]
    }

    /// The number that entry `index` of a table stands for: where a register is, or the
    /// number itself. `None` when there is no such entry.
    pub(crate) fn number_at(self, index: Number) -> Option<i64> {
        let index = usize::try_from(index).ok()?;
        let is_there = index < self.table_len() && self.has_entry(index);
        match self.kind() {
            _ if !is_there => None,
            SymbolKind::VarnodeList => self.varnode_at(index).map(|varnode| varnode.varnode().1),
            SymbolKind::ValueMap => Some(self.value_at(index)),
            _ => i64::try_from(index).ok(),
        }
    }

    /// Whether the entries of a table differ only in their numbers: no register in it has
    /// another size than the others, or is in another space.
    pub(crate) fn is_even(self) -> bool {
        let places = (0..self.table_len()).filter(|index| self.has_entry(*index));
        let mut kinds = places.map(|index| {
            let varnode = (self.kind() == SymbolKind::VarnodeList).then(|| self.varnode_at(index));
            varnode.flatten().map(|varnode| {
                let (space, _, size) = varnode.varnode();
                (space, size)
            })
        });
        let first = kinds.next();
        kinds.all(|kind| Some(kind) == first)
    }

    /// Entry `index` of a [`SymbolKind::NameList`]; `None` when the list leaves it out.
    #[must_use]
    pub fn name_at(self, index: usize) -> Option<&'a str> {
        let name = self.table()[index];
        (name != -1).then(|| self.image.text(name))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::image::testing::{header, image};

    /// A symbol with a table, whose first entry is the size of a register that it names.
    fn table(kind: i64, sizes: [i64; 2]) -> (Image, SymbolId) {
        let mut words = header();
        words.extend([2, 0]); // the first subtable
        for (place, size) in (0..).zip(sizes) {
            words.extend([0, 1, 0, 0, 2, 0x20 + 8 * place, size]);
        }
        let entries = if kind == 1 {
            [19, 26, 0]
        } else {
            [700, 70, MISSING_VALUE]
        };
        words.extend(entries);
        words.extend([kind, 0, 0, 0, 3, 33, 0]);
        (image(words, ""), SymbolId(36))
    }

    #[test]
    fn an_entry_of_a_table_stands_for_a_number() {
        let (registers, id) = table(1, [4, 4]);
        let number = |index| registers.symbol(id).number_at(index);
        assert_eq!(
            [0, 1, 2, 3, -1].map(number),
            [Some(0x20), Some(0x28), None, None, None]
        );
        let (values, id) = table(2, [4, 4]);
        let number = |index| values.symbol(id).number_at(index);
        assert_eq!([0, 1, 2, 3].map(number), [Some(700), Some(70), None, None]);
        let (names, id) = table(8, [4, 4]);
        assert_eq!(names.symbol(id).number_at(1), Some(1));
        assert_eq!(names.symbol(id).id(), id);
    }

    #[test]
    fn registers_of_two_sizes_are_not_even() {
        let is_even = |kind, sizes| {
            let (image, id) = table(kind, sizes);
            image.symbol(id).is_even()
        };
        assert!(is_even(1, [4, 4]));
        assert!(!is_even(1, [4, 8]));
        assert!(is_even(2, [4, 8]));
    }
}
