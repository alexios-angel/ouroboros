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

const CONTEXT_BITS: i64 = 1;
const LEAF: i64 = 2;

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
    /// constructor of the table matches. Repeats `_match` in `decoder.py`.
    #[must_use]
    pub fn pick(self, data: &[u8], base: usize, context: Context) -> Option<ConstructorId> {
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
            at = image.words[at + words_of::<BranchRecord>() + child as usize] as usize;
        }
        let leaf: &LeafRecord = image.record(at);
        let candidates: &[Candidate] =
            image.records(at + words_of::<LeafRecord>(), leaf.count as usize);
        candidates
            .iter()
            .find(|candidate| candidate.matches(image, data, base, context))
            .map(|candidate| ConstructorId(candidate.constructor as u32))
    }
}

impl Candidate {
    fn matches(&self, image: &Image, data: &[u8], base: usize, context: Context) -> bool {
        if context.under(self.context_mask.get()) != self.context_value.get() {
            return false;
        }
        let Some(at) = reference(self.pattern) else {
            return true;
        };
        let pattern: &PatternRecord = image.record(at);
        let words: &[PatternWord] = image.records(
            at + words_of::<PatternRecord>(),
            pattern.word_count as usize,
        );
        let start = base + pattern.byte_offset as usize;
        words.iter().enumerate().all(|(index, word)| {
            bytes::big_endian(data, start + 4 * index, 4) & word.mask as u64 == word.value as u64
        })
    }
}

#[cfg(test)]
mod tests {
    use crate::context::Context;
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
        let pick = |data: &[u8]| table.pick(data, 0, Context(0)).map(|id| id.0);
        assert_eq!(pick(&[0x00, 0x90]), None);
        assert_eq!(pick(&[0xC0, 0x90]), Some(100));
    }

    #[test]
    fn a_candidate_needs_its_bytes_and_its_context() {
        let image = image(words(), "");
        let table = image.root();
        let pick = |data: &[u8], base, context| {
            let picked = table.pick(data, base, Context(context));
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
}
