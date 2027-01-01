//! Which object an address is of that lies where one ends and the next begins.
//!
//! A copy of `length` bytes to `line` may end with the last eight of them, which
//! go to `line + length - 8`. Code works that out as `(line - 8) + length`, and
//! where `line - 8` is there lies another object. Counted from that one, the C
//! would write past its end.

use super::{Look, Read, direct_access};
use crate::Stop;
use crate::frame_sums::adds_length;
use crate::function::ValueId;
use ouro_core::Opcode::IntAdd;

impl Look<'_> {
    /// Where the object would begin of which the last bytes are read or written,
    /// if its length is added to the address: as far after that as there are
    /// bytes. None for a reader that does anything else with the address.
    pub(super) fn begins_after(&self, read: Read) -> Result<Option<i64>, Stop> {
        let Read { by, offset } = read;
        let op = &self.function[by.op];
        if op.kind != IntAdd {
            return Ok(None);
        }
        let (sum, address) = (self.function.result(by.op), op.operands[by.index as usize]);
        let Some(width) = self.width_at(sum)? else {
            return Ok(None);
        };
        let is_length = adds_length(self.function, (sum, address), width)?;
        Ok(is_length.then(|| offset.saturating_add(width)))
    }

    /// How many bytes are read or written at an address at once. None if that is
    /// not always as many, or if anything else is done with the address.
    fn width_at(&self, address: ValueId) -> Result<Option<i64>, Stop> {
        let readers = self.function.readers(address);
        let widths = readers.map(|reader| direct_access(self.function, reader));
        let mut widths = widths.collect::<Result<Vec<_>, Stop>>()?;
        widths.dedup();
        let width = widths.pop().flatten().map(i64::from);
        Ok(width.filter(|_| widths.is_empty()))
    }
}
