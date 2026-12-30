//! The context register: the decoder state that is not in the instruction's bytes.
//!
//! It says how code is read, such as whether it is ARM or Thumb code, or how
//! long an x86 address is. A specification counts its bits from the top: bit 0
//! of a register of 64 bits is bit 63 of the number here.

use std::collections::BTreeMap;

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

    /// The bits under `mask` of the 64 bits from bit `shift` up.
    pub(crate) fn field(shift: i64, mask: i64) -> Self {
        Self(u128::from(mask as u64) << shift)
    }

    /// The 64 bits from bit `shift` up, counted from the lowest.
    pub(crate) fn bits_from(self, shift: i64) -> u64 {
        (self.0 >> shift) as u64
    }
}

/// The context that each address is decoded in.
#[derive(Clone, Debug)]
pub struct Contexts {
    /// What holds below the first address with a value of its own.
    pub default: Context,
    /// Each value, by the address from which it holds, up to the next one.
    starts: BTreeMap<u64, Context>,
    /// How many times a value was set.
    pub changes: u64,
}

impl Contexts {
    /// One value everywhere.
    #[must_use]
    pub fn new(default: Context) -> Self {
        Self {
            default,
            starts: BTreeMap::new(),
            changes: 0,
        }
    }

    /// The value at an address.
    #[must_use]
    pub fn get(&self, address: u64) -> Context {
        let before = self.starts.range(..=address).next_back();
        before.map_or(self.default, |(_, value)| *value)
    }

    /// From `address` on, the bits of `mask` take the bits of `value`.
    pub fn set(&mut self, address: u64, mask: Context, value: Context) {
        let value = self.get(address).with(mask, value);
        self.starts.insert(address, value);
        self.changes += 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_value_holds_up_to_the_next_address_with_one() {
        let mut contexts = Contexts::new(Context(0b1000));
        contexts.set(0x40, Context(0b1000), Context(0));
        contexts.set(0x20, Context(0b0011), Context(0b1101));
        let at = |address| contexts.get(address).0;
        assert_eq!(
            [0, 0x1f, 0x20, 0x3f, 0x40, u64::MAX].map(at),
            [8, 8, 9, 9, 0, 0]
        );
        assert_eq!(contexts.changes, 2);
    }
}
