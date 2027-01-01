//! What a call does to the variables of the function it is in.

use std::ops::Range;

use fixedbitset::FixedBitSet;

use super::variables::Variables;
use crate::conventions::Conventions;
use crate::place::Place;
use crate::ssa::{Changes, leaves};

/// What the calls of one function do.
pub(super) struct Effect {
    /// The variables of which nothing is known after the call.
    pub lost: FixedBitSet,
    /// The registers for results that the call sets, by their numbers among
    /// the places.
    pub sets: Vec<u32>,
    /// The registers it may be passed something in, by their numbers as well.
    pub reads: Vec<u32>,
    /// Whether it surely gives back a floating-point number.
    pub gives_real: bool,
}

/// Whether a callee may overwrite a variable that is not for a result. One
/// that only shares bytes with a result keeps the others.
fn may_be_lost(place: Place, conventions: &Conventions) -> bool {
    let results = &conventions.results;
    Some(place.space) == conventions.register
        && !conventions.keeps(place)
        && !results.iter().any(|result| place.overlaps(*result))
}

impl Effect {
    /// What a call of `target` does, or one of an address that was worked
    /// out. `results` are the numbers of the registers for results.
    pub(super) fn of(
        target: Option<u64>,
        (variables, results): (&Variables, Range<u32>),
        (conventions, changes): (&Conventions, &Changes),
    ) -> Self {
        let mut lost = FixedBitSet::with_capacity(variables.whole.len());
        for (variable, place) in variables.whole.iter().enumerate() {
            if may_be_lost(*place, conventions) && !leaves(target, *place, changes) {
                lost.insert(variable);
            }
        }
        let sets = results.zip(&conventions.results);
        let sets = sets.filter(|(_, place)| !leaves(target, **place, changes));
        Self {
            lost,
            sets: sets.map(|(number, _)| number).collect(),
            reads: Vec::new(),
            gives_real: false,
        }
    }
}
