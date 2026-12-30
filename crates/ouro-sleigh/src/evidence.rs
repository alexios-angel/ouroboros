//! What shows which instruction some bytes are.
//!
//! An instruction is told from the others by bits of its first bytes. They can be
//! noted as [`Evidence`] while it is decoded. Other bytes for which all of that
//! holds are the same instruction, with other numbers in it.

use crate::context::Context;

/// How many of the first bytes are looked at. They are one number then.
const BYTES: usize = 16;

/// The first sixteen bytes of `data` as a number, read big end first. Bytes past
/// the end read as zero.
pub(crate) fn first_bytes(data: &[u8]) -> u128 {
    let first = data.first_chunk().copied().unwrap_or_else(|| {
        let mut short = [0; BYTES];
        short[..data.len()].copy_from_slice(data);
        short
    });
    u128::from_be_bytes(first)
}

/// Some of the bits of that number, and what they are.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub(crate) struct Bits {
    pub mask: u128,
    pub value: u128,
}

impl Bits {
    /// The bits under `mask` of the number that the last bytes before `end` make, read
    /// big end first. `None` when one of them lies past the sixteenth byte.
    pub fn before(end: usize, mask: u64, value: u64) -> Option<Self> {
        let past = 8 * end.saturating_sub(BYTES) as u32;
        let after = 8 * BYTES.saturating_sub(end) as u32;
        let place = |bits: u64| {
            let bits = u128::from(bits.checked_shr(past).unwrap_or(0));
            bits.checked_shl(after).unwrap_or(0)
        };
        let is_inside = mask == 0 || mask.trailing_zeros() >= past;
        is_inside.then(|| Self {
            mask: place(mask),
            value: place(value),
        })
    }

    /// Those bits and some others.
    pub fn and(self, other: Self) -> Self {
        Self {
            mask: self.mask | other.mask,
            value: self.value | other.value,
        }
    }

    /// Whether the first bytes of an instruction have the bits.
    pub fn are_in(self, first: u128) -> bool {
        first & self.mask == self.value
    }
}

/// What something about an instruction is worked out from.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub(crate) struct Reads {
    /// Bits of its first bytes.
    pub bytes: u128,
    /// Bits of the context.
    pub context: Context,
    /// Whether anything else is looked at: its address, or bytes past the sixteenth.
    pub more: bool,
}

impl Reads {
    /// Bits of the first bytes; `None` when they lie past them.
    pub fn of_bytes(bits: Option<Bits>) -> Self {
        Self {
            bytes: bits.map_or(0, |bits| bits.mask),
            more: bits.is_none(),
            ..Self::default()
        }
    }

    pub fn of_context(context: Context) -> Self {
        Self {
            context,
            ..Self::default()
        }
    }

    /// Something that cannot be told by bits.
    pub fn anything() -> Self {
        Self {
            more: true,
            ..Self::default()
        }
    }

    pub fn and(self, other: Self) -> Self {
        Self {
            bytes: self.bytes | other.bytes,
            context: Context(self.context.0 | other.context.0),
            more: self.more || other.more,
        }
    }
}

/// What was looked at to tell which instruction some bytes are.
#[derive(Default)]
pub(crate) struct Evidence {
    /// What was read. Were one of the bits another, it could be another instruction.
    read: Reads,
    /// What was looked for and not found.
    missing: Vec<Bits>,
    /// The bits of the context that the instruction set for itself, and what from. A later
    /// change goes over an earlier one.
    changes: Vec<(Context, Reads)>,
}

impl Evidence {
    /// Note what was read.
    pub fn read(&mut self, reads: Reads) {
        self.read = self.read.and(self.traced(reads));
    }

    /// Note bits that were looked for all together, and are not all there.
    pub fn miss(&mut self, bits: Option<Bits>) {
        match bits {
            Some(bits) if self.missing.contains(&bits) => {}
            Some(bits) => self.missing.push(bits),
            None => self.read(Reads::anything()),
        }
    }

    /// Note bits of the context that are not as was asked for. One of them is enough, so it
    /// is the one that tells the least about the instruction.
    pub fn miss_context(&mut self, bits: Context) {
        let ones = (0..u128::BITS).map(|place| Context(1 << place).under(bits));
        let ones = ones.filter(|bit| bit.0 != 0);
        let sources = ones.map(|bit| self.traced(Reads::of_context(bit)));
        let least = sources.min_by_key(|reads| (reads.more, reads.bytes.count_ones()));
        self.read(least.unwrap_or_default());
    }

    /// Note the bits of the context that a constructor sets, and what each is made from.
    ///
    /// Those that are not always the same count as one: to read one of them then tells as
    /// much as to read all, so that instructions are told apart in fewer ways.
    pub fn change(&mut self, changes: &[(Context, Reads)]) {
        let mut made = (Context::default(), Reads::default());
        for (bits, source) in changes {
            if *source == Reads::default() {
                self.changes.push((*bits, *source));
            } else {
                made = (Context(made.0.0 | bits.0), made.1.and(*source));
            }
        }
        self.changes.push((made.0, self.traced(made.1)));
    }

    /// The same without the context: a bit of it that the instruction set tells what it
    /// was made from, and any other bit is the same for all instructions.
    fn traced(&self, reads: Reads) -> Reads {
        let mut left = reads.context.0;
        let mut traced = Reads {
            context: Context::default(),
            ..reads
        };
        for (bits, source) in self.changes.iter().rev() {
            if left & bits.0 != 0 {
                traced = traced.and(*source);
            }
            left &= !bits.0;
        }
        traced
    }

    /// What tells the instructions for which all of this holds, as it does for the
    /// one with these first bytes. `None` when more was read than those.
    pub fn mark(mut self, first: u128) -> Option<Mark> {
        let has = Bits {
            mask: self.read.bytes,
            value: first & self.read.bytes,
        };
        // An instruction that has the bits lacks whatever contradicts them.
        self.missing
            .retain(|bits| (bits.value ^ has.value) & bits.mask & has.mask == 0);
        let lacks = self.missing.into_boxed_slice();
        (!self.read.more).then_some(Mark { has, lacks })
    }
}

/// What tells some instructions from all others.
#[derive(PartialEq, Eq)]
pub(crate) struct Mark {
    /// Bits that all of them have.
    pub has: Bits,
    /// Bits that none of them has all together.
    pub lacks: Box<[Bits]>,
}

impl Mark {
    /// Whether the instruction with these first bytes is one of them.
    pub fn is_on(&self, first: u128) -> bool {
        self.has.are_in(first) && !self.lacks.iter().any(|bits| bits.are_in(first))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_first_bytes_are_on_top() {
        let data: Vec<u8> = (1..=20).collect();
        assert_eq!(
            first_bytes(&data),
            0x0102_0304_0506_0708_090A_0B0C_0D0E_0F10
        );
        assert_eq!(first_bytes(&data[..2]), 0x0102 << 112);
        assert_eq!(first_bytes(&[]), 0);
    }

    #[test]
    fn bits_are_found_where_they_were_read() {
        let data: Vec<u8> = (1..=20).collect();
        let first = first_bytes(&data);
        // The bytes before the fourth one's end, and the lower half of the third.
        let bits = Bits::before(4, 0x0FFF, 0x0304);
        assert!(bits.is_some_and(|bits| bits.are_in(first)));
        let bits = Bits::before(4, 0x0FFF, 0x0305);
        assert!(bits.is_some_and(|bits| !bits.are_in(first)));
        // Of the bytes 15 to 17, the last one is not among the first sixteen.
        let bits = Bits::before(17, 0xFF_FF00, 0x0F_1000);
        assert!(bits.is_some_and(|bits| bits.are_in(first)));
        assert_eq!(Bits::before(17, 0xFF_FF01, 0x0F_1001), None);
        assert_eq!(Bits::before(40, 1, 1), None);
        assert_eq!(Bits::before(40, 0, 0), Some(Bits::default()));
    }

    /// The byte at `place`, which is `value`.
    fn byte(place: usize, value: u64) -> Option<Bits> {
        Bits::before(place + 1, 0xFF, value)
    }

    #[test]
    fn a_mark_is_on_what_has_the_bits_and_lacks_the_others() {
        let mut seen = Evidence::default();
        seen.read(Reads::of_bytes(byte(0, 0)));
        // Never there beside the first byte, and one that has to be looked for.
        seen.miss(byte(0, 0x20));
        seen.miss(byte(1, 0x30));
        let mark = seen.mark(first_bytes(&[0x10, 0x31])).expect("a mark");
        assert_eq!(mark.lacks.len(), 1);
        assert!(mark.is_on(first_bytes(&[0x10, 0x32, 0x55])));
        assert!(!mark.is_on(first_bytes(&[0x10, 0x30])));
        assert!(!mark.is_on(first_bytes(&[0x11, 0x32])));

        let mut seen = Evidence::default();
        seen.miss(byte(16, 1));
        assert!(seen.mark(0).is_none());
    }

    #[test]
    fn a_bit_of_the_context_tells_what_it_was_made_from() {
        let mask = |place: usize| byte(place, 0).map_or(0, |bits| bits.mask);
        let mut seen = Evidence::default();
        seen.change(&[(Context(0b0011), Reads::of_bytes(byte(0, 0)))]);
        seen.change(&[(Context(0b0110), Reads::of_bytes(byte(1, 0)))]);
        // Made from a bit that was made from the first byte.
        seen.change(&[(Context(0b1000), Reads::of_context(Context(0b0001)))]);
        let bytes = |context| seen.traced(Reads::of_context(Context(context))).bytes;
        assert_eq!(bytes(0b0001), mask(0));
        assert_eq!(bytes(0b0010), mask(1));
        assert_eq!(bytes(0b0101), mask(0) | mask(1));
        assert_eq!(bytes(0b1000), mask(0));
        assert_eq!(bytes(0b1_0000), 0);

        // Of two bits that are wrong, one was never changed, so the bytes tell nothing.
        seen.miss_context(Context(0b1_0001));
        assert_eq!(seen.read, Reads::default());
        seen.miss_context(Context(0b0001));
        assert_eq!(seen.read.bytes, mask(0));
    }

    #[test]
    fn bits_that_one_constructor_makes_tell_as_much_as_all_of_them() {
        let mut seen = Evidence::default();
        seen.change(&[
            (Context(0b001), Reads::of_bytes(byte(0, 0))),
            (Context(0b010), Reads::default()),
            (Context(0b100), Reads::of_bytes(byte(1, 0))),
        ]);
        let reads = |context| seen.traced(Reads::of_context(Context(context)));
        assert_eq!(reads(0b010), Reads::default());
        assert_eq!(reads(0b001).bytes, 0xFFFF << 112);
        assert_eq!(reads(0b100).bytes, 0xFFFF << 112);
    }
}
