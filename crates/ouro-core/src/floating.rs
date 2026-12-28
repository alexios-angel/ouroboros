//! Floating-point numbers, held as the bits the processor holds them in.

/// How far the exponent of the x87's ten bytes is moved up.
const EXTENDED_BIAS: i32 = 16383;

/// The number that `size` bytes stand for, as a double: IEEE single and
/// double, and the x87's ten bytes. One out of a double's reach is an
/// infinity. None for a size nobody reads as a number.
#[must_use]
pub fn decode(bits: u128, size: u32) -> Option<f64> {
    match size {
        4 => Some(f64::from(f32::from_bits(bits as u32))),
        8 => Some(f64::from_bits(bits as u64)),
        10 => Some(extended(bits)),
        _ => None,
    }
}

fn extended(bits: u128) -> f64 {
    let (exponent, fraction) = ((bits >> 64) as i32 & 0x7fff, bits as u64);
    let size = if exponent == 0x7fff {
        if fraction << 1 == 0 {
            f64::INFINITY
        } else {
            f64::NAN
        }
    } else if fraction == 0 {
        0.0
    } else {
        // The sum of the halves rounds, as a double has fewer bits.
        // ponytail: below about 1e-289 the power of two is itself a zero, and
        // so is the number; scale in two steps once somebody asks for less.
        let halves = [fraction >> 32, fraction & 0xffff_ffff].map(|half| f64::from(half as u32));
        let whole = halves[0] * 2_f64.powi(32) + halves[1];
        whole * 2_f64.powi(exponent.max(1) - EXTENDED_BIAS - 63)
    };
    if bits >> 79 & 1 == 1 { -size } else { size }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Say which number, to its last bit, the bits of a size stand for.
    fn check(bits: u128, size: u32, number: f64) {
        let found = decode(bits, size).map(f64::to_bits);
        assert_eq!(found, Some(number.to_bits()), "{bits:x}");
    }

    #[test]
    fn each_width_is_read_as_the_processor_reads_it() {
        check(0xbf80_0000, 4, -1.0);
        check(0x3fe0_0000_0000_0000, 8, 0.5);
        check(0x4000_c000_0000_0000_0000, 10, 3.0);
        check(0xbfff_8000_0000_0000_0000, 10, -1.0);
        check(0x7fff_8000_0000_0000_0000, 10, f64::INFINITY);
        // More bits than a double has room for are rounded to its nearest.
        check(0x3fff_ffff_ffff_ffff_ffff, 10, 2.0);
        check(0x3fff_8000_0000_0000_0400, 10, 1.0);
        assert!(decode(0x7ff8_0000_0000_0000, 8).is_some_and(f64::is_nan));
        assert!(decode(0x7fff_c000_0000_0000_0000, 10).is_some_and(f64::is_nan));
        assert_eq!(decode(0, 2), None);
    }

    #[test]
    fn ten_bytes_out_of_reach_of_a_double_are_nothing_or_an_infinity() {
        check(0x7ffe_8000_0000_0000_0000, 10, f64::INFINITY);
        check(0x0001_8000_0000_0000_0000, 10, 0.0);
        check(0x8000_0000_0000_0000_0000, 10, -0.0);
    }
}
