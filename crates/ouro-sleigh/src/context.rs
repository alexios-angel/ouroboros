//! The context register: the decoder state that is not in the instruction's bytes.
//!
//! It says how code is read, such as whether it is ARM or Thumb code, or how
//! long an x86 address is. A specification counts its bits from the top: bit 0
//! of a register of 64 bits is bit 63 of the number here.

/// The widest register there may be, in bits. The JVM's language needs this
/// many, which is more than any other that Ghidra has.
pub const WIDEST: i64 = 128;

/// What the context register holds, or some of its bits.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub struct Context(pub u128);

/// A change that an instruction makes to the context of code elsewhere.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Commit {
    /// Where the code starts that the change reaches.
    pub address: u64,
    /// The bits that change.
    pub mask: Context,
    /// What those bits become. All others are zero.
    pub value: Context,
}

impl Context {
    /// The bits of `self` that `mask` has too.
    #[must_use]
    pub fn under(self, mask: Self) -> Self {
        Self(self.0 & mask.0)
    }

    /// `self` with the bits of `mask` taken from `value`.
    #[must_use]
    pub fn with(self, mask: Self, value: Self) -> Self {
        Self((self.0 & !mask.0) | (value.0 & mask.0))
    }

    /// The 64 bits from bit `shift` up, counted from the lowest.
    pub(crate) fn bits_from(self, shift: i64) -> u64 {
        (self.0 >> shift) as u64
    }
}
