//! What is known at one point of a function: `State` of `analysis/vsa.py`.
//!
//! The four maps keep their keys in the order they were put in, as a Python
//! dictionary does. That order is part of the answer: the low part of a
//! wider place is the first such place in it.

use ouro_core::Opcode;
use std::rc::Rc;

use indexmap::IndexMap;
use ouro_sleigh::pcode::Varnode;
use rustc_hash::FxBuildHasher;

use crate::Stop;
use crate::value_set::ValueSet;

/// A map that keeps its keys in the order they were put in.
pub type Map<K, V> = IndexMap<K, V, FxBuildHasher>;

/// The space of a slot in the function's own stack frame. The Python names
/// it `"stack"`; no language has this many spaces.
pub const STACK: u32 = u32::MAX;

/// A test nested deeper than this is left to the Python, which follows one
/// about ten times as deep before it fails.
const DEEPEST: u32 = 100;

/// An address or an offset from the stack pointer that 64 bits do not hold.
pub(crate) const FAR: Stop = Stop("an address or an offset that 64 bits do not hold");
const TOO_DEEP: Stop = Stop("a test nested deeper than the twin follows");

/// A place: a register, a temporary, some bytes of memory, or a slot of the
/// stack frame when the space is [`STACK`].
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Key {
    /// The address space, or [`STACK`].
    pub space: u32,
    /// Where the place starts: an address, or an offset from the stack
    /// pointer the function was entered with, which has a sign.
    pub offset: i128,
    /// How many bytes it is.
    pub size: u32,
}

impl Key {
    /// The place a varnode names.
    #[must_use]
    pub fn of(varnode: &Varnode) -> Self {
        Self {
            space: varnode.space,
            offset: i128::from(varnode.offset),
            size: varnode.size,
        }
    }

    /// The slot of `size` bytes at `offset` from the entry stack pointer.
    ///
    /// # Errors
    ///
    /// When 64 bits do not hold the offset.
    pub fn slot(offset: i128, size: u32) -> Result<Self, Stop> {
        let offset = i128::from(i64::try_from(offset).map_err(|_| FAR)?);
        Ok(Self {
            space: STACK,
            offset,
            size,
        })
    }

    /// The `size` bytes of memory at `address`, in the space `ram`.
    ///
    /// # Errors
    ///
    /// When 64 bits do not hold the address.
    pub fn memory(ram: u32, address: u128, size: u32) -> Result<Self, Stop> {
        let offset = i128::from(u64::try_from(address).map_err(|_| FAR)?);
        Ok(Self {
            space: ram,
            offset,
            size,
        })
    }

    /// Whether the two places share a byte.
    fn overlaps(&self, other: &Self) -> bool {
        self.space == other.space
            && self.offset < other.offset + i128::from(other.size)
            && other.offset < self.offset + i128::from(self.size)
    }
}

/// A place known to hold another place's value plus a number.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Same {
    /// The other place.
    pub key: Key,
    /// How often the other place had been written when this was noted.
    pub version: u64,
    /// The number added to its value.
    pub add: i128,
}

/// A comparison of a place with a number.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Comparison {
    /// The comparison.
    pub opcode: Opcode,
    /// The place compared.
    pub key: Key,
    /// How often the place had been written when it was compared.
    pub version: u64,
    /// The number it was compared with, less what had been added to the place.
    pub number: i128,
    /// Whether the place stood first, as in `place < number`.
    pub subject_first: bool,
    /// Whether something had been added to the place.
    pub moved: bool,
}

/// What a truth value was computed from.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Test {
    /// How deep the test nests: one for a comparison.
    depth: u32,
    /// What it says.
    pub what: Tested,
}

/// The shapes of a [`Test`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Tested {
    /// A place compared with a number.
    Compared(Comparison),
    /// The opposite of a test.
    Not(Rc<Test>),
    /// Two tests that both hold.
    And(Rc<Test>, Rc<Test>),
    /// Two tests of which one holds.
    Or(Rc<Test>, Rc<Test>),
}

impl Test {
    /// A comparison of a place with a number.
    #[must_use]
    pub fn compared(comparison: Comparison) -> Rc<Self> {
        Rc::new(Self {
            depth: 1,
            what: Tested::Compared(comparison),
        })
    }

    /// The opposite of `inner`.
    ///
    /// # Errors
    ///
    /// When the test would nest deeper than the twin follows.
    pub fn not(inner: &Rc<Self>) -> Result<Rc<Self>, Stop> {
        Self::nested(inner.depth, Tested::Not(Rc::clone(inner)))
    }

    /// `first` and `second` together: both hold, or with `either` one does.
    ///
    /// # Errors
    ///
    /// When the test would nest deeper than the twin follows.
    pub fn pair(either: bool, first: &Rc<Self>, second: &Rc<Self>) -> Result<Rc<Self>, Stop> {
        let (one, other) = (Rc::clone(first), Rc::clone(second));
        let what = if either {
            Tested::Or(one, other)
        } else {
            Tested::And(one, other)
        };
        Self::nested(first.depth.max(second.depth), what)
    }

    fn nested(inside: u32, what: Tested) -> Result<Rc<Self>, Stop> {
        if inside >= DEEPEST {
            return Err(TOO_DEEP);
        }
        let depth = inside + 1;
        Ok(Rc::new(Self { depth, what }))
    }
}

/// What is known at one point of a function.
#[derive(Clone, Debug, Default)]
pub struct State {
    /// What each place can hold, where that is known.
    pub values: Map<Key, Rc<ValueSet>>,
    /// How often each place was written, so that a remembered fact can tell
    /// it is stale.
    pub versions: Map<Key, u64>,
    /// Places known to hold another place's value plus a number.
    pub same: Map<Key, Same>,
    /// Truth values, and what each was computed from.
    pub tests: Map<Key, Rc<Test>>,
}

impl State {
    /// How often `key` was written.
    #[must_use]
    pub fn version(&self, key: &Key) -> u64 {
        self.versions.get(key).copied().unwrap_or(0)
    }

    /// Whether the two states hold the same values. It is all the engine
    /// asks of two states: the Python's `State.__eq__`.
    #[must_use]
    pub fn same_values(&self, other: &Self) -> bool {
        self.values == other.values
    }

    /// Write `value` to `key`, or that nothing is known of it: `_set`.
    pub fn set(&mut self, key: Key, value: Option<Rc<ValueSet>>) {
        // A write spoils whatever overlaps it.
        self.values
            .retain(|other, _| *other == key || !other.overlaps(&key));
        *self.versions.entry(key).or_insert(0) += 1;
        self.same.shift_remove(&key);
        self.tests.shift_remove(&key);
        match value {
            Some(value) => self.values.insert(key, value),
            None => self.values.shift_remove(&key),
        };
    }

    /// Forget what memory holds, the stack frame apart.
    pub(crate) fn forget_memory(&mut self, ram: u32) {
        self.values.retain(|key, _| key.space != ram);
    }

    /// What holds whichever of two ways a point was reached: `_join`.
    ///
    /// # Errors
    ///
    /// When two sets of stack offsets are too many together to list.
    pub fn join(a: &Self, b: &Self) -> Result<Self, Stop> {
        let mut values = Map::with_capacity_and_hasher(a.values.len(), FxBuildHasher);
        for (key, one) in &a.values {
            if let Some(other) = b.values.get(key)
                && let Some(joined) = ValueSet::join(one, other)?
            {
                values.insert(*key, joined);
            }
        }
        // The larger count of each place, in the order of `a`'s places and
        // then `b`'s own.
        let mut versions = a.versions.clone();
        for (at, (key, count)) in b.versions.iter().enumerate() {
            // Most places stand where they stand in `a`, and need no looking up.
            let stands = versions
                .get_index(at)
                .is_some_and(|(known, _)| known == key);
            let known = if stands {
                &mut versions[at]
            } else {
                versions.entry(*key).or_insert(*count)
            };
            *known = (*known).max(*count);
        }
        let same = a
            .same
            .iter()
            .filter(|(key, fact)| b.same.get(*key) == Some(*fact))
            .map(|(key, fact)| (*key, *fact))
            .collect();
        let tests = a
            .tests
            .iter()
            .filter(|(key, fact)| b.tests.get(*key) == Some(*fact))
            .map(|(key, fact)| (*key, Rc::clone(fact)))
            .collect();
        Ok(Self {
            values,
            versions,
            same,
            tests,
        })
    }

    /// Give up anything still changing after many visits, so that the solve
    /// ends: `_widen`.
    #[must_use]
    pub fn widen(old: &Self, mut new: Self) -> Self {
        new.values
            .retain(|key, one| old.values.get(key) == Some(&*one));
        new
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::value_set::{Plain, Stack};

    const REGISTER: u32 = 4;

    fn place(offset: i128, size: u32) -> Key {
        Key {
            space: REGISTER,
            offset,
            size,
        }
    }

    fn plain(numbers: &[u128]) -> Rc<ValueSet> {
        let set = Plain::of(numbers.to_vec(), 64).expect("a set of these");
        Rc::new(ValueSet::Plain(set))
    }

    fn offset(number: i128) -> Rc<ValueSet> {
        Rc::new(ValueSet::Stack(Stack::one(number, 64)))
    }

    fn comparison(number: i128) -> Rc<Test> {
        Test::compared(Comparison {
            opcode: Opcode::IntLess,
            key: place(0, 8),
            version: 1,
            number,
            subject_first: true,
            moved: false,
        })
    }

    fn keys<V>(map: &Map<Key, V>) -> Vec<Key> {
        map.keys().copied().collect()
    }

    #[test]
    fn a_write_spoils_what_overlaps_it_and_only_that() {
        let mut state = State::default();
        for at in [0, 8, 16, 24] {
            state.set(place(at, 8), Some(plain(&[1])));
        }
        let elsewhere = Key {
            space: REGISTER + 1,
            offset: 12,
            size: 8,
        };
        state.set(elsewhere, Some(plain(&[2])));
        // Bytes 12 to 19 lie in the places at 8 and at 16.
        state.set(place(12, 8), Some(plain(&[3])));
        let left = [place(0, 8), place(24, 8), elsewhere, place(12, 8)];
        assert_eq!(keys(&state.values), left);
        // A place that ends where the write starts, or starts where it
        // ends, is not touched.
        state.set(place(8, 4), Some(plain(&[4])));
        state.set(place(20, 4), Some(plain(&[5])));
        assert_eq!(state.values.len(), 6);
    }

    #[test]
    fn a_write_keeps_the_place_where_it_stood_and_counts_itself() {
        let mut state = State::default();
        state.set(place(0, 8), Some(plain(&[1])));
        state.set(place(8, 8), Some(plain(&[2])));
        state.set(place(0, 8), Some(plain(&[3])));
        assert_eq!(keys(&state.values), [place(0, 8), place(8, 8)]);
        assert_eq!(state.values[&place(0, 8)], plain(&[3]));
        assert_eq!(
            (state.version(&place(0, 8)), state.version(&place(8, 8))),
            (2, 1)
        );
        assert_eq!(state.version(&place(16, 8)), 0);
    }

    #[test]
    fn a_write_of_nothing_known_forgets_the_place_and_what_was_noted_of_it() {
        let mut state = State::default();
        let (written, other) = (place(0, 8), place(8, 8));
        for key in [written, other] {
            state.set(key, Some(plain(&[1])));
            let fact = Same {
                key: place(16, 8),
                version: 0,
                add: 0,
            };
            state.same.insert(key, fact);
            state.tests.insert(key, comparison(5));
        }
        state.set(written, None);
        assert_eq!(keys(&state.values), [other]);
        assert_eq!(keys(&state.same), [other]);
        assert_eq!(keys(&state.tests), [other]);
        assert_eq!(state.version(&written), 2);
    }

    #[test]
    fn slots_and_memory_take_what_64_bits_hold() {
        let slot = Key::slot(-8, 4).expect("a slot");
        assert_eq!((slot.space, slot.offset, slot.size), (STACK, -8, 4));
        assert_eq!(Key::slot(i128::from(i64::MAX) + 1, 4), Err(FAR));
        assert_eq!(Key::slot(i128::from(i64::MIN) - 1, 4), Err(FAR));
        let cell = Key::memory(3, 0x1000, 8).expect("a cell");
        assert_eq!((cell.space, cell.offset, cell.size), (3, 0x1000, 8));
        assert!(Key::memory(3, u128::from(u64::MAX), 8).is_ok());
        assert_eq!(Key::memory(3, u128::from(u64::MAX) + 1, 8), Err(FAR));
    }

    #[test]
    fn a_join_keeps_what_both_ways_know() {
        let (shared, mine, theirs) = (place(0, 8), place(8, 8), place(16, 8));
        let mut a = State::default();
        let mut b = State::default();
        a.set(mine, Some(plain(&[1])));
        a.set(shared, Some(plain(&[1])));
        b.set(shared, Some(plain(&[2])));
        b.set(theirs, Some(plain(&[2])));
        let joined = State::join(&a, &b).expect("no stop");
        assert_eq!(keys(&joined.values), [shared]);
        assert_eq!(joined.values[&shared], plain(&[1, 2]));
        // Sets of two kinds do not join, and the place is then not known.
        b.set(shared, Some(offset(0)));
        assert!(State::join(&a, &b).expect("no stop").values.is_empty());
    }

    #[test]
    fn a_join_counts_each_place_as_often_as_the_way_that_wrote_it_most() {
        let (first, second, third) = (place(0, 8), place(8, 8), place(16, 8));
        let mut a = State::default();
        let mut b = State::default();
        a.set(first, None);
        a.set(second, None);
        a.set(second, None);
        b.set(third, None);
        b.set(second, None);
        b.set(first, None);
        b.set(first, None);
        b.set(first, None);
        let joined = State::join(&a, &b).expect("no stop");
        let counted: Vec<(Key, u64)> = joined.versions.into_iter().collect();
        assert_eq!(counted, [(first, 3), (second, 2), (third, 1)]);
    }

    #[test]
    fn a_join_keeps_the_facts_both_ways_noted_alike() {
        let (alike, unlike, lone) = (place(0, 8), place(8, 8), place(16, 8));
        let fact = |add| Same {
            key: place(24, 8),
            version: 1,
            add,
        };
        let mut a = State::default();
        let mut b = State::default();
        for key in [alike, unlike, lone] {
            a.same.insert(key, fact(0));
            a.tests.insert(key, comparison(5));
        }
        b.same.insert(alike, fact(0));
        b.same.insert(unlike, fact(8));
        b.tests.insert(alike, comparison(5));
        b.tests.insert(unlike, comparison(6));
        let joined = State::join(&a, &b).expect("no stop");
        assert_eq!(keys(&joined.same), [alike]);
        assert_eq!(keys(&joined.tests), [alike]);
    }

    #[test]
    fn widening_gives_up_what_changed_and_keeps_the_rest_of_the_new_state() {
        let (steady, moving, fresh) = (place(0, 8), place(8, 8), place(16, 8));
        let mut old = State::default();
        old.set(steady, Some(plain(&[1])));
        old.set(moving, Some(plain(&[1])));
        let mut new = State::default();
        new.set(fresh, Some(plain(&[1])));
        new.set(moving, Some(plain(&[1, 2])));
        new.set(steady, Some(plain(&[1])));
        new.tests.insert(fresh, comparison(5));
        let widened = State::widen(&old, new.clone());
        assert_eq!(keys(&widened.values), [steady]);
        assert_eq!(widened.versions, new.versions);
        assert_eq!(keys(&widened.tests), [fresh]);
        assert!(!widened.same_values(&old));
        assert!(!new.same_values(&old));
    }

    #[test]
    fn two_states_are_the_same_when_their_values_are_in_any_order() {
        let mut a = State::default();
        let mut b = State::default();
        a.set(place(0, 8), Some(plain(&[1])));
        a.set(place(8, 8), Some(plain(&[2])));
        b.set(place(8, 8), Some(plain(&[2])));
        b.set(place(8, 8), Some(plain(&[2])));
        b.set(place(0, 8), Some(plain(&[1])));
        b.tests.insert(place(0, 8), comparison(5));
        assert!(a.same_values(&b));
        b.set(place(0, 8), Some(plain(&[3])));
        assert!(!a.same_values(&b));
    }

    #[test]
    fn a_test_nests_only_so_deep() {
        let mut test = comparison(5);
        for _ in 1..DEEPEST {
            test = Test::not(&test).expect("not too deep yet");
        }
        assert_eq!(Test::not(&test), Err(TOO_DEEP));
        assert_eq!(Test::pair(false, &comparison(5), &test), Err(TOO_DEEP));
        assert_eq!(Test::pair(true, &test, &comparison(5)), Err(TOO_DEEP));
        let both = Test::pair(false, &comparison(5), &comparison(6)).expect("two deep");
        assert!(matches!(both.what, Tested::And(..)));
        let either = Test::pair(true, &comparison(5), &comparison(6)).expect("two deep");
        assert!(matches!(either.what, Tested::Or(..)));
    }
}
