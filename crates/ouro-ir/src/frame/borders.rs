//! Which object an address is of that lies where one ends and the next begins.
//!
//! A copy of `length` bytes to `line` may end with the last eight of them, which
//! go to `line + length - 8`. Code works that out as `(line - 8) + length`, and
//! where `line - 8` is there lies another object. Counted from that one, the C
//! would write past its end.
//!
//! And no object begins at an address that is only held against others. It may be
//! `line + sizeof line`, where a pointer has to stop, and then something else lies
//! there. Or it is the middle of an object: a C++ string asks of its pointer
//! whether that leads to the few bytes in the string itself.

use rustc_hash::FxHashSet;

use super::began::Beginnings;
use super::{Look, Read, direct_access};
use crate::Stop;
use crate::frame_sums::{adds_length, is_number};
use crate::function::ValueId;
use crate::inputs::at;
use crate::kinds::Kind;
use ouro_core::Opcode::{IntAdd, IntEqual, IntLess, IntLessEqual, IntNotEqual, IntSub};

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

    /// Whether an address is only held against others, by these readers and by all
    /// that they hand it on to. Nobody uses anything that would be there then.
    pub(super) fn is_held_against(
        &self,
        reads: &[Read],
        began: &mut Beginnings,
    ) -> Result<bool, Stop> {
        let mut readers = reads.to_vec();
        let mut handed = FxHashSet::default();
        while let Some(read) = readers.pop() {
            let one = self.function.handed_on_as(read.by);
            if one.is_none() && !self.compares(read, began)? {
                return Ok(false);
            }
            let new = one.filter(|one| handed.insert(*one)).into_iter();
            let others = new.flat_map(|one| self.function.readers(one));
            readers.extend(others.map(|by| Read { by, ..read }));
        }
        Ok(true)
    }

    /// Whether a reader asks which of two addresses comes first, or how far apart
    /// they are. Who adds that to a third one goes on to where the address leads.
    /// And where a pointer comes back to that began after it, an array begins.
    fn compares(&self, Read { by, offset }: Read, began: &mut Beginnings) -> Result<bool, Stop> {
        let op = &self.function[by.op];
        let is_number = match op.kind {
            Kind::Compute(IntEqual | IntNotEqual | IntLess | IntLessEqual) => true,
            Kind::Compute(IntSub) => is_number(self.function, self.function.result(by.op))?,
            _ => return Ok(false),
        };
        let other = at(&op.operands, usize::from(by.index == 0))?;
        let began = self.walked_from(other, began)?;
        Ok(is_number && began.is_none_or(|began| began <= offset))
    }
}
