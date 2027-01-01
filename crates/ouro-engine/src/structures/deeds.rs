//! What the functions of a program do with their first argument.

use ouro_program::Pointer;

use super::layout::Place;
use crate::acts::{Act, Base, Past};
use crate::ground::{Ground, next_named};
use crate::maker::Look;

/// A function whose address is kept in the data.
pub(super) enum Kept {
    /// The one of the program with this number.
    Own(usize),
    /// One of another file.
    Foreign,
}

impl Kept {
    pub fn own(self) -> Option<usize> {
        match self {
            Self::Own(function) => Some(function),
            Self::Foreign => None,
        }
    }
}

/// The functions of a program, each by its number.
#[derive(Clone, Copy)]
pub(super) struct Deeds<'a> {
    pub ground: &'a Ground<'a>,
    pub looks: &'a [Option<Look>],
}

impl<'a> Deeds<'a> {
    /// What a function does with its first argument.
    fn with_first(self, function: usize) -> &'a [(Past, Act)] {
        let look = self.looks[function].as_ref();
        look.map_or(&[], |look| look.fields.on(Base::Argument(0)))
    }

    /// The fields that a function uses of what its first argument points at, the
    /// first first, and whether each is a number with a fraction.
    pub fn fields(self, function: usize) -> Vec<(Place, bool)> {
        let field = |(at, act): &(Past, Act)| match act {
            Act::Read(size, is_real) | Act::Write(size, is_real) if *size <= Place::WIDEST => {
                Some((Place::new(at.more(), *size), *is_real))
            }
            _ => None,
        };
        let mut fields: Vec<_> = self.with_first(function).iter().filter_map(field).collect();
        fields.sort_unstable();
        // Zero is put into any field as a whole number.
        fields.dedup_by(|next, kept| {
            let is_same = next.0 == kept.0;
            kept.1 |= is_same && next.1;
            is_same
        });
        fields
    }

    /// The functions that a function hands its own first argument as theirs.
    pub fn handed(self, function: usize) -> impl Iterator<Item = usize> {
        let calls = self.looks[function].as_ref().map(|look| &look.passed.calls);
        let calls = calls.into_iter().flat_map(move |calls| {
            let own = self.with_first(function).iter();
            own.filter_map(|(at, act)| match act {
                Act::Hand(callee, 0) if at.more() == 0 => Some(calls[*callee as usize].0),
                _ => None,
            })
        });
        calls.filter_map(move |callee| self.ground.functions.index_of(callee))
    }

    /// The places in the data whose addresses a function puts at the start of
    /// what its first argument points at, in the order it does that.
    pub fn puts(self, function: usize) -> impl Iterator<Item = u64> {
        let own = self.with_first(function).iter();
        own.filter_map(move |(at, act)| self.kept(function, act).filter(|_| at.more() == 0))
    }

    /// The places in the data whose addresses a function puts anywhere.
    pub fn puts_anywhere(self, function: usize) -> impl Iterator<Item = u64> {
        let look = self.looks[function].as_ref();
        let acts = look.into_iter().flat_map(|look| &look.fields.acts);
        acts.filter_map(move |(_, act)| self.kept(function, act))
    }

    fn kept(self, function: usize, act: &Act) -> Option<u64> {
        let Act::Keep(_, what) = act else { return None };
        match self.looks[function].as_ref()?.fields.bases[what.base()] {
            Base::Fixed(address) => Some(address),
            _ => None,
        }
    }

    /// The functions whose addresses are kept one after another from a place on.
    /// Where code names another place, something else begins.
    pub fn functions_from(self, start: u64) -> impl Iterator<Item = Kept> {
        let end = next_named(&self.ground.named, start).unwrap_or(u64::MAX);
        let slots = (start..end).step_by(self.word() as usize);
        slots.map_while(move |slot| self.function_at(slot))
    }

    /// The function whose address is kept at a place in the data for good.
    pub fn function_at(self, slot: u64) -> Option<Kept> {
        if let Some(Pointer::Import(_)) = self.ground.program.pointer_at(slot) {
            return Some(Kept::Foreign);
        }
        let held = self.ground.constant(slot, self.word())?;
        let function = self.ground.functions.index_of(u64::try_from(held).ok()?);
        function.map(Kept::Own)
    }

    /// How many bytes an address has.
    pub const fn word(self) -> u32 {
        self.ground.target.machine.pointer_size
    }
}

#[cfg(test)]
mod tests {
    use ouro_program::Program;

    use super::*;
    use crate::acts::Fields;
    use crate::testing::{corpus, ground, unseen};

    #[test]
    fn a_field_that_gets_zero_may_have_a_fraction() {
        let at = |more| Past::at(0).unwrap().and(more).unwrap();
        let acts = vec![
            (at(8), Act::Read(4, true)),
            (at(8), Act::Write(4, false)),
            (at(0x10), Act::Write(8, false)),
            // These are several fields.
            (at(0x20), Act::Write(16, false)),
            (at(0x30), Act::Give),
        ];
        let look = Look {
            fields: Fields::of(&[Base::Argument(0)], acts),
            ..Look::default()
        };
        let deeds = Deeds {
            ground: &ground(b""),
            looks: &[Some(look), None],
        };
        let wanted = [(Place::new(8, 4), true), (Place::new(0x10, 8), false)];
        assert_eq!(deeds.fields(0), wanted);
        assert_eq!(deeds.fields(1), []);
    }

    #[test]
    fn a_function_of_another_file_can_be_in_a_table() {
        let file = corpus("basic.O2");
        let program = Program::read(&file).unwrap();
        let deeds = Deeds {
            ground: &unseen(&program),
            looks: &[],
        };
        // The address of `strtol` comes there.
        assert!(matches!(deeds.function_at(0x10_3FC8), Some(Kept::Foreign)));
        // A file begins with something else.
        assert!(deeds.function_at(program.base()).is_none());
    }
}
