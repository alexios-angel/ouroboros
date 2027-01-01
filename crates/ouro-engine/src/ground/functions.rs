//! The functions of a program, and what is found of each while they are worked
//! on.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::OnceLock;
use std::sync::atomic::{AtomicUsize, Ordering};

use ouro_ir::{Reached, Runs, Signature};
use ouro_tree::Prototype;
use rustc_hash::FxHashSet;

/// What is found of a function, for those that call it.
#[derive(Clone, Default, Debug)]
pub(crate) struct Found {
    /// What it takes and gives. None where the function could not be read.
    pub signature: Option<Signature>,
    /// The types of what it takes and gives, as its C has them.
    pub prototype: Option<Prototype>,
    /// Which registers a call of it may leave changed, where that is known.
    pub overwrites: Option<Runs>,
    /// What it uses of what each parameter leads to, where that is known.
    pub reaches: Option<Vec<Reached>>,
}

/// The functions of a program, and what is found of each.
#[derive(Default)]
pub(crate) struct Functions {
    /// Where each starts, the lowest first.
    starts: Vec<u64>,
    found: Vec<OnceLock<Box<Found>>>,
    /// Those that never come back to who called them.
    ends: FxHashSet<u64>,
    /// How many steps failed on one of them.
    failed: AtomicUsize,
}

impl Functions {
    /// The functions that start at these addresses, with nothing found yet.
    pub fn new(mut starts: Vec<u64>) -> Self {
        starts.sort_unstable();
        starts.dedup();
        let found = starts.iter().map(|_| OnceLock::new()).collect();
        Self {
            starts,
            found,
            ends: FxHashSet::default(),
            failed: AtomicUsize::new(0),
        }
    }

    /// Add functions that start at these addresses.
    #[expect(clippy::stable_sort_primitive, reason = "it merges what is in order")]
    pub fn add(&mut self, starts: &[u64]) {
        self.starts.extend(starts);
        self.starts.sort();
        self.starts.dedup();
        self.found.resize_with(self.starts.len(), OnceLock::new);
    }

    /// Do a step on one of them. A fault in it does not stop the work on the
    /// others, but it is counted.
    pub fn step<Given>(&self, work: impl FnOnce() -> Given) -> Option<Given> {
        let given = catch_unwind(AssertUnwindSafe(work)).ok();
        if given.is_none() {
            self.failed.fetch_add(1, Ordering::Relaxed);
        }
        given
    }

    /// How many steps failed on one of them.
    pub fn failed(&self) -> usize {
        self.failed.load(Ordering::Relaxed)
    }

    pub fn starts(&self) -> &[u64] {
        &self.starts
    }

    /// The number of the function that starts at an address.
    pub fn index_of(&self, address: u64) -> Option<usize> {
        self.starts.binary_search(&address).ok()
    }

    pub fn is_start(&self, address: u64) -> bool {
        self.index_of(address).is_some()
    }

    /// Where the first function starts that comes after an address.
    pub fn next_start(&self, address: u64) -> Option<u64> {
        let next = self.starts.partition_point(|start| *start <= address);
        self.starts.get(next).copied()
    }

    /// What is found of the function that starts at an address.
    pub fn found(&self, address: u64) -> Option<&Found> {
        let found = self.found[self.index_of(address)?].get()?;
        Some(found)
    }

    /// The same, of one of the functions that `calls` names, the lowest address
    /// first.
    pub fn found_of(&self, calls: &[u64], address: u64) -> Option<&Found> {
        calls.binary_search(&address).ok()?;
        self.found(address)
    }

    /// Say what is found of a function. Only the first word on it counts.
    pub fn tell(&self, index: usize, found: Found) {
        let _ = self.found[index].set(Box::new(found));
    }

    /// Whether a call of the function at an address comes back, as far as
    /// anybody knows.
    pub fn comes_back(&self, address: u64) -> bool {
        !self.ends.contains(&address)
    }

    /// Say of some functions that they never come back.
    pub fn end_with(&mut self, ends: &FxHashSet<u64>) {
        self.ends.extend(ends);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn functions_can_be_added() {
        let mut functions = Functions::new(vec![16, 48]);
        functions.add(&[32, 16, 64, 8, 40, 32]);
        assert_eq!(functions.starts(), [8, 16, 32, 40, 48, 64]);
        assert!(functions.found(48).is_none());
    }

    #[test]
    fn a_step_that_fails_is_counted() {
        let functions = Functions::new(vec![16]);
        assert_eq!((functions.step(|| 3), functions.failed()), (Some(3), 0));
        assert_eq!(functions.step(|| -> u8 { panic!("a fault") }), None);
        assert_eq!(functions.failed(), 1);
    }

    #[test]
    fn a_function_comes_back_as_long_as_nobody_says_no() {
        let mut functions = Functions::new(vec![16, 32]);
        functions.end_with(&std::iter::once(32).collect());
        assert!(functions.comes_back(16) && functions.comes_back(33));
        assert!(!functions.comes_back(32));
    }

    #[test]
    fn the_first_word_on_a_function_counts() {
        let functions = Functions::new(vec![32, 16, 32]);
        assert_eq!(functions.starts(), [16, 32]);
        let found = |params| Found {
            signature: Some(Signature {
                params,
                ..Signature::default()
            }),
            ..Found::default()
        };
        functions.tell(1, found(3));
        functions.tell(1, found(4));
        let said = functions.found(32).unwrap().signature.as_ref();
        assert_eq!(said.unwrap().params, 3);
        assert!(functions.found(16).is_none() && !functions.is_start(17));
    }
}
