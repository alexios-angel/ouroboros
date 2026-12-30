//! Where functions start and end, by the table that tells how to leave each of
//! them while it runs. A program keeps it even when every name is taken out,
//! because exceptions need it.

use gimli::{BaseAddresses, CieOrFde, EhFrame, RunTimeEndian, UnwindSection};
use object::{Endian, Endianness};

/// The start and the end of each function that a table of the form of
/// `.eh_frame` names, in its order.
///
/// `word` is how many bytes an address has. Nothing is loaded by this table,
/// so a program runs with a broken one: what comes after the break is left out.
pub(crate) fn functions<'a>(
    table: &'a [u8],
    endian: Endianness,
    word: u8,
    bases: &'a BaseAddresses,
) -> impl Iterator<Item = (u64, u64)> + 'a {
    let endian = if endian.is_big_endian() {
        RunTimeEndian::Big
    } else {
        RunTimeEndian::Little
    };
    let mut frame = EhFrame::new(table, endian);
    frame.set_address_size(word);
    let mut entries = frame.entries(bases);
    let entries = std::iter::from_fn(move || entries.next().ok().flatten());
    entries.filter_map(|entry| {
        let CieOrFde::Fde(part) = entry else {
            return None;
        };
        let function = part.parse(EhFrame::cie_from_offset).ok()?;
        (function.len() > 0).then(|| (function.initial_address(), function.end_address()))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_table_is_read_as_far_as_it_goes() {
        let number = |value: u32| value.to_le_bytes();
        // What the entries share: how long it is, that it is no entry, and how
        // an entry is written. It says nothing of how wide an address is.
        let shared = [number(12), number(0), *b"\x01\0\x01\x7c", *b"\x08\0\0\0"];
        // An entry: how long it is, how far back the shared part is, and where
        // a function starts and how long that is.
        let entry = |back, start, length| [12, back, start, length].map(number);
        let whole = entry(20, 0x1000, 0x10);
        let empty = entry(36, 0x2000, 0);
        let cut = entry(52, 0x3000, 0x10);
        let table = [shared, whole, empty, cut].concat().concat();
        let table = &table[..table.len() - 1];
        let bases = BaseAddresses::default();
        let found = functions(table, Endianness::Little, 4, &bases);
        assert_eq!(found.collect::<Vec<_>>(), [(0x1000, 0x1010)]);
    }
}
