//! What a call of a function may leave changed.

use std::collections::BTreeSet;

use rustc_hash::FxHashMap;

use super::{joined, stop_of};
use crate::Stop;
use crate::calls::Calls;
use crate::conventions::Conventions;
use crate::function::Function;
use crate::kinds::{Kind, NO_PCODE, Pcode};
use crate::place::{Place, Runs};

/// What a call of each function may leave changed, by where the function
/// starts. `None` where that is not known: then it is every register the
/// convention does not have it keep.
pub(crate) type Changes = FxHashMap<u64, Option<Runs>>;

/// The finding of what a call of a function may leave changed: what it
/// writes, and what those it calls do.
pub(crate) struct Overwriting {
    /// Where the function starts.
    entry: u64,
    /// The space the registers are in.
    register: Option<u32>,
    changes: Changes,
    /// The bytes known to be written.
    told: BTreeSet<(u64, u64)>,
    /// Whether all it writes is known.
    pub whole: bool,
}

impl Overwriting {
    /// For the function that starts at `entry`.
    pub(crate) fn of(conventions: &Conventions, entry: u64) -> Self {
        Self {
            entry,
            register: conventions.register,
            changes: Changes::default(),
            told: BTreeSet::new(),
            whole: true,
        }
    }

    /// The function writes a place.
    pub(crate) fn write(&mut self, place: Place) -> Result<(), Stop> {
        if Some(place.space) == self.register {
            self.told.insert((place.offset, stop_of(place)?));
        }
        Ok(())
    }

    /// The function calls another, which is asked for what it leaves changed
    /// the first time.
    pub(crate) fn call(&mut self, target: u64, calls: &mut dyn Calls) -> Result<(), Stop> {
        if target != self.entry && !self.changes.contains_key(&target) {
            let runs = calls.overwrites(target)?;
            self.whole &= runs.is_some();
            self.told.extend(runs.iter().flatten());
            self.changes.insert(target, runs);
        }
        Ok(())
    }

    /// What a call of each function may leave changed, this one among them.
    pub(crate) fn done(mut self) -> Changes {
        let runs = self.whole.then(|| joined(self.told, true));
        self.changes.insert(self.entry, runs);
        self.changes
    }
}

/// What a call of each function this one calls may leave changed, as `calls`
/// tells it, and what a call of this one may, which starts at `entry`.
pub(crate) fn overwritten(
    function: &Function,
    conventions: &Conventions,
    entry: u64,
    calls: &mut dyn Calls,
) -> Result<Changes, Stop> {
    let mut found = Overwriting::of(conventions, entry);
    let ops = function
        .blocks_in_order()
        .flat_map(|block| function.ops_of(block));
    for op in ops {
        match &function[op].kind {
            Kind::Pcode(Pcode::Write { varnode }) => found.write(*varnode)?,
            Kind::Pcode(Pcode::Call { target, .. }) => found.call(*target, calls)?,
            Kind::Pcode(Pcode::CallInd { .. }) => found.whole = false,
            Kind::Pcode(Pcode::BranchInd { .. }) => {
                found.whole &= !function[op].successors.is_empty();
            }
            Kind::Pcode(Pcode::CallOther { userop }) => found.whole &= &**userop != NO_PCODE,
            _ => {}
        }
    }
    Ok(found.done())
}

/// `_leaves`: whether a register is known to be after a call of `target` what
/// it was before.
pub(crate) fn leaves(target: Option<u64>, place: Place, changes: &Changes) -> bool {
    let runs = target.and_then(|target| changes.get(&target)?.as_ref());
    runs.is_some_and(|runs| {
        runs.iter()
            .all(|(start, stop)| u128::from(*start) >= place.end() || place.offset >= *stop)
    })
}
