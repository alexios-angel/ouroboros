//! Reading numbers out of instruction bytes.
//!
//! Bytes past the end of the data read as zero, as the padded slices of the
//! Python do. No number here is wider than eight bytes: `sleigh/image.py`
//! refuses a language that would need more.

/// `count` bytes from `start`, most significant first.
pub(crate) fn big_endian(data: &[u8], start: usize, count: usize) -> u64 {
    debug_assert!(count <= 8);
    match eight_bytes(data, start, count) {
        // Read all eight at once, and drop those that were not asked for.
        Some(eight) => u64::from_be_bytes(eight)
            .checked_shr(8 * (8 - count as u32))
            .unwrap_or(0),
        None => {
            (start..start + count).fold(0, |number, at| (number << 8) | u64::from(byte(data, at)))
        }
    }
}

/// `count` bytes from `start`, least significant first.
pub(crate) fn little_endian(data: &[u8], start: usize, count: usize) -> u64 {
    debug_assert!(count <= 8);
    match eight_bytes(data, start, count) {
        Some(eight) => u64::from_le_bytes(eight) & low_bytes(count),
        None => (0..count).fold(0, |number, place| {
            number | (u64::from(byte(data, start + place)) << (8 * place))
        }),
    }
}

/// The eight bytes from `start`, when `count` is at most eight and all eight
/// are there. This is the usual case, and reading them at once is the faster way.
fn eight_bytes(data: &[u8], start: usize, count: usize) -> Option<[u8; 8]> {
    if count > 8 {
        return None;
    }
    data.get(start..)?.first_chunk().copied()
}

/// A mask over the low `count` bytes of a number, for a count up to eight.
fn low_bytes(count: usize) -> u64 {
    if count >= 8 {
        u64::MAX
    } else {
        (1 << (8 * count)) - 1
    }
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
    fn both_ways_of_reading_agree() {
        // Sixteen bytes: reads that start in the first nine take all eight
        // bytes at once, and later ones go byte by byte.
        let data: Vec<u8> = (1..=16).collect();
        for start in 0..20 {
            for count in 0..=8 {
                let slowly_big = (start..start + count)
                    .fold(0, |number, at| (number << 8) | u64::from(byte(&data, at)));
                let slowly_little = (0..count).fold(0, |number, place| {
                    number | (u64::from(byte(&data, start + place)) << (8 * place))
                });
                assert_eq!(big_endian(&data, start, count), slowly_big);
                assert_eq!(little_endian(&data, start, count), slowly_little);
            }
        }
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
