//! How C writes a number.

use std::fmt::{Debug, Write as _};

use ouro_core::floating;
use ouro_tree::{Digits, Ty};

use crate::long_double;

/// Write the number of a type that has these bits, as something can start with
/// it. None where C has no constant for it, as for an infinity.
#[must_use = "nothing whole was written where it is none"]
pub fn write_number(out: &mut String, bits: u128, ty: Ty) -> Option<()> {
    if let Some(width) = ty.real_bits() {
        digits(out, bits, width)?;
        out.push_str(ending(width));
        return Some(());
    }
    let (width, signed) = ty.whole()?;
    if width > 64 {
        wide(out, (bits >> 64) as u64, bits as u64);
        return Some(());
    }
    let above = 128 - width;
    let bits = bits << above;
    let number = if signed {
        bits.cast_signed() >> above
    } else {
        (bits >> above).cast_signed()
    };
    whole(out, number, signed, false);
    Some(())
}

/// Write a number in decimal digits.
pub(crate) fn decimal(out: &mut String, mut number: u64) {
    let mut digits = [0; 20];
    let mut at = digits.len();
    loop {
        at -= 1;
        digits[at] = b'0' + (number % 10) as u8;
        number /= 10;
        if number == 0 {
            break;
        }
    }
    out.extend(digits[at..].iter().map(|digit| char::from(*digit)));
}

/// Write a number in hexadecimal digits, with `0x` before them.
pub(crate) fn hexadecimal(out: &mut String, number: u64) {
    out.push_str("0x");
    let count = (64 - number.leading_zeros()).div_ceil(4).max(1);
    let digit = |at: u32| b"0123456789abcdef"[(number >> (4 * at) & 15) as usize];
    out.extend((0..count).rev().map(|at| char::from(digit(at))));
}

/// Write a whole number of a type with a sign or without. A mask is written in
/// hexadecimal.
pub(crate) fn whole(out: &mut String, number: i128, signed: bool, is_mask: bool) {
    if number < 0 {
        // Nothing wider than 64 bits has a sign here.
        return below_zero(out, number.unsigned_abs() as u64);
    }
    let number = number as u64;
    match Digits::of(number, signed, is_mask) {
        Digits::Decimal => decimal(out, number),
        Digits::Unsigned => {
            decimal(out, number);
            out.push('U');
        }
        Digits::Hexadecimal => hexadecimal(out, number),
    }
}

/// Write the number that lies so far below zero. A minus sign before an
/// unsigned constant would leave it a large number.
fn below_zero(out: &mut String, under: u64) {
    if under == 1 << 31 {
        return out.push_str("INT32_MIN");
    }
    if under == 1 << 63 {
        return out.push_str("INT64_MIN");
    }
    out.push('-');
    whole(out, under.into(), true, false);
    out.push_str(if under >> 31 == 0 { "" } else { "LL" });
}

/// Write a number of more than 64 bits, which C has no digits for.
pub(crate) fn wide(out: &mut String, high: u64, low: u64) {
    out.push_str("((uint128_t)");
    hexadecimal(out, high);
    out.push_str(" << 64 | ");
    hexadecimal(out, low);
    out.push(')');
}

/// What ends a constant of a floating-point type of so many bits.
const fn ending(bits: u32) -> &'static str {
    match bits {
        32 => "f",
        // A small letter would look like a digit.
        80 => "L",
        _ => "",
    }
}

/// Write the floating-point number that these bits are.
pub(crate) fn real(out: &mut String, number: u128, bits: u32) {
    if digits(out, number, bits).is_some() {
        return out.push_str(ending(bits));
    }
    from_bits(out, bits);
    // Writing to a string never fails.
    let _ = write!(out, "{number:#x})");
}

/// Write the digits of a floating-point number. None where it has none, as an
/// infinity.
fn digits(out: &mut String, number: u128, bits: u32) -> Option<()> {
    if bits == 80 {
        out.push_str(&long_double::digits(number)?);
        return Some(());
    }
    let known = floating::decode(number, bits / 8);
    let known = known.filter(|known| known.is_finite())?;
    // They are those of the type it has.
    if bits == 32 {
        shortest(out, known as f32);
    } else {
        shortest(out, known);
    }
    Some(())
}

/// Write the shortest digits that read back as a number.
pub(crate) fn shortest(out: &mut String, known: impl Debug) {
    let start = out.len();
    let _ = write!(out, "{known:?}");
    // `1e16` is `1e+16`, as C prints it.
    if let Some(at) = out[start..].find('e').map(|at| start + at + 1) {
        let power = out.split_off(at);
        let (sign, digits) = match power.strip_prefix('-') {
            Some(digits) => ('-', digits),
            None => ('+', &*power),
        };
        let _ = write!(out, "{sign}{digits:0>2}");
    }
}

/// Write the start of the call that gives the number whose bits a whole
/// number holds. C has no word for that.
pub(crate) fn from_bits(out: &mut String, bits: u32) {
    let _ = match bits {
        32 => write!(out, "as_float("),
        64 => write!(out, "as_double("),
        80 => write!(out, "as_long_double("),
        _ => write!(out, "as__Float{bits}("),
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(write: impl FnOnce(&mut String)) -> String {
        let mut out = String::new();
        write(&mut out);
        out
    }

    #[test]
    fn a_whole_number_has_the_base_it_reads_best_in() {
        let plain = |number| text(|out| whole(out, number, false, false));
        assert_eq!(plain(0), "0");
        assert_eq!(plain(1023), "1023");
        assert_eq!(plain(1024), "0x400");
        assert_eq!(plain(86400), "86400");
        assert_eq!(plain(0xffff), "0xffff");
        assert_eq!(plain(0x0101_0894), "0x1010894");
        assert_eq!(plain(4_000_000_000), "4000000000U");
        assert_eq!(plain(0xffff_ffff), "0xffffffff");
        assert_eq!(text(|out| whole(out, 12, false, true)), "0xc");
    }

    #[test]
    fn a_number_below_zero_stays_one() {
        let signed = |number| text(|out| whole(out, number, true, false));
        assert_eq!(signed(-1), "-1");
        assert_eq!(signed(-(1 << 31)), "INT32_MIN");
        assert_eq!(signed(i128::from(i64::MIN)), "INT64_MIN");
        assert_eq!(signed(-5_000_000_000), "-5000000000LL");
        assert_eq!(signed(5_000_000_000), "5000000000");
    }

    #[test]
    fn a_real_number_has_its_shortest_digits() {
        let double = |number: f64| text(|out| real(out, number.to_bits().into(), 64));
        let float = |number: f32| text(|out| real(out, number.to_bits().into(), 32));
        assert_eq!(double(0.1), "0.1");
        assert_eq!(double(-100.0), "-100.0");
        assert_eq!(double(1e16), "1e+16");
        assert_eq!(double(1.5e-7), "1.5e-07");
        assert_eq!(double(2e300), "2e+300");
        assert_eq!(float(0.1), "0.1f");
        assert_eq!(float(16_777_216.0), "16777216.0f");
        assert_eq!(double(f64::INFINITY), "as_double(0x7ff0000000000000)");
        assert_eq!(float(f32::NAN), "as_float(0x7fc00000)");
        let ten_bytes = |bits| text(|out| real(out, bits, 80));
        let third = 0x3ffd_aaaa_aaaa_aaaa_aaab;
        assert_eq!(ten_bytes(third), "0.33333333333333333334L");
        let infinity = 0x7fff_8000_0000_0000_0000;
        assert_eq!(
            ten_bytes(infinity),
            "as_long_double(0x7fff8000000000000000)"
        );
    }

    #[test]
    fn a_number_is_written_from_its_bits() {
        let written = |bits, ty| {
            let mut out = String::new();
            write_number(&mut out, bits, ty).map(|()| out)
        };
        let whole = |bits, width, signed| written(bits, Ty::int(width, signed)).unwrap();
        assert_eq!(whole(0xff, 8, false), "255");
        assert_eq!(whole(0xff, 8, true), "-1");
        // What stands above it is none of it.
        assert_eq!(whole(0x1_0000_0002, 32, false), "2");
        assert_eq!(
            whole(1 << 64 | 2, 128, false),
            "((uint128_t)0x1 << 64 | 0x2)"
        );
        let half = f32::to_bits(0.5).into();
        assert_eq!(written(half, Ty::real(32)).unwrap(), "0.5f");
        let endless = f64::INFINITY.to_bits().into();
        assert_eq!(written(endless, Ty::real(64)), None);
        assert_eq!(written(0, Ty::VOID), None);
    }

    #[test]
    fn a_wide_number_is_put_together() {
        assert_eq!(
            text(|out| wide(out, 1, 0x10)),
            "((uint128_t)0x1 << 64 | 0x10)"
        );
    }
}
