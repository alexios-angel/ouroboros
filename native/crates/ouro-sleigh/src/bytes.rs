//! Reading numbers out of instruction bytes.
//!
//! Bytes past the end of the data read as zero, as the padded slices of the
//! Python do. No number here is wider than eight bytes: `sleigh/image.py`
//! refuses a language that would need more.

/// `count` bytes from `start`, most significant first.
pub(crate) fn big_endian(data: &[u8], start: usize, count: usize) -> u64 {
    debug_assert!(count <= 8);
    (start..start + count).fold(0, |number, at| (number << 8) | u64::from(byte(data, at)))
}

/// `count` bytes from `start`, least significant first.
pub(crate) fn little_endian(data: &[u8], start: usize, count: usize) -> u64 {
    debug_assert!(count <= 8);
    (0..count).fold(0, |number, place| {
        number | (u64::from(byte(data, start + place)) << (8 * place))
    })
}

fn byte(data: &[u8], at: usize) -> u8 {
    data.get(at).copied().unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_in_both_orders() {
        let data = [0x12, 0x34, 0x56];
        assert_eq!(big_endian(&data, 0, 2), 0x1234);
        assert_eq!(little_endian(&data, 0, 2), 0x3412);
    }

    #[test]
    fn bytes_past_the_end_are_zero() {
        let data = [0x12, 0x34];
        // Big-endian padding lands in the low bytes, little-endian in the high ones.
        assert_eq!(big_endian(&data, 1, 3), 0x34_0000);
        assert_eq!(little_endian(&data, 1, 3), 0x34);
        assert_eq!(big_endian(&data, 9, 4), 0);
    }
}
