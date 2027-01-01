//! What the functions of a program do with the objects that they get.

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
    /// Which argument of a function points at its object: the one whose method
    /// it is, if it is one.
    pub fn object(self, function: usize) -> u8 {
        let look = self.looks[function].as_ref();
        look.map_or(0, |look| look.fields.object())
    }

    /// What a function does with its object.
    fn with_object(self, function: usize) -> &'a [(Past, Act)] {
        let object = Base::Argument(self.object(function));
        let look = self.looks[function].as_ref();
        look.map_or(&[], |look| look.fields.on(object))
    }

    /// The fields that a function uses of its object, the first first, and
    /// whether each is a number with a fraction.
    pub fn fields(self, function: usize) -> Vec<(Place, bool)> {
        let field = |(at, act): &(Past, Act)| match act {
            Act::Read(size, is_real) | Act::Write(size, is_real) if *size <= Place::WIDEST => {
                Some((Place::new(at.more(), *size), *is_real))
            }
            _ => None,
        };
        let own = self.with_object(function).iter();
        let mut fields: Vec<_> = own.filter_map(field).collect();
        fields.sort_unstable();
        // Zero is put into any field as a whole number.
        fields.dedup_by(|next, kept| {
            let is_same = next.0 == kept.0;
            kept.1 |= is_same && next.1;
            is_same
        });
        fields
    }

    /// The functions whose object is that of a function that calls them.
    pub fn handed(self, function: usize) -> impl Iterator<Item = usize> {
        let calls = self.looks[function].as_ref().map(|look| &look.passed.calls);
        let calls = calls.into_iter().flat_map(move |calls| {
            let own = self.with_object(function).iter();
            own.filter_map(|(at, act)| match act {
                Act::Hand(callee, index) if at.more() == 0 => {
                    Some((calls[*callee as usize].0, *index))
                }
                _ => None,
            })
        });
        calls.filter_map(move |(callee, index)| {
            let callee = self.ground.functions.index_of(callee)?;
            (self.object(callee) == index).then_some(callee)
        })
    }

    /// The places in the data whose addresses a function puts at the start of
    /// its object, in the order it does that.
    pub fn puts(self, function: usize) -> impl Iterator<Item = u64> {
        let own = self.with_object(function).iter();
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
    use crate::ground::Functions;
    use crate::reach::{Passed, Use};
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
    fn an_object_is_handed_on_where_the_other_takes_its_own() {
        let at = |base| Past::at(base).unwrap();
        let bases = [Base::Argument(0), Base::Argument(1)];
        let look = |acts: &[(Past, Act)], calls: &[u64]| {
            let calls = calls.iter().map(|callee| (*callee, Use::default()));
            Some(Look {
                fields: Fields::of(&bases, acts.to_vec()),
                passed: Passed {
                    calls: calls.collect(),
                    ..Passed::default()
                },
                ..Look::default()
            })
        };
        // The second gives an object, so its own comes after the place for that.
        let fills = [(at(0), Act::Write(8, false)), (at(0), Act::Give)];
        let first = |callee| (at(0), Act::Hand(callee, 0));
        let second = |callee| (at(0), Act::Hand(callee, 1));
        let looks = [
            look(&[first(0), second(1)], &[32, 48]),
            look(&fills, &[]),
            look(&[second(0), first(1)], &[32, 48]),
            look(&[], &[]),
        ];
        let mut ground = ground(b"");
        ground.functions = Functions::new(vec![16, 32, 40, 48]);
        let deeds = Deeds {
            ground: &ground,
            looks: &looks,
        };
        assert!(deeds.handed(0).next().is_none() && deeds.handed(2).eq([1, 3]));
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
