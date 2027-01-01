//! What a function does with addresses.

use std::num::NonZeroU64;

/// What the addresses in a function are counted from.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub(crate) enum Base {
    /// A place on the stack, by how far it is from where the stack pointer is
    /// when the function is called.
    Stack(i32),
    /// An argument, by its place among those in registers.
    Argument(u8),
    /// What a function gives, by its place among those that are called, and
    /// where the call is.
    Given(u32, u64),
    /// What is kept at an address.
    Kept(Past),
    /// A place in the data of the program.
    Fixed(u64),
}

/// An address: how many bytes it is past a base, which has a number.
///
/// Both are kept as one number, as two of them are compared very often. Its
/// upper half is the number of the base and one, its lower half how far it is
/// past the lowest `i32`.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub(crate) struct Past(NonZeroU64);

/// The bit that puts the lowest `i32` first among numbers without a sign.
const SIGN: u32 = 1 << 31;

/// What is done with an address.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub(crate) enum Act {
    /// So many bytes are read there, and whether they come to a register for
    /// numbers with a fraction.
    Read(u8, bool),
    Write(u8, bool),
    /// A function gets it: which of those that are called, and as which
    /// argument.
    Hand(u32, u8),
    /// Another address is put there, and how many things were done before that.
    Keep(u16, Past),
    /// The function gives it back.
    Give,
}

/// What a function does with addresses.
#[derive(Default, Debug)]
pub(crate) struct Fields {
    /// What they are counted from.
    pub bases: Vec<Base>,
    /// Each thing that is done with one, once and in order.
    pub acts: Vec<(Past, Act)>,
}

impl Past {
    /// The address of a base itself. None when there are more bases than
    /// anybody should want to know of.
    pub fn at(base: usize) -> Option<Self> {
        let base = u16::try_from(base).ok()?;
        Self::new(base.into(), 0)
    }

    fn new(base: u64, more: i32) -> Option<Self> {
        let more = more.cast_unsigned() ^ SIGN;
        NonZeroU64::new((base + 1) << 32 | u64::from(more)).map(Self)
    }

    /// Where its base is among the bases.
    pub const fn base(self) -> usize {
        (self.0.get() >> 32) as usize - 1
    }

    /// How many bytes it is past its base.
    pub const fn more(self) -> i32 {
        (self.0.get() as u32 ^ SIGN).cast_signed()
    }

    /// The address so many bytes further on.
    pub fn and(self, more: i64) -> Option<Self> {
        let more = i64::from(self.more()).checked_add(more)?;
        Self::new(self.base() as u64, i32::try_from(more).ok()?)
    }

    /// The same place past a base with another number.
    fn past(self, base: u16) -> Self {
        Self::new(base.into(), self.more()).unwrap_or(self)
    }
}

impl Fields {
    /// Which argument points at the object whose method this is, if it is one.
    /// That is the first, or the second where the first is only the place for
    /// what the function gives.
    pub fn object(&self) -> u8 {
        self.gets_place().into()
    }

    /// Whether the first argument is where an object goes that the function
    /// gives. It gives back that address and no other. It puts something at the
    /// start of it, or has others do so, and reads nothing that was there
    /// before.
    fn gets_place(&self) -> bool {
        let mut given = self.acts.iter().filter(|done| done.1 == Act::Give);
        let (Some((place, _)), None) = (given.next(), given.next()) else {
            return false;
        };
        let own = self.on(Base::Argument(0));
        let fills = |act: &Act| matches!(act, Act::Write(..) | Act::Hand(..));
        place.more() == 0
            && own.iter().any(|(at, act)| at == place && fills(act))
            && !own.iter().any(|done| is_old(*done, own))
    }

    /// What is done with the addresses that are counted from a base, those
    /// before it first.
    pub fn on(&self, base: Base) -> &[(Past, Act)] {
        let Some(number) = self.bases.iter().position(|one| *one == base) else {
            return &[];
        };
        let start = self.acts.partition_point(|act| act.0.base() < number);
        let count = self.acts[start..].partition_point(|act| act.0.base() == number);
        &self.acts[start..start + count]
    }

    /// These things, each once and in order, with the bases that they have to
    /// do with and no others.
    pub fn of(bases: &[Base], mut acts: Vec<(Past, Act)>) -> Self {
        acts.sort_unstable();
        acts.dedup();
        let new = renumbered(bases, &acts);
        let renumber = |at: Past| at.past(new[at.base()].unwrap_or(0));
        for (at, act) in &mut acts {
            *at = renumber(*at);
            if let Act::Keep(_, what) = act {
                *what = renumber(*what);
            }
        }
        let used = bases.iter().zip(&new).filter(|(_, new)| new.is_some());
        Self {
            bases: used
                .map(|(base, _)| match base {
                    Base::Kept(at) => Base::Kept(renumber(*at)),
                    other => *other,
                })
                .collect(),
            acts: acts.into_boxed_slice().into_vec(),
        }
    }
}

/// Whether a function reads something through an address that was there before
/// it was called. What it does with such addresses says so: neither it nor
/// another that it gave one to can have put it there.
fn is_old((at, act): (Past, Act), own: &[(Past, Act)]) -> bool {
    let Act::Read(size, _) = act else {
        return false;
    };
    let end = |at: Past, size: u8| at.more().saturating_add(size.into());
    !own.iter().any(|(put, act)| match act {
        Act::Write(wide, _) => put.more() < end(at, size) && at.more() < end(*put, *wide),
        Act::Hand(..) => *put <= at,
        _ => false,
    })
}

/// The new number of each base that something is done with. None for the
/// others.
fn renumbered(bases: &[Base], acts: &[(Past, Act)]) -> Vec<Option<u16>> {
    let mut new = vec![None; bases.len()];
    for (at, act) in acts {
        new[at.base()] = Some(0);
        if let Act::Keep(_, what) = act {
            new[what.base()] = Some(0);
        }
    }
    // What a base is kept at comes before it.
    for (base, kept) in bases.iter().enumerate().rev() {
        if let (Base::Kept(at), Some(_)) = (kept, new[base]) {
            new[at.base()] = Some(0);
        }
    }
    for (number, one) in new.iter_mut().flatten().enumerate() {
        *one = number as u16;
    }
    new
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn who_gives_back_what_it_filled_gets_its_object_second() {
        let at = |more| Past::at(0).unwrap().and(more).unwrap();
        let object = |acts: &[(Past, Act)]| {
            let bases = [Base::Argument(0), Base::Argument(1)];
            Fields::of(&bases, acts.to_vec()).object()
        };
        let (write, hand) = (Act::Write(8, false), Act::Hand(0, 0));
        let (read, give) = (Act::Read(4, false), (at(0), Act::Give));
        assert_eq!(object(&[(at(0), write), give]), 1);
        assert_eq!(object(&[(at(0), hand), give]), 1);
        assert_eq!(object(&[(at(0), write)]), 0, "it gives nothing");
        assert_eq!(object(&[(at(8), write), (at(8), Act::Give)]), 0);
        // Its start, where the address of a table would be, was there before.
        assert_eq!(object(&[(at(8), write), give]), 0);
        assert_eq!(object(&[(at(0), write), (at(8), read), give]), 0);
        // It reads what it put there, or the other did.
        assert_eq!(object(&[(at(0), write), (at(4), read), give]), 1);
        assert_eq!(object(&[(at(0), hand), (at(8), read), give]), 1);
        let other = (Past::at(1).unwrap(), Act::Give);
        assert_eq!(object(&[(at(0), write), give, other]), 0);
        let second = Fields::of(&[Base::Argument(1)], vec![(at(0), write), give]);
        assert_eq!(second.object(), 0);
    }
}
