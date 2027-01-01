//! What the numbers in one function are the addresses of.
//!
//! A number is an address because the function's code makes it as one, or
//! reads or writes through it. Any other is a number like the next, even
//! where the program happens to have something there. An address of data is
//! counted from the start of the object it is in, as [`Objects`] has them.

use std::cell::RefCell;
use std::ops::{Range, RangeInclusive};

use rustc_hash::FxHashMap;

use crate::attribute::Name;
use crate::kinds::High;
use crate::known::{Context, Known};
use crate::objects::{Counted, NEAR, Object, Objects, PAGE, part};

/// From here on a number that lies in an object the function makes an address
/// in is one as well. Below it, where only the programs of small machines
/// lie, it may be a count of something.
pub(crate) const SURELY_PLACED: u64 = 1 << 16;
/// How many bytes into an object nothing but reading or writing there makes a
/// number an address: `33333331` is in a long enough array.
const FAR_IN: u64 = 1 << 20;
/// How far from all that is there a number may lie and still be about it: what
/// is read at the number, or an index that is added to it, may lead there.
const AROUND: u64 = 1 << 16;
/// A name with more bytes is kept once for a function, and not once for each
/// use: code may ask for it again with every few bytes.
const LONG_NAME: usize = 256;

/// What is done with a number, which says how sure it is to be an address.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Role {
    /// It is read or written through, or counted from: it is an address.
    Address,
    /// It is handed on. It may be any number, and the address of a text.
    Value,
    /// It is handed on where only a text can be.
    Text,
}

/// An index that is added to an address.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) struct Index {
    /// How many bytes further each step of it goes.
    pub step: u64,
    /// Whether it is a character.
    pub is_letter: bool,
}

/// What the addresses in one function are addresses of.
pub(crate) struct Addresses<'a> {
    pub known: &'a dyn Known,
    pub objects: &'a Objects<'a>,
    /// The pages an instruction makes the address of, for another to add to.
    pages: &'a [u64],
    /// The addresses of data the function's instructions make or reach.
    made: Vec<u64>,
    /// Those of them that are in the function no more, but as part of some
    /// other number.
    merged: Vec<u64>,
    /// From the first address of the program's memory and of those made to the
    /// last, and [`AROUND`] further on both sides.
    near: RangeInclusive<u64>,
    /// The long names that were asked for, by what has them.
    long_names: RefCell<FxHashMap<u64, Name>>,
}

/// From the first of some addresses to the last, and [`AROUND`] further on both
/// sides.
fn around(addresses: impl Iterator<Item = u64> + Clone) -> RangeInclusive<u64> {
    let first = addresses.clone().min().unwrap_or(0);
    let last = addresses.max().unwrap_or(0);
    first.saturating_sub(AROUND)..=last.saturating_add(AROUND)
}

/// Whether a number that an instruction has written in itself, as it has any
/// other, may only happen to be an address. A program that can be put
/// anywhere works its addresses out from where it is.
fn is_just_a_number(objects: &Objects<'_>, address: u64) -> bool {
    let whole = objects.object_at(address);
    objects.facts.moves || whole.is_some_and(|whole| address - whole.address >= FAR_IN)
}

impl<'a> Addresses<'a> {
    /// Those of the function at hand.
    pub(crate) fn of(context: &Context<'a>) -> Self {
        let objects = context.known.objects();
        let referred = context.known.referred_by(context.entry);
        let data = referred.data.iter().copied();
        let made = data
            .filter(|(address, is_written)| !is_written || !is_just_a_number(objects, *address));
        let mut made: Vec<_> = made.map(|(address, _)| address).collect();
        made.sort_unstable();
        made.dedup();
        let segments = objects.facts.segments;
        let memory = [
            segments.first().map(|first| first.start),
            segments.last().map(|last| last.stop),
        ];
        let ends = [made.first().copied(), made.last().copied()];
        let ends = memory.into_iter().chain(ends).flatten();
        Self {
            known: context.known,
            objects,
            pages: referred.pages,
            near: around(ends.chain(referred.pages.iter().copied())),
            made,
            merged: Vec::new(),
            long_names: RefCell::default(),
        }
    }

    /// Whether a number lies near the program's memory, or near an address the
    /// function's code makes. Any other is the address of nothing.
    pub(crate) fn is_near(&self, number: u64) -> bool {
        self.near.contains(&number)
    }

    /// Whether an index may be counted from a number: that is near, or so far
    /// before what is as a character leads, which has 8 bits.
    pub(crate) fn may_lead_from(&self, number: u64, step: u64) -> bool {
        number <= *self.near.end() && number.saturating_add(step << 8) >= *self.near.start()
    }

    /// Note which numbers the function has as constants: an address made that
    /// is none of them is part of some other number.
    pub(crate) fn note_constants(&mut self, constants: impl Iterator<Item = u64>) {
        let mut merged = self.made.clone();
        let mut held: Vec<_> = constants
            .filter(|one| merged.binary_search(one).is_ok())
            .collect();
        held.sort_unstable();
        merged.retain(|one| held.binary_search(one).is_err());
        self.merged = merged;
    }

    /// Whether a number is an address because the function's code makes it as
    /// one. The end of the program's memory is no reference: there is nothing
    /// there to refer to.
    pub(crate) fn is_made(&self, address: u64) -> bool {
        self.is_near(address)
            && (self.made.binary_search(&address).is_ok()
                || self.pages.contains(&(address & !PAGE))
                || (self.objects.facts.segment_at(address).is_none()
                    && self.objects.ended_at(address).is_some()))
    }

    /// Whether a number lies in an object after an address the function's code
    /// makes in it: `a[i].x` adds up the index, `a` and how far `x` is into an
    /// element.
    pub(crate) fn is_moved(&self, address: u64) -> bool {
        let Some(whole) = self.objects.object_at(address) else {
            return false;
        };
        !part(&self.made, whole.address..address, |one| *one).is_empty()
    }

    /// The address the code makes that a number was worked out from: `p + 4 -
    /// a` is held as `p` less what lies before `a`. So of two that are as near,
    /// it is the later one.
    pub(crate) fn nearest(&self, address: u64) -> Option<u64> {
        if !self.is_near(address) {
            return None;
        }
        let near = address.saturating_sub(NEAR)..address.saturating_add(NEAR + 1);
        let merged = part(&self.merged, near.clone(), |one| *one).iter().rev();
        let nearest = merged.min_by_key(|one| one.abs_diff(address)).copied();
        nearest.or_else(|| self.nearest_used(address, &near))
    }

    /// The same among those the code uses by themselves as well: one near the
    /// number, or in the object it lies in.
    fn nearest_used(&self, address: u64, near: &Range<u64>) -> Option<u64> {
        if address < SURELY_PLACED {
            return None;
        }
        let whole = self.objects.object_at(address);
        let (start, stop) = whole.map_or((address, address), |one| (one.address, one.stop()));
        let around = start.min(near.start)..stop.max(near.end);
        let used = part(&self.made, around, |one| *one).iter().copied();
        let used = used.rev().filter(|one| {
            let home = self.objects.object_at(*one);
            home.is_some() && (home == whole || near.contains(one))
        });
        used.min_by_key(|one| one.abs_diff(address))
    }

    /// The object that begins right after an address, where that is one of it:
    /// see [`Objects::counted_from`].
    pub(crate) fn counted_from(&self, address: u64, index: Index) -> Option<Object> {
        self.objects.counted_from(&Counted {
            address,
            step: index.step,
            by_letter: index.is_letter,
            made: &self.made,
            merged: &self.merged,
        })
    }

    /// Whether a number may be the address of something in an object, or
    /// beside it. A program that can be put anywhere works each address out
    /// from one it makes. Where it makes none about there, the number is how
    /// far into something large a field is.
    pub(crate) fn may_be_of(&self, whole: Object, address: u64) -> bool {
        let start = address.min(whole.address).saturating_sub(NEAR);
        let stop = address.max(whole.stop()).saturating_add(NEAR);
        !self.objects.facts.moves || !part(&self.made, start..stop, |one| *one).is_empty()
    }

    /// The best name for an address: a function's, or else a symbol's.
    pub(crate) fn name_at(&self, address: u64) -> Option<&'a str> {
        let name = self.known.function_at(address);
        name.or_else(|| self.objects.facts.name_at(address))
            // A marker the assembler left names nothing.
            .filter(|name| !name.starts_with('$'))
    }

    /// The name of a number, where it is an address in the program. One that
    /// is not known to be an address is taken for one only where it is read or
    /// written through.
    pub(crate) fn symbol(&self, address: u64, role: Role) -> Option<High> {
        let is_inside = self.is_near(address)
            && (self.objects.facts.segment_at(address).is_some()
                || self.objects.ended_at(address).is_some());
        if !is_inside {
            return None;
        }
        if let Some(text) = self.text(address, role) {
            return Some(self.named(address, "s", Some(text)));
        }
        let is_known = role == Role::Address || self.is_an_address(address);
        let whole = self
            .beside(address)
            .or_else(|| self.objects.object_at(address));
        is_known.then(
            || match whole.filter(|_| self.known.function_at(address).is_none()) {
                Some(whole) => self.part(whole, address),
                None => self.named(address, "DAT", None),
            },
        )
    }

    /// Whether a number that is handed on is an address.
    fn is_an_address(&self, address: u64) -> bool {
        self.name_at(address).is_some()
            || self.is_made(address)
            // `"text" + 1` may be worked out before it is handed over.
            || (address >= SURELY_PLACED && self.is_moved(address))
    }

    /// What an address is called, or what it is and where.
    fn called(&self, address: u64, kind: &str) -> Name {
        match self.name_at(address) {
            Some("") => format!("FUN_{address:08x}").into(),
            Some(name) if name.len() > LONG_NAME => {
                let mut kept = self.long_names.borrow_mut();
                kept.entry(address).or_insert_with(|| name.into()).clone()
            }
            Some(name) => name.into(),
            None => format!("{kind}_{address:08x}").into(),
        }
    }

    fn named(&self, address: u64, kind: &str, text: Option<String>) -> High {
        High::Symbol {
            address,
            symbol: self.called(address, kind),
            text: text.map(Name::from),
            offset: None,
            size: None,
        }
    }

    /// What is said of an address in an object, or beside it.
    pub(crate) fn part(&self, whole: Object, address: u64) -> High {
        High::Symbol {
            address,
            symbol: self.called(whole.address, "DAT"),
            text: None,
            offset: Some(address.wrapping_sub(whole.address) as i64),
            size: Some(whole.size as i64),
        }
    }

    /// The object that ends right at an address which is in none, or begins
    /// right after it: `line + 80` or `line - 1`. Memory that is only read may
    /// hold a constant there that nothing names. What the code itself reads or
    /// writes there is an object of its own.
    fn beside(&self, address: u64) -> Option<Object> {
        if !self.is_made(address) || self.objects.facts.is_reached(address) {
            return None;
        }
        self.objects.ended_at(address).or_else(|| {
            let segment = self.objects.facts.segment_at(address);
            let whole = self.objects.object_at(address);
            let is_free = segment.is_some_and(|segment| segment.is_writable)
                && whole.is_none_or(|whole| self.name_at(whole.address).is_none());
            let index = Index {
                step: 1,
                is_letter: false,
            };
            is_free.then(|| self.counted_from(address, index))?
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::objects::{Facts, Reference, Segment};
    use crate::testing::x86;
    use crate::told::{
        COUNTS, ENTRY, FACTS, LIMIT, SMALL, TABLE, Told, WRITABLE, laid_out, program, symbol,
    };

    fn of<T>(known: &Told<'_>, ask: impl FnOnce(Addresses<'_>) -> T) -> T {
        ask(Addresses::of(&Context {
            known,
            conventions: &x86(),
            entry: ENTRY,
        }))
    }

    /// What a number is called, and how far it is into that.
    fn called(known: &Told<'_>, address: u64, role: Role) -> Option<(String, Option<i64>)> {
        let found = of(known, |addresses| addresses.symbol(address, role))?;
        let High::Symbol { symbol, offset, .. } = found else {
            panic!("it is a name");
        };
        Some((symbol.to_string(), offset))
    }

    #[test]
    fn a_number_is_an_address_where_the_code_makes_it_one() {
        let known = program(&[TABLE + 8]);
        let table = |offset| Some(("table".to_owned(), Some(offset)));
        assert_eq!(called(&known, TABLE + 8, Role::Value), table(8));
        assert_eq!(called(&known, TABLE + 4, Role::Value), None);
        assert_eq!(called(&known, TABLE + 4, Role::Address), table(4));
        // A name says so too, and an address before it in the same object.
        assert_eq!(called(&known, TABLE, Role::Value), table(0));
        assert_eq!(called(&known, TABLE + 12, Role::Value), table(12));
        assert_eq!(called(&known, 12, Role::Address), None);
        // That one was worked out from the other, and nothing from itself.
        let is_moved = |address| of(&known, |one| one.is_moved(address));
        assert_eq!([TABLE + 8, TABLE + 12].map(is_moved), [false, true]);
    }

    #[test]
    fn a_long_name_is_kept_once() {
        let name = "a".repeat(LONG_NAME + 1);
        let symbols = &[symbol(TABLE, 16, &name)];
        let known = laid_out(Facts { symbols, ..FACTS }, &[]);
        of(&known, |addresses| {
            let both = [TABLE, TABLE + 8].map(|at| addresses.symbol(at, Role::Address));
            let [
                Some(High::Symbol { symbol: one, .. }),
                Some(High::Symbol { symbol: other, .. }),
            ] = both
            else {
                panic!("they have names");
            };
            assert_eq!(*one, *name);
            assert!(Name::ptr_eq(&one, &other));
        });
    }

    #[test]
    fn an_address_may_be_made_in_two_steps() {
        let mut known = program(&[]);
        assert_eq!(called(&known, TABLE + 4, Role::Value), None);
        known.pages = vec![COUNTS, 0x4000_0000];
        let table = Some(("table".to_owned(), Some(4)));
        assert_eq!(called(&known, TABLE + 4, Role::Value), table);
        // The program has no memory at the other page.
        assert!(of(&known, |one| one.is_made(0x4000_0010)));
    }

    #[test]
    fn a_small_number_may_be_a_count_of_something() {
        let known = laid_out(SMALL, &[0x1000]);
        let table = Some(("table".to_owned(), Some(0)));
        assert_eq!(called(&known, 0x1000, Role::Value), table);
        assert_eq!(called(&known, 0x1008, Role::Value), None);
        assert_eq!(of(&known, |one| one.nearest(0x1008)), None);
    }

    #[test]
    fn a_number_in_an_instruction_may_be_any_other() {
        const FAR: u64 = TABLE + (1 << 20);
        const LONG: Facts<'_> = Facts {
            segments: &[Segment {
                stop: FAR + 0x1000,
                ..WRITABLE
            }],
            symbols: &[symbol(TABLE, 0x10_0008, "long")],
            ..FACTS
        };
        let written = |moves| Told {
            objects: Objects::new(Facts { moves, ..FACTS }),
            data: vec![(TABLE, false), (COUNTS, true)],
            ..Told::default()
        };
        assert_eq!(of(&written(false), |one| one.made), [COUNTS, TABLE]);
        assert_eq!(of(&written(true), |one| one.made), [TABLE]);
        // One far into a long array may only happen to lie there.
        let mut known = laid_out(LONG, &[]);
        known.data = vec![(12, true), (FAR - 1, true), (FAR, true)];
        assert_eq!(of(&known, |one| one.made), [12, FAR - 1]);
    }

    #[test]
    fn the_nearest_address_is_the_later_of_two() {
        let known = program(&[COUNTS + 4, COUNTS + 12, TABLE]);
        let nearest = |address| of(&known, |one| one.nearest(address));
        assert_eq!(nearest(COUNTS + 8), Some(COUNTS + 12));
        assert_eq!(nearest(COUNTS + 7), Some(COUNTS + 4));
        assert_eq!(nearest(TABLE + 64 + 1), None);
        // One that is only a part of some other number comes first.
        let merged = of(&known, |mut one| {
            one.note_constants([COUNTS + 4, TABLE].into_iter());
            one.nearest(COUNTS + 5)
        });
        assert_eq!(merged, Some(COUNTS + 12));
    }

    #[test]
    fn what_is_64_bytes_away_is_near() {
        let known = program(&[TABLE, 0x20_0000]);
        let nearest = |address| of(&known, |one| one.nearest(address));
        let table = Some(TABLE);
        assert_eq!([TABLE - 64, TABLE + 64].map(nearest), [table, table]);
        assert_eq!([TABLE - 65, TABLE + 65].map(nearest), [None, None]);
        // The program has nothing at the other one.
        assert_eq!(nearest(0x20_0004), None);
        // In one object no address is far from another.
        let known = program(&[TABLE + 64]);
        let nearest = of(&known, |one| one.nearest(TABLE + 640));
        assert_eq!(nearest, Some(TABLE + 64));
    }

    #[test]
    fn a_function_among_the_data_has_its_own_name() {
        let mut known = program(&[]);
        known.functions = vec![(TABLE, ""), (TABLE + 8, "f"), (LIMIT, "$x")];
        let named = |name: &str| Some((name.to_owned(), None));
        assert_eq!(called(&known, TABLE + 8, Role::Address), named("f"));
        let nameless = called(&known, TABLE, Role::Value);
        assert_eq!(nameless, named(&format!("FUN_{TABLE:08x}")));
        // That is a mark the assembler left.
        let limit = called(&known, LIMIT, Role::Address);
        assert_eq!(limit, named(&format!("DAT_{LIMIT:08x}")));
    }

    #[test]
    fn what_ends_at_an_address_is_beside_it() {
        const LAST: Facts<'_> = Facts {
            symbols: &[symbol(COUNTS + 0xFC0, 64, "last")],
            ..FACTS
        };
        let end = TABLE + 64;
        let table = Some(("table".to_owned(), Some(64)));
        assert_eq!(called(&program(&[end]), end, Role::Value), table);
        let nameless = Some((format!("DAT_{end:08x}"), Some(0)));
        assert_eq!(called(&program(&[]), end, Role::Address), nameless);
        // Something begins there.
        let limit = Some(("limit".to_owned(), Some(0)));
        assert_eq!(called(&program(&[LIMIT]), LIMIT, Role::Value), limit);
        // Where the memory ends there is nothing else to refer to.
        let last = Some(("last".to_owned(), Some(64)));
        let known = laid_out(LAST, &[]);
        assert_eq!(called(&known, COUNTS + 0x1000, Role::Value), last);
    }

    #[test]
    fn what_begins_right_after_an_address_is_beside_it() {
        const FIXED: Facts<'_> = Facts {
            segments: &[Segment {
                is_writable: false,
                ..WRITABLE
            }],
            ..FACTS
        };
        const READ: Facts<'_> = Facts {
            references: &[Reference {
                address: TABLE - 8,
                is_taken: false,
                is_reached: true,
                written: 0,
            }],
            ..FACTS
        };
        let before = |facts, address| called(&laid_out(facts, &[address]), address, Role::Value);
        let part = |name: &str, offset| Some((name.to_owned(), Some(offset)));
        assert_eq!(before(FACTS, TABLE - 1), part("table", -1));
        // Something with a name is there.
        assert_eq!(before(FACTS, LIMIT - 1), part("counts", 39));
        // It may be a constant that has none.
        assert_eq!(before(FIXED, TABLE - 1), part("DAT_0010402c", 19));
        // Something is there, as the code reads it.
        assert_eq!(before(READ, TABLE - 8), part("DAT_00104038", 0));
    }
}
