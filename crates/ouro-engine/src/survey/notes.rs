//! Whom a new finding about a program concerns.
//!
//! The first look goes in rounds. Each asks in whose code a new function
//! starts, and who calls one that never comes back. Most programs are done in
//! a few rounds, and then it is quickest to go through all functions for that.
//! But where each function is only called by the last one that was found, there
//! are as many rounds as functions. So after some rounds it is noted who calls
//! whom, and where whose code is.

use std::collections::{BTreeMap, BTreeSet};

use rustc_hash::FxHashSet;

use crate::maker::Look;

/// Addresses, the lowest first, each with a function that it is noted for.
type Noted = BTreeSet<(u64, u64)>;

/// Who calls whom, and where whose code is. What was noted of a function stays
/// when that is looked at again, so who asks has to look whether it still holds.
#[derive(Default)]
pub(super) struct Notes {
    /// Who is called, each time with one that does so.
    called: Noted,
    /// Where pieces of code start, each with whose it is. Those of about one
    /// length are together, from 64 up to 127 bytes at 6: behind a short one
    /// nobody has to look as far back as behind the longest.
    pieces: BTreeMap<u32, Noted>,
}

impl Notes {
    /// Note what was found of a function.
    pub fn add(&mut self, entry: u64, look: &Look) {
        let calls = look.passed.calls.iter();
        self.called.extend(calls.map(|call| (call.0, entry)));
        for piece in &look.pieces {
            let length = piece.end.saturating_sub(piece.start);
            if let Some(power) = length.checked_ilog2() {
                let alike = self.pieces.entry(power).or_default();
                alike.insert((piece.start, entry));
            }
        }
    }

    /// Who calls one of these functions.
    pub fn callers(&self, called: &FxHashSet<u64>) -> Vec<u64> {
        let of = |called: &u64| self.called.range((*called, 0)..=(*called, u64::MAX));
        called
            .iter()
            .flat_map(of)
            .map(|(_, caller)| *caller)
            .collect()
    }

    /// Who has code at one of these addresses, and a few that have some shortly
    /// before it.
    pub fn around(&self, addresses: &[u64]) -> Vec<u64> {
        let pieces = addresses.iter().flat_map(|address| {
            self.pieces.iter().flat_map(|(power, alike)| {
                let longest = u64::MAX >> (u64::BITS - 1 - power);
                let first = address.saturating_sub(longest);
                alike.range((first, 0)..=(*address, u64::MAX))
            })
        });
        pieces.map(|(_, owner)| *owner).collect()
    }
}

#[cfg(test)]
mod tests {
    use std::ops::Range;

    use super::*;

    /// A thousand pieces of code, one after another, and one that goes over all
    /// of them.
    fn pieces() -> Vec<Range<u64>> {
        let (mut pieces, mut end) = (Vec::new(), 0);
        for one in 0..1000 {
            let start = end;
            end += 1 + one * 7919 % 300;
            pieces.push(start..end);
        }
        pieces.push(0..end);
        pieces
    }

    #[test]
    fn few_are_asked_besides_those_with_code_at_an_address() {
        let (pieces, mut notes) = (pieces(), Notes::default());
        for (entry, piece) in (0..).zip(&pieces) {
            let look = Look {
                pieces: vec![piece.clone()],
                ..Look::default()
            };
            notes.add(entry, &look);
        }
        for address in pieces[1000].clone().step_by(41) {
            let found = notes.around(&[address]);
            let has_it = |entry: &&u64| pieces[**entry as usize].contains(&address);
            assert_eq!(found.iter().filter(has_it).count(), 2);
            assert!(found.len() <= 3 * notes.pieces.len(), "{found:?}");
        }
    }
}
