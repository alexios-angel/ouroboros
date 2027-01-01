//! The registers and temporaries of a function as variables.
//!
//! Places that share a byte are parts of one variable, which is all the bytes
//! they have together.

use crate::conventions::Conventions;
use crate::place::Place;

/// Some of the bytes of a variable.
#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub(super) struct Part {
    /// The variable, by its number.
    pub of: usize,
    /// How many bytes of the variable are less significant than these.
    pub below: u32,
    /// How many bytes these are.
    pub size: u32,
}

/// The variables that some places are parts of.
pub(super) struct Variables {
    /// The bytes of each, in the order a block takes its arguments in.
    pub whole: Vec<Place>,
    /// The part that each of the places is, by the place's number.
    pub parts: Vec<Part>,
}

/// No value has as many bytes.
const TOO_MANY: u32 = 1 << 27;

/// What sorts a place among the others. None for a place that is no register
/// and no temporary, or has no byte, or too many.
fn key(place: Place, conventions: &Conventions) -> Option<(u32, u64, u32)> {
    let holds = [conventions.register, conventions.unique].contains(&Some(place.space));
    let ordinary = holds && place.size != 0 && place.stop().is_some();
    conventions.sort_key(place).ok().filter(|_| ordinary)
}

impl Variables {
    /// None when one of the places can't be part of a variable.
    pub(super) fn of(places: &[Place], conventions: &Conventions) -> Option<Self> {
        let mut sorted = Vec::with_capacity(places.len());
        for (number, place) in places.iter().enumerate() {
            sorted.push((key(*place, conventions)?, number));
        }
        sorted.sort_unstable();
        let mut parts = vec![Part::default(); places.len()];
        let mut whole: Vec<Place> = Vec::new();
        for (_, number) in sorted {
            let place = places[number];
            match whole.last_mut().filter(|last| last.overlaps(place)) {
                // Its first byte is no less, as they are in order.
                Some(last) => {
                    let size = last.end().max(place.end()) - u128::from(last.offset);
                    last.size = u32::try_from(size).ok()?;
                }
                None => whole.push(place),
            }
            parts[number].of = whole.len() - 1;
        }
        if whole.iter().any(|whole| whole.size >= TOO_MANY) {
            return None;
        }
        for (part, place) in parts.iter_mut().zip(places) {
            let whole = whole[part.of];
            part.size = place.size;
            part.below = if conventions.bigendian {
                (whole.end() - place.end()) as u32
            } else {
                (place.offset - whole.offset) as u32
            };
        }
        Some(Self { whole, parts })
    }

    /// The bytes of a part, a bit for each byte of its variable. None where the variable
    /// has more than a number has bits.
    pub(super) fn bytes(&self, part: Part) -> Option<u64> {
        let size = self.whole[part.of].size;
        (size <= u64::BITS).then(|| u64::MAX >> (u64::BITS - part.size) << part.below)
    }

    /// Whether a part is the whole variable.
    pub(super) fn is_whole(&self, part: Part) -> bool {
        self.whole[part.of].size == part.size
    }
}
