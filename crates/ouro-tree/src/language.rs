//! What C reads in the text of a number and of an operator, by its own rules.
//!
//! What writes a tree and what looks for where C would read it otherwise have
//! to agree on these, so both ask here.

use crate::tree::{ExprId, Tree};
use crate::ty::{Ty, Types};

/// A language of C's family.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Language {
    /// C11.
    C,
    /// C++17.
    Cxx,
}

/// Whether this is the name of a value that was in a register or on the stack
/// when the function was entered.
#[must_use]
pub fn is_unset(name: &str) -> bool {
    let starts = ["in_", "stack_", "uninit_"];
    starts.iter().any(|start| name.starts_with(start))
}

/// How a whole number that is not below zero is written.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Digits {
    /// `1200`.
    Decimal,
    /// `4000000000U`. In decimal C takes a large number for one with a sign,
    /// so a letter says that it has none.
    Unsigned,
    /// `0xffff`.
    Hexadecimal,
}

impl Digits {
    /// How a number is written whose type has a sign or has none. A mask is
    /// written in hexadecimal.
    #[must_use]
    pub fn of(number: u64, signed: bool, is_mask: bool) -> Self {
        if is_mask || !is_round(number) {
            Self::Hexadecimal
        } else if signed || number >> 31 == 0 {
            Self::Decimal
        } else {
            Self::Unsigned
        }
    }
}

/// Whether a number reads best in decimal: a small one does, and one with no
/// more digits other than 0 there than it has other than 0 and f in
/// hexadecimal, as 1000000007, 86400 or 1200 have, and not 0x400, 0xffff or an
/// address. After rev.ng's choice of base by the digits.
fn is_round(number: u64) -> bool {
    if number < 1024 {
        return true;
    }
    let (mut left, mut tens) = (number, 0);
    while left != 0 {
        tens += u32::from(left % 10 != 0);
        left /= 10;
    }
    let (mut left, mut sixteens) = (number, 0);
    while left != 0 {
        sixteens += u32::from(!matches!(left & 15, 0 | 15));
        left >>= 4;
    }
    tens <= sixteens
}

impl Tree {
    /// The type C takes a whole number for, as it is written: `int` where that
    /// holds it. In hexadecimal it takes one that fills 32 bits or 64 for one
    /// without a sign.
    #[must_use]
    pub fn taken_for(&self, constant: ExprId, is_mask: bool) -> Ty {
        let Some(number) = self.number_of(constant) else {
            // C has no digits for it, so it is put together from two halves.
            return Ty::unsigned(128);
        };
        let size = 128 - (number ^ number >> 127).leading_zeros();
        if size < 32 {
            return Ty::int(32, true);
        }
        if number < 0 {
            return Ty::int(64, true);
        }
        let signed = self.types.number(self[constant].ty).is_signed();
        match Digits::of(number as u64, signed, is_mask) {
            Digits::Unsigned | Digits::Hexadecimal if size == 32 => Ty::unsigned(32),
            Digits::Unsigned => Ty::unsigned(64),
            Digits::Hexadecimal if size == 64 => Ty::unsigned(64),
            _ => Ty::int(64, true),
        }
    }
}

impl Types {
    /// What C takes a value of a type for where it wants a number: an address
    /// for one of 64 bits without a sign.
    #[must_use]
    pub fn number(&self, ty: Ty) -> Ty {
        let bare = self.bare(ty);
        bare.bits().map_or(Ty::unsigned(64), |_| bare)
    }
}

impl Ty {
    /// Whether it is a whole number with a sign.
    #[must_use]
    pub const fn is_signed(self) -> bool {
        matches!(self.whole(), Some((_, true)))
    }

    /// The largest number of this type, where it is one of whole numbers. 0
    /// for any other.
    #[must_use]
    pub fn largest(self) -> u128 {
        let (bits, signed) = self.whole().unwrap_or_default();
        u128::MAX
            .checked_shr(128 - bits + u32::from(signed))
            .unwrap_or(0)
    }

    /// Whether this is a type of whole numbers that every number of another is
    /// one of too. A truth is a number of one bit here.
    #[must_use]
    pub const fn keeps_every(self, other: Self) -> bool {
        match (self.whole(), other.whole()) {
            (Some((bits, signed)), Some((own, true))) => signed && bits >= own,
            (Some((bits, signed)), Some((own, false))) => bits > own || bits == own && !signed,
            _ => false,
        }
    }

    /// Whether a whole number of this type becomes the same one of type `last`
    /// by way of `middle` as straight. `middle` has at least the bits of
    /// `last`, or keeps the number. To make a truth of it asks for all of its
    /// bits, so no last step does that.
    #[must_use]
    pub fn goes_straight(self, middle: Self, last: Self) -> bool {
        let types = [self, middle, last];
        types.iter().all(|ty| ty.whole().is_some())
            && last != Self::BOOL
            && (middle.bits() >= last.bits() || middle.keeps_every(self))
    }

    /// The type C works a number of this one out in: an `int` where it is
    /// narrower than that.
    #[must_use]
    pub const fn promoted(self) -> Self {
        match self.whole() {
            Some((..32, _)) => Self::int(32, true),
            _ => self,
        }
    }

    /// The type C works an operator out in whose sides are of this type and of
    /// another: the wider of the two, and of two as wide the one without a
    /// sign. A floating-point number counts for more than any whole one.
    #[must_use]
    pub fn shared(self, other: Self) -> Self {
        let rank = |ty: Self| (ty.real_bits().is_some(), ty.bits(), !ty.is_signed());
        let (one, other) = (self.promoted(), other.promoted());
        if rank(one) >= rank(other) { one } else { other }
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::number::Number;

    use super::*;

    const INT: Ty = Ty::int(32, true);

    #[test]
    fn a_number_is_taken_for_what_its_digits_say() {
        let mut tree = Tree::default();
        let mut taken = |bits: u64, ty, is_mask| {
            let number = tree.number(bits, ty);
            tree.taken_for(number, is_mask)
        };
        let (signed, unsigned) = (Ty::int(64, true), Ty::unsigned(64));
        assert_eq!(taken(5, unsigned, false), INT);
        assert_eq!(taken(0xffff_ffff, Ty::INT, false), INT);
        // `INT32_MIN`, and one less.
        assert_eq!(taken(0xffff_ffff_8000_0000, signed, false), INT);
        assert_eq!(taken(0xffff_ffff_7fff_ffff, signed, false), signed);
        // `4000000000U` and `4000000000`.
        assert_eq!(taken(4_000_000_000, unsigned, false), Ty::unsigned(32));
        assert_eq!(taken(4_000_000_000, signed, false), signed);
        // `0xffffffff`, `0x123456789` and `0xffffffff00000000`.
        assert_eq!(taken(0xffff_ffff, signed, false), Ty::unsigned(32));
        assert_eq!(taken(0x1_2345_6789, unsigned, false), signed);
        assert_eq!(taken(0xffff_ffff_0000_0000, unsigned, false), unsigned);
        // `5000000000U`, and as a mask `0x12a05f200`.
        assert_eq!(taken(5_000_000_000, unsigned, false), unsigned);
        assert_eq!(taken(5_000_000_000, unsigned, true), signed);
    }

    #[test]
    fn a_number_of_more_than_64_bits_has_no_digits() {
        let mut tree = Tree::default();
        let number = tree.constant(Number::from(1_u128 << 64), Ty::unsigned(128));
        assert_eq!(tree.taken_for(number, false), Ty::unsigned(128));
    }

    #[test]
    fn two_sides_are_worked_out_in_one_type() {
        let (byte, wide) = (Ty::BYTE, Ty::int(64, true));
        assert_eq!(byte.shared(byte), INT);
        assert_eq!(byte.shared(Ty::unsigned(32)), Ty::unsigned(32));
        assert_eq!(INT.shared(Ty::unsigned(32)), Ty::unsigned(32));
        assert_eq!(Ty::unsigned(32).shared(wide), wide);
        assert_eq!(Ty::unsigned(64).shared(wide), Ty::unsigned(64));
        assert_eq!(Ty::real(32).shared(wide), Ty::real(32));
        assert_eq!(Ty::real(32).shared(Ty::real(64)), Ty::real(64));
    }

    #[test]
    fn a_type_has_a_largest_number() {
        let types = [Ty::BOOL, Ty::BYTE, INT, Ty::unsigned(128), Ty::real(64)];
        let largest = [1, 255, 0x7fff_ffff, u128::MAX, 0];
        assert_eq!(types.map(Ty::largest), largest);
    }

    #[test]
    fn a_type_may_keep_every_number_of_another() {
        let (word, wide) = (Ty::unsigned(32), Ty::int(64, true));
        assert!(wide.keeps_every(word) && wide.keeps_every(INT));
        assert!(word.keeps_every(word) && INT.keeps_every(INT));
        assert!(Ty::BYTE.keeps_every(Ty::BOOL));
        // Of as many bits, and of more.
        assert!(!INT.keeps_every(word) && !word.keeps_every(INT));
        assert!(!Ty::unsigned(64).keeps_every(INT) && !INT.keeps_every(wide));
        assert!(!Ty::real(64).keeps_every(INT) && !wide.keeps_every(Ty::real(32)));
    }

    #[test]
    fn a_cast_of_a_cast_may_be_one() {
        let (word, wide) = (Ty::unsigned(32), Ty::int(64, true));
        // `(uint32_t)(int64_t)x`, and `(int64_t)(uint32_t)x` of a byte.
        assert!(INT.goes_straight(wide, word) && Ty::BYTE.goes_straight(word, wide));
        // `(int64_t)(uint32_t)x` makes another number of -1.
        assert!(!INT.goes_straight(word, wide));
        // `(bool)(int32_t)x` does not see the high bits, `(bool)x` does.
        assert!(!wide.goes_straight(INT, Ty::BOOL));
        assert!(!wide.goes_straight(Ty::real(64), wide));
    }
}
