//! The digits a whole number is written in.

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
