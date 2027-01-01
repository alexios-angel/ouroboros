//! Numbers of an instruction that are worked out at once, and not step by step.
//!
//! Nearly every number is a field of the instruction's bytes, or how far something is from
//! the next instruction, or what a table of registers has for a field. One way of working
//! a number out does for all of these, so nobody has to ask which of them it is.

use smallvec::SmallVec;

use super::forms::{MOST_NUMBERS, Numbers};
use super::steps::Step;
use crate::image::{BinaryOperator, Cut, Image, Symbol};

/// One of these numbers. Without anything in it, it is nought.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub(super) struct Field {
    cut: Cut,
    /// Where the entries for it start, if it is looked up in a table.
    table: Option<u8>,
    /// Whether the address of the next instruction is added.
    is_from_next: bool,
    /// What else is added.
    more: u16,
    /// How many of the 64 bits are dropped then, from the highest down.
    dropped: u8,
    /// Its place among the numbers of the instruction.
    place: u8,
}

/// All of a form.
#[derive(Default)]
pub(super) struct Fields {
    pub list: SmallVec<[Field; 4]>,
    /// The tables that they are looked up in, one after the other.
    pub entries: SmallVec<[u16; 16]>,
}

impl From<Cut> for Field {
    fn from(cut: Cut) -> Self {
        Self {
            cut,
            ..Self::default()
        }
    }
}

impl Field {
    /// The address of the next instruction.
    fn next() -> Self {
        Self {
            is_from_next: true,
            ..Self::default()
        }
    }

    /// The sum of two. `None` when they are more than a field and the next address.
    fn plus(self, other: Self) -> Option<Self> {
        let next = Self::next();
        let field = if self == next { other } else { self };
        let is_sum = (self == next || other == next) && field == field.cut.into();
        is_sum.then_some(Self {
            cut: field.cut,
            ..next
        })
    }

    /// The number that it is for an instruction with these bytes.
    fn number(&self, data: &[u8], next: u64, entries: &[u16]) -> u64 {
        let field = self.cut.read(data) as u64;
        let found = match self.table {
            Some(table) => entries[usize::from(table) + field as usize].into(),
            None => field,
        };
        let next = if self.is_from_next { next } else { 0 };
        let sum = found.wrapping_add(next).wrapping_add(self.more.into());
        sum & (u64::MAX >> self.dropped)
    }
}

impl Fields {
    /// Add the number that these steps lead to, which has this place. False when it takes
    /// more than a field has room for.
    pub fn add(&mut self, place: u8, steps: &[Step], image: &Image) -> bool {
        let field = self.sum_up(steps, image);
        let field = field.map(|field| Field { place, ..field });
        self.list.extend(field);
        field.is_some()
    }

    fn sum_up(&mut self, steps: &[Step], image: &Image) -> Option<Field> {
        let (mut number, mut aside) = (Field::default(), Vec::new());
        for step in steps {
            match *step {
                Step::Token(token, base) => number = image.token(token)?.cut(base.into())?.into(),
                Step::Next => number = Field::next(),
                Step::Save => aside.push(number),
                Step::Binary(BinaryOperator::Add) => number = aside.pop()?.plus(number)?,
                Step::Entry(table) => number = self.looked_up(number, image.symbol(table))?,
                Step::Add(more) if number.dropped == 0 => {
                    number.more = number.more.checked_add(more)?;
                }
                Step::Keep(bits @ 1..) => number.dropped = number.dropped.max(64 - bits),
                _ => return None,
            }
        }
        Some(number)
    }

    /// What a table has for a field. `None` when it has nothing for one of its values.
    fn looked_up(&mut self, field: Field, table: Symbol<'_>) -> Option<Field> {
        let start = u8::try_from(self.entries.len()).ok()?;
        if field != field.cut.into() || field.cut.sign != 0 {
            return None;
        }
        let entries = (0..=field.cut.ones).map(|index| table.number_at(index.into()));
        let entries = entries.map(|entry| u16::try_from(entry?).ok());
        let entries: Vec<u16> = entries.collect::<Option<_>>()?;
        self.entries.extend(entries);
        Some(Field {
            table: Some(start),
            ..field
        })
    }

    /// Work all of them out, for an instruction with these bytes before the address `next`.
    pub fn fill(&self, data: &[u8], next: u64, numbers: &mut Numbers) {
        for field in &self.list {
            let number = field.number(data, next, &self.entries);
            numbers[usize::from(field.place) % MOST_NUMBERS] = number;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::image::SymbolId;
    use crate::image::testing::{image, with_empty_subtable};

    #[test]
    fn a_field_with_a_sign_is_not_looked_up() {
        let is_looked_up = |signed| {
            let mut words = with_empty_subtable();
            let start = words.len() as i64;
            words.extend([1, 1, signed, 0, 1, 0, 7, 2]);
            words.extend([7; 8]);
            words.extend([2, 1, start, 0, 8, start + 8, 0]);
            let (image, table) = (image(words, ""), SymbolId(start as u32 + 16));
            let field = image.symbol(table).expression().expect("a field");
            let steps = [Step::Token(field, 0), Step::Entry(table)];
            Fields::default().add(0, &steps, &image)
        };
        assert_eq!([0, 1].map(is_looked_up), [true, false]);
    }
}
