//! Decision trees: how the bytes and the context pick a constructor.
//!
//! A subtable is a list of constructors with a tree in front of it. An inner
//! node of the tree looks at a few bits of the instruction or of the context
//! and follows the child with that number. A leaf lists the constructors still
//! possible, most specific first, each with the pattern it must still meet.
//!
//! ```text
//! inner node   kind (0 instruction bits, 1 context bits), byte_offset,
//!              byte_count, shift, mask, then mask + 1 child references
//! leaf         kind (2), count, then count candidates
//! candidate    constructor, pattern, context_mask (2 words), context_value (2 words)
//! pattern      byte_offset, word_count, then word_count pairs of mask, value
//! ```

use bytemuck::{Pod, Zeroable};

use super::{ConstructorId, ContextWords, Image, reference, words_of};
use crate::bytes;
use crate::context::Context;
use crate::evidence::{Bits, Evidence, Reads};

const CONTEXT_BITS: i64 = 1;
const LEAF: i64 = 2;

/// As many values of an inner node that lead elsewhere are noted one by one.
const FEW: usize = 4;

/// An inner node. Its children's references follow it, one for each value of the bits.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct BranchRecord {
    kind: i64,
    /// Instruction bits only: where the bytes that hold the bits start, and how many they are.
    byte_offset: i64,
    byte_count: i64,
    /// How far right to move the bytes (or the context) so the bits end at bit zero.
    shift: i64,
    mask: i64,
}

/// A leaf. Its candidates follow it.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct LeafRecord {
    kind: i64,
    count: i64,
}

/// One constructor a leaf offers, and what must hold for it to be the one.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct Candidate {
    constructor: i64,
    /// Reference to the instruction bits it needs, or zero when it needs none.
    pattern: i64,
    /// It needs `context & context_mask == context_value`.
    context_mask: ContextWords,
    context_value: ContextWords,
}

/// Bits of the instruction a candidate needs, as 32-bit words read big end first.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct PatternRecord {
    byte_offset: i64,
    word_count: i64,
}

#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct PatternWord {
    mask: i64,
    value: i64,
}

/// The bits a candidate needs: words, and where in the instruction they start.
struct Pattern<'a> {
    start: usize,
    words: &'a [PatternWord],
}

/// A table of constructors: an instruction, or one kind of operand.
#[derive(Clone, Copy)]
pub struct Subtable<'a> {
    image: &'a Image,
    tree: usize,
}

impl<'a> Subtable<'a> {
    pub(super) fn new(image: &'a Image, tree: usize) -> Self {
        Self { image, tree }
    }

    /// The constructor this table picks for the bytes of `data` from `base` on.
    ///
    /// Bytes past the end of `data` read as zero. `None` means that no
    /// constructor of the table matches. What the pick looks at is noted in `seen`.
    pub(crate) fn pick(
        self,
        (data, base): (&[u8], usize),
        context: Context,
        mut seen: Option<&mut Evidence>,
    ) -> Option<ConstructorId> {
        let image = self.image;
        let mut at = self.tree;
        while image.words[at] != LEAF {
            let branch: &BranchRecord = image.record(at);
            let bits = if branch.kind == CONTEXT_BITS {
                context.bits_from(branch.shift)
            } else {
                let start = base + branch.byte_offset as usize;
                bytes::big_endian(data, start, branch.byte_count as usize) >> branch.shift
            };
            let child = bits & branch.mask as u64;
            if let Some(seen) = &mut seen {
                image.note_branch((at, base), child, seen);
            }
            at = image.words[at + words_of::<BranchRecord>() + child as usize] as usize;
        }
        let found = image.candidates(at).iter().find(|candidate| {
            let matches = candidate.fits(context) && candidate.pattern(image, base).matches(data);
            if let Some(seen) = &mut seen {
                image.note_candidate((candidate, base), context, matches, seen);
            }
            matches
        });
        found.map(|candidate| ConstructorId(candidate.constructor as u32))
    }
}

impl BranchRecord {
    /// Bits of the instruction that it looks at, for a table asked from `base` on: those of
    /// its number under `mask`, when that is `value`.
    fn bits(&self, base: usize, mask: u64, value: u64) -> Option<Bits> {
        let end = base + (self.byte_offset + self.byte_count) as usize;
        Bits::before(end, mask << self.shift, value << self.shift)
    }
}

/// The bits of a field without which a `value` of it could be one of `others`.
fn needed(field: u64, value: u64, others: &[u64]) -> u64 {
    let places = (0..u64::BITS).map(|place| 1 << place);
    let bits = places.filter(|bit| field & bit != 0);
    bits.fold(field, |needed, bit| {
        let without = needed & !bit;
        let is_needed = others.iter().any(|other| (other ^ value) & without == 0);
        if is_needed { needed } else { without }
    })
}

impl Image {
    /// Note what an inner node finds out about an instruction that goes on to its child
    /// number `value`. That may be less than all bits it looks at: often many of its
    /// children are alike.
    fn note_branch(&self, (at, base): (usize, usize), value: u64, seen: &mut Evidence) {
        let (branch, children) = self.branch(at);
        if branch.kind == CONTEXT_BITS {
            let field = Context::field(branch.shift, branch.mask);
            return seen.read(Reads::of_context(field));
        }
        let own = children[value as usize] as usize;
        let others = (0..).zip(children);
        let others = others.filter(|(_, child)| !self.are_alike(own, **child as usize));
        let others: Vec<u64> = others.map(|(other, _)| other).collect();
        let field = branch.mask as u64;
        if others.len() <= FEW && children.len() - others.len() > 1 {
            for other in others {
                seen.miss(branch.bits(base, field, other));
            }
        } else {
            let needed = needed(field, value, &others);
            seen.read(Reads::of_bytes(branch.bits(base, needed, 0)));
        }
    }

    /// Note what a candidate finds out about an instruction, which matches it or not.
    fn note_candidate(
        &self,
        (candidate, base): (&Candidate, usize),
        context: Context,
        matches: bool,
        seen: &mut Evidence,
    ) {
        let bits = candidate.pattern(self, base).bits();
        if matches {
            seen.read(Reads::of_context(candidate.context_mask.get()));
            seen.read(Reads::of_bytes(bits));
        } else if candidate.fits(context) {
            seen.miss(bits);
        } else {
            seen.miss_context(candidate.unfit(context));
        }
    }

    /// Whether two trees pick the same, whatever they are asked about.
    fn are_alike(&self, one: usize, other: usize) -> bool {
        let is_leaf = |at: usize| self.words[at] == LEAF;
        if one == other || is_leaf(one) != is_leaf(other) {
            return one == other;
        }
        if is_leaf(one) {
            let candidates = |at| bytemuck::cast_slice::<_, i64>(self.candidates(at));
            return candidates(one) == candidates(other);
        }
        let ((one, below_one), (other, below_other)) = (self.branch(one), self.branch(other));
        let mut children = below_one.iter().zip(below_other);
        bytemuck::bytes_of(one) == bytemuck::bytes_of(other)
            && children.all(|(one, other)| self.are_alike(*one as usize, *other as usize))
    }

    /// The inner node at `at`, and the references of its children.
    fn branch(&self, at: usize) -> (&BranchRecord, &[i64]) {
        let branch: &BranchRecord = self.record(at);
        let children = &self.words[at + words_of::<BranchRecord>()..];
        (branch, &children[..=branch.mask as usize])
    }

    /// The candidates of the leaf at `at`.
    fn candidates(&self, at: usize) -> &[Candidate] {
        let leaf: &LeafRecord = self.record(at);
        self.records(at + words_of::<LeafRecord>(), leaf.count as usize)
    }
}

impl Candidate {
    fn fits(&self, context: Context) -> bool {
        self.unfit(context) == Context::default()
    }

    /// The bits of the context that are not as it needs them.
    fn unfit(&self, context: Context) -> Context {
        let mask = self.context_mask.get();
        Context(context.under(mask).0 ^ self.context_value.get().0)
    }

    /// What it needs of an instruction, for a table asked from `base` on.
    fn pattern<'a>(&self, image: &'a Image, base: usize) -> Pattern<'a> {
        let Some(at) = reference(self.pattern) else {
            return Pattern {
                start: base,
                words: &[],
            };
        };
        let record: &PatternRecord = image.record(at);
        let words = at + words_of::<PatternRecord>();
        Pattern {
            start: base + record.byte_offset as usize,
            words: image.records(words, record.word_count as usize),
        }
    }
}

impl Pattern<'_> {
    /// Each word with where its bytes end.
    fn words(&self) -> impl Iterator<Item = (usize, &PatternWord)> {
        let ends = (self.start + 4..).step_by(4);
        ends.zip(self.words)
    }

    fn matches(&self, data: &[u8]) -> bool {
        self.words().all(|(end, word)| {
            bytes::big_endian(data, end - 4, 4) & word.mask as u64 == word.value as u64
        })
    }

    /// All its bits. `None` when some lie too far behind for a [`Bits`].
    fn bits(&self) -> Option<Bits> {
        self.words().try_fold(Bits::default(), |bits, (end, word)| {
            let more = Bits::before(end, word.mask as u64, word.value as u64)?;
            Some(bits.and(more))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::evidence::{Mark, first_bytes};
    use crate::image::testing::{header, image};

    /// A table that looks at the top two bits of the first byte, then at one more byte.
    fn words() -> Vec<i64> {
        let mut words = header();
        // Word 17: an inner node over bits 7 and 6 of byte 0, with four children.
        words.extend([0, 0, 1, 6, 0b11, 26, 26, 26, 28]);
        // Word 26: a leaf with nothing in it.
        words.extend([2, 0]);
        // Word 28: a leaf with two candidates, the first needing a second byte of 0x90, the
        // second the lowest bit of the context and not its highest.
        words.extend([2, 2, 100, 42, 0, 0, 0, 0, 200, 0, 0b1, i64::MIN, 0b1, 0]);
        // Word 42: the pattern of the first candidate: byte 1 is 0x90.
        words.extend([1, 1, 0xFF00_0000, 0x9000_0000]);
        words
    }

    #[test]
    fn follows_the_bits_to_a_leaf() {
        let image = image(words(), "");
        let table = image.root();
        let pick = |data: &[u8]| {
            let picked = table.pick((data, 0), Context(0), None);
            picked.map(|id| id.0)
        };
        assert_eq!(pick(&[0x00, 0x90]), None);
        assert_eq!(pick(&[0xC0, 0x90]), Some(100));
    }

    #[test]
    fn a_candidate_needs_its_bytes_and_its_context() {
        let image = image(words(), "");
        let table = image.root();
        let pick = |data: &[u8], base, context| {
            let picked = table.pick((data, base), Context(context), None);
            picked.map(|id| id.0)
        };
        // The second byte is wrong for the first candidate, so the context decides.
        assert_eq!(pick(&[0xC0, 0x91], 0, 1), Some(200));
        assert_eq!(pick(&[0xC0, 0x91], 0, 0), None);
        assert_eq!(pick(&[0xC0, 0x91], 0, 1 << 127 | 1), None);
        assert_eq!(pick(&[0xC0, 0x91], 0, 1 << 126 | 1), Some(200));
        // A byte past the end reads as zero, which is not 0x90.
        assert_eq!(pick(&[0xC0], 0, 1), Some(200));
        // The same bytes, found one byte into the data.
        assert_eq!(pick(&[0xFF, 0xC0, 0x90], 1, 0), Some(100));
    }

    /// What tells the instructions for which the table picks the same as for `data`.
    fn mark(image: &Image, data: &[u8], context: u128) -> Mark {
        let mut seen = Evidence::default();
        let table = image.root();
        table.pick((data, 0), Context(context), Some(&mut seen));
        seen.mark(first_bytes(data)).expect("a mark")
    }

    #[test]
    fn a_pick_tells_only_what_it_needs() {
        let image = image(words(), "");
        // Three of the four children are alike, so all it needs is not to be the fourth.
        let none = mark(&image, &[0x00, 0x90], 0);
        assert_eq!(none.has, Bits::default());
        assert!(none.is_on(first_bytes(&[0x80, 0x12])));
        assert!(!none.is_on(first_bytes(&[0xC0, 0x12])));

        let first = mark(&image, &[0xC5, 0x90], 0);
        assert_eq!(first.has.mask, 0xC0FF << 112);
        assert!(first.lacks.is_empty());

        // The second candidate only looks at the context, but the first must not match.
        let second = mark(&image, &[0xC0, 0x91], 1);
        assert_eq!(second.has.mask, 0xC0 << 120);
        assert!(second.is_on(first_bytes(&[0xC0, 0x92])));
        assert!(!second.is_on(first_bytes(&[0xC0, 0x90])));
    }

    #[test]
    fn a_pick_by_the_context_tells_what_that_was_made_from() {
        let image = image(words(), "");
        let mask = |context| {
            let mut seen = Evidence::default();
            let last = Reads::of_bytes(Bits::before(4, 0xFF, 0));
            seen.change(&[(Context(1), last)]);
            let table = image.root();
            table.pick((&[0xC0, 0x91], 0), Context(context), Some(&mut seen));
            seen.mark(first_bytes(&[0xC0, 0x91]))
                .map(|mark| mark.has.mask)
        };
        // The second candidate needs the lowest bit, which is there or not.
        assert_eq!(mask(1), Some(0xC000_00FF << 96));
        assert_eq!(mask(0), Some(0xC000_00FF << 96));
        // The highest bit is wrong too, and that nobody changed.
        assert_eq!(mask(1 << 127), Some(0xC0 << 120));
    }

    #[test]
    fn a_bit_that_leads_to_the_same_is_left_out() {
        let mut words = header();
        // Word 17: an inner node over three bits, whose lowest matters for none of its children.
        words.extend([0, 0, 1, 0, 0b111, 30, 30, 38, 38, 46, 46, 54, 54]);
        for constructor in [100, 200, 300, 400] {
            words.extend([2, 1, constructor, 0, 0, 0, 0, 0]);
        }
        let image = image(words, "");
        assert_eq!(mark(&image, &[0b010], 0).has.mask, 0b110 << 120);
    }
}
