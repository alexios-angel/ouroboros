//! What was learned of instructions, found again by their first bytes.

use std::iter;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicU64, Ordering};

use crate::evidence::{Bits, Mark};

/// How many places there are for what is kept: a power of two, and as many as 16 bits tell.
const PLACES: usize = 1 << 16;

/// How many of the places one thing may be in.
const TRIES: usize = 8;

/// How many different masks the marks may have, in words of 64.
const MASK_WORDS: usize = 4;

/// How many values the first two bytes of an instruction may have.
const BEGINNINGS: usize = 1 << 16;

/// Where a thing is kept with its mark.
type Place<T> = OnceLock<Box<(Mark, T)>>;

/// Things that hold for all instructions with a mark.
///
/// Any number of threads may share it. Nothing in it is changed or taken out, so
/// none of them waits for another.
pub(super) struct Table<T> {
    /// Each thing is in one of the places that its bits lead to.
    places: Box<[Place<T>]>,
    /// The masks of the marks.
    masks: Box<[OnceLock<u128>]>,
    /// For each value of the first two bytes, which of the masks there are marks of: a
    /// bit for each. So only a few are tried.
    guide: Box<[[AtomicU64; MASK_WORDS]]>,
}

/// The places that some bits of an instruction lead to.
fn places_of(bits: u128) -> impl Iterator<Item = usize> {
    let folded = bits as u64 ^ ((bits >> 64) as u64).rotate_left(32);
    // Only the top bits of a product depend on all bits of the number.
    let mixed = folded.wrapping_mul(0x9E37_79B9_7F4A_7C15) >> (64 - PLACES.ilog2());
    (0..TRIES).map(move |step| (mixed as usize + step) % PLACES)
}

/// The first two bytes.
fn beginning(first: u128) -> usize {
    (first >> 112) as usize
}

/// The first two bytes of all instructions that have some bits.
fn beginnings(has: Bits) -> impl Iterator<Item = usize> {
    let free = beginning(!has.mask);
    let left = iter::successors(Some(free), move |left| {
        (*left != 0).then(|| (left - 1) & free)
    });
    left.map(move |left| beginning(has.value) | left)
}

/// The places of the ones among the bits of a number.
fn ones(bits: u64) -> impl Iterator<Item = usize> {
    let rest = iter::successors(Some(bits), |bits| Some(bits & bits.wrapping_sub(1)));
    rest.take_while(|bits| *bits != 0)
        .map(|bits| bits.trailing_zeros() as usize)
}

impl<T> Table<T> {
    pub fn new() -> Self {
        Self {
            places: iter::repeat_with(OnceLock::new).take(PLACES).collect(),
            masks: iter::repeat_with(OnceLock::new)
                .take(64 * MASK_WORDS)
                .collect(),
            guide: iter::repeat_with(Default::default)
                .take(BEGINNINGS)
                .collect(),
        }
    }

    /// How many bytes of memory the table takes with nothing in it.
    pub fn bytes(&self) -> usize {
        size_of_val(&*self.places) + size_of_val(&*self.masks) + size_of_val(&*self.guide)
    }

    /// What holds for the instruction with these first bytes, and the place of that, if it was
    /// learned.
    pub fn find(&self, first: u128) -> Option<(u16, &T)> {
        let words = (0..).step_by(64).zip(&self.guide[beginning(first)]);
        let mut masks = words.flat_map(|(start, word)| {
            let ones = ones(word.load(Ordering::Relaxed));
            ones.map(move |place| start + place)
        });
        masks.find_map(|index: usize| {
            let bits = first & self.masks[index].get()?;
            let held = |place: usize| Some((place, self.places[place].get()?));
            let mut held = places_of(bits).map_while(held);
            let (place, found) = held.find(|(_, held)| held.0.is_on(first))?;
            Some((place as u16, &found.1))
        })
    }

    /// What was found at a place.
    pub fn at(&self, place: u16) -> Option<&T> {
        let held = self.places[usize::from(place)].get();
        held.map(|held| &held.1)
    }

    /// Keep what holds for the instructions with a mark. Tells whether that was done: there
    /// may be no room, or another thread was the first to keep the same.
    pub fn keep(&self, mark: Mark, thing: T) -> bool {
        let has = mark.has;
        let mut masks = self.masks.iter();
        let Some(index) = masks.position(|mask| *mask.get_or_init(|| has.mask) == has.mask) else {
            return false;
        };
        if !self.put(Box::new((mark, thing))) {
            return false;
        }
        let (word, bit) = (index / 64, 1 << (index % 64));
        // Where one beginning leads to the mask, the others do already.
        let known = self.guide[beginning(has.value)][word].load(Ordering::Relaxed);
        for beginning in beginnings(has).filter(|_| known & bit == 0) {
            self.guide[beginning][word].fetch_or(bit, Ordering::Relaxed);
        }
        true
    }

    /// Put a thing in the first of its places that is free.
    fn put(&self, mut thing: Box<(Mark, T)>) -> bool {
        for place in places_of(thing.0.has.value) {
            let Err(left) = self.places[place].set(thing) else {
                return true;
            };
            let held = self.places[place].get();
            if held.is_some_and(|held| held.0 == left.0) {
                return false;
            }
            thing = left;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::evidence::{Evidence, Reads, first_bytes};

    /// The mark of the instructions that begin with these bytes.
    fn mark(bytes: &[u8]) -> Mark {
        let mut seen = Evidence::default();
        for end in 1..=bytes.len() {
            seen.read(Reads::of_bytes(Bits::before(end, 0xFF, 0)));
        }
        seen.mark(first_bytes(bytes)).expect("a mark")
    }

    #[test]
    fn what_is_kept_is_found_by_every_instruction_with_the_mark() {
        let table = Table::new();
        let find = |bytes: &[u8]| {
            let (place, found) = table.find(first_bytes(bytes))?;
            assert_eq!(table.at(place), Some(found));
            Some(*found)
        };
        assert_eq!(find(&[1, 2, 3]), None);
        assert!(table.keep(mark(&[1, 2]), "two"));
        assert!(table.keep(mark(&[1, 9, 3]), "three"));
        assert!(table.keep(mark(&[5]), "one"));
        assert_eq!(find(&[1, 2, 3]), Some("two"));
        assert_eq!(find(&[1, 2, 77]), Some("two"));
        assert_eq!(find(&[1, 9, 3]), Some("three"));
        assert_eq!(find(&[1, 9, 4]), None);
        // The second byte is no part of its mark.
        assert_eq!(find(&[5, 6]), Some("one"));
        assert_eq!(find(&[5, 7]), Some("one"));
        // What another thread was first to keep stays.
        assert!(!table.keep(mark(&[5]), "again"));
        assert_eq!(find(&[5, 7]), Some("one"));
    }

    #[test]
    fn every_beginning_that_has_the_bits_is_told() {
        let bits = |mask: u16, value: u16| Bits {
            mask: u128::from(mask) << 112,
            value: u128::from(value) << 112,
        };
        assert!(beginnings(bits(0xFFFF, 0x1234)).eq([0x1234]));
        assert!(beginnings(bits(0xFFFA, 0x1230)).eq([0x1235, 0x1234, 0x1231, 0x1230]));
        assert_eq!(beginnings(bits(0xFF00, 0x1200)).count(), 256);
    }

    #[test]
    fn the_ones_of_a_number_are_counted_from_its_end() {
        assert!(ones(0).eq([]));
        assert!(ones(0b1010_0001).eq([0, 5, 7]));
        assert!(ones(1 << 63).eq([63]));
    }
}
