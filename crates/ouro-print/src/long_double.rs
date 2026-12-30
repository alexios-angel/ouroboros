//! The decimal digits of the x87's ten bytes, C's `long double`.
//!
//! Such a number has 64 bits of digits where a double has 53, so only a type
//! wide enough tells which decimal digits read back as it.

use plimsoll_number::{Context, ExponentRange, Float, Result, Round, Text};
use plimsoll_number::{from_text, scale, subnormalize, to_text};

use crate::number;

/// How far the exponent is moved up.
const BIAS: i64 = 16383;

/// The digits that read back as the number these bits are. None where they are
/// no number: for an infinity, and for bits that no computation leaves.
pub(crate) fn digits(bits: u128) -> Option<String> {
    let mut context = ten_bytes().ok()?;
    let size = size_of(bits, &mut context)?;
    let found = shortest(&size, &mut context).ok()??;
    let sign = if bits >> 79 & 1 == 1 { "-" } else { "" };
    Some(format!("{sign}{found}"))
}

/// The numbers there are: of 64 bits, and of fewer for the smallest.
fn ten_bytes() -> Result<Context> {
    let mut context = Context::new(64)?;
    // One is 0.1 times two to the first here, so each is one more than usual.
    context.exponents = ExponentRange::new(3 - BIAS - 64, BIAS + 1)?;
    Ok(context)
}

/// The number that these bits are, without its sign.
fn size_of(bits: u128, context: &mut Context) -> Option<Float> {
    let (exponent, fraction) = ((bits >> 64) as i64 & 0x7fff, bits as u64);
    // The first bit is a one but for the numbers that are too small for that.
    if exponent == 0x7fff || (exponent != 0) != (fraction >> 63 == 1) {
        return None;
    }
    let size = scale(&Float::from(fraction), exponent.max(1) - BIAS - 63, context);
    Some(size.ok()?.0)
}

/// What a double says of the number, where that reads back as it, as `100.0`
/// reads better than `1E+2`. Or else no more digits than it takes.
fn shortest(size: &Float, context: &mut Context) -> Result<Option<String>> {
    let mut text = String::new();
    number::shortest(&mut text, size.to_f64(Round::Nearest));
    if reads_as(&text, size, context)? {
        return Ok(Some(text));
    }
    for count in 1..=21 {
        let text = written(&to_text(size, 10, Some(count), context)?.0);
        if reads_as(&text, size, context)? {
            return Ok(Some(text));
        }
    }
    Ok(None)
}

fn reads_as(text: &str, size: &Float, context: &mut Context) -> Result<bool> {
    let (read, rounded) = from_text(text, 10, context)?;
    let (read, _) = subnormalize(&read, rounded, context)?;
    Ok(read == *size)
}

/// As Python's `decimal` writes a number: with an exponent where the digits end
/// before the point, and where the number is below a millionth.
fn written(text: &Text) -> String {
    let (digits, before) = (&*text.digits, text.exponent);
    let count = digits.len() as i64;
    match before {
        -5..=0 => format!("0.{}{digits}", "0".repeat(-before as usize)),
        _ if before == count => format!("{digits}.0"),
        _ if (1..count).contains(&before) => {
            let (whole, part) = digits.split_at(before as usize);
            format!("{whole}.{part}")
        }
        _ => {
            let (first, rest) = digits.split_at(1);
            let point = if rest.is_empty() { "" } else { "." };
            format!("{first}{point}{rest}E{:+}", before - 1)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FIRST_BIT: u128 = 1 << 63;
    const ONE: u128 = 0x3fff << 64 | FIRST_BIT;
    const MINUS: u128 = 1 << 79;

    fn text(bits: u128) -> String {
        digits(bits).unwrap_or_default()
    }

    #[test]
    fn a_number_has_the_shortest_digits_that_read_back_as_it() {
        assert_eq!(text(0), "0.0");
        assert_eq!(text(MINUS), "-0.0");
        assert_eq!(text(ONE), "1.0");
        assert_eq!(text(ONE | MINUS), "-1.0");
        assert_eq!(text(0x3ffb_cccc_cccc_cccc_cccd), "0.1");
        assert_eq!(text(0x3ffd_aaaa_aaaa_aaaa_aaab), "0.33333333333333333334");
        assert_eq!(text(0x403e_ffff_ffff_ffff_ffff), "18446744073709551615.0");
        assert_eq!(text(0x403f << 64 | FIRST_BIT), "18446744073709551616.0");
        assert_eq!(text(0x4063 << 64 | FIRST_BIT), "1.2676506002282294015E+30");
        let all_digits_it_takes = "-1.19894652849532853945E+2527";
        assert_eq!(text(0xe0c9_dae3_df9c_5b50_7a36), all_digits_it_takes);
    }

    #[test]
    fn a_number_is_written_as_a_double_where_that_reads_back_as_it() {
        assert_eq!(text(0x4005_c800_0000_0000_0000), "100.0");
        assert_eq!(text(0x4034_8e1b_c9bf_0400_0000), "1e+16");
    }

    #[test]
    fn a_number_has_an_exponent_only_where_its_digits_need_one() {
        assert_eq!(text(0x4000_d555_5555_5555_5555), "3.3333333333333333333");
        let (small, smaller) = (0x3fec_dfb2_3b09_79b4_b02f, 0x3fe9_b2f4_fc07_9490_8cf2);
        assert_eq!(text(small), "0.0000033333333333333333334");
        assert_eq!(text(smaller), "3.3333333333333333333E-7");
    }

    #[test]
    fn a_number_at_the_end_of_what_there_is_has_digits_too() {
        let largest = 0x7ffe << 64 | u128::from(u64::MAX);
        assert_eq!(text(largest), "1.189731495357231765E+4932");
        let smallest_normal = 1 << 64 | FIRST_BIT;
        assert_eq!(text(smallest_normal), "3.3621031431120935063E-4932");
        assert_eq!(text(FIRST_BIT - 1), "3.362103143112093506E-4932");
        assert_eq!(text(0x1234_5678_9abc), "7.2962307793228E-4938");
        assert_eq!(text(1), "4E-4951");
    }

    #[test]
    fn what_is_no_number_has_no_digits() {
        let (infinity, not_a_number) = (0x7fff << 64 | FIRST_BIT, 0x7fff << 64 | 3 << 62);
        for bits in [infinity, infinity | MINUS, not_a_number] {
            assert_eq!(digits(bits), None);
        }
        // The first bit goes with an exponent, or neither is there.
        for bits in [0x4000 << 64 | 5, FIRST_BIT | 5] {
            assert_eq!(digits(bits), None);
        }
    }
}
