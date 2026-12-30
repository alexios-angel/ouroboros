//! What stays the same while the functions of a program are worked on.

use std::sync::OnceLock;

use ouro_core::number::Number;
use ouro_ir::{Runs, Signature};
use ouro_program::{Pointer, Program};
use rustc_hash::FxHashMap;

use crate::target::Target;

/// Where the jumps of a function go that jump to an address that is worked
/// out, by the address of each.
pub(crate) type Jumps = FxHashMap<u64, Vec<u64>>;

/// The library functions that never come back to who called them.
const NEVER_RETURN: [&str; 16] = [
    "_Exit",
    "_Unwind_Resume",
    "__assert_fail",
    "__chk_fail",
    "__cxa_rethrow",
    "__cxa_throw",
    "__fortify_fail",
    "__longjmp_chk",
    "__stack_chk_fail",
    "_exit",
    "abort",
    "exit",
    "longjmp",
    "pthread_exit",
    "quick_exit",
    "siglongjmp",
];

/// A program, its processor, and what is found of its functions.
pub(crate) struct Ground<'a> {
    pub program: &'a Program<'a>,
    pub target: &'a Target,
    pub functions: Functions,
}

impl Ground<'_> {
    /// What the program takes from another one at a place in memory.
    pub fn import_at(&self, slot: u64) -> Option<&str> {
        match self.program.pointer_at(slot)? {
            Pointer::Import(import) => Some(&import.name),
            Pointer::Address(_) => None,
        }
    }

    /// Whether a call through a place in memory comes back.
    pub fn returns_from(&self, slot: u64) -> bool {
        let name = self.import_at(slot);
        name.is_none_or(|name| NEVER_RETURN.binary_search(&name).is_err())
    }

    /// The number of `size` bytes that memory holds at an address for good.
    pub fn constant(&self, address: u64, size: u32) -> Option<Number> {
        if !self.program.segment_at(address)?.is_constant() {
            return None;
        }
        let word = u64::from(self.target.machine.pointer_size);
        let is_whole = address.is_multiple_of(word) && u64::from(size) == word;
        match self.program.pointer_at(address - address % word) {
            // The loader fills in the whole address.
            Some(Pointer::Address(held)) if is_whole => Some(Number::from(held)),
            Some(_) => None,
            None => self.number(self.program.bytes_at(address).get(..size as usize)?),
        }
    }

    /// The number that these bytes of memory are.
    fn number(&self, bytes: &[u8]) -> Option<Number> {
        if self.target.conventions.memory_bigendian {
            Number::try_from_be_slice(bytes)
        } else {
            Number::try_from_le_slice(bytes)
        }
    }

    /// Whether an address is in memory that the program may run.
    pub fn is_code(&self, address: u64) -> bool {
        let segment = self.program.segment_at(address);
        segment.is_some_and(|segment| segment.executable)
    }
}

/// A function to work on, and the program it is in.
#[derive(Clone, Copy)]
pub(crate) struct Job<'a> {
    /// Where the function starts.
    pub entry: u64,
    /// Where its computed jumps go, as far as anybody knows.
    pub jumps: &'a Jumps,
    pub ground: &'a Ground<'a>,
}

/// What is found of a function, for those that call it.
#[derive(Clone, Debug)]
pub(crate) struct Found {
    /// What it takes and gives. None where the function could not be read.
    pub signature: Option<Signature>,
    /// Which registers a call of it may leave changed, where that is known.
    pub overwrites: Option<Runs>,
    /// Whether it comes back to who called it.
    pub returns: bool,
}

/// The functions of a program, and what is found of each.
#[derive(Default)]
pub(crate) struct Functions {
    /// Where each starts, the lowest first.
    starts: Vec<u64>,
    found: Vec<OnceLock<Box<Found>>>,
}

impl Functions {
    /// The functions that start at these addresses, with nothing found yet.
    pub fn new(mut starts: Vec<u64>) -> Self {
        starts.sort_unstable();
        starts.dedup();
        let found = starts.iter().map(|_| OnceLock::new()).collect();
        Self { starts, found }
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

    /// What is found of the function that starts at an address.
    pub fn found(&self, address: u64) -> Option<&Found> {
        let found = self.found[self.index_of(address)?].get()?;
        Some(found)
    }

    /// Say what is found of a function. Only the first word on it counts.
    pub fn tell(&self, index: usize, found: Found) {
        let _ = self.found[index].set(Box::new(found));
    }

    /// Whether a call of the function at an address comes back, as far as
    /// anybody knows.
    pub fn comes_back(&self, address: u64) -> bool {
        self.found(address).is_none_or(|found| found.returns)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn those_that_never_return_are_in_order() {
        assert!(NEVER_RETURN.is_sorted());
    }

    #[test]
    fn the_first_word_on_a_function_counts() {
        let functions = Functions::new(vec![32, 16, 32]);
        assert_eq!(functions.starts(), [16, 32]);
        assert!(functions.comes_back(32) && functions.comes_back(33));
        let found = |returns| Found {
            signature: None,
            overwrites: None,
            returns,
        };
        functions.tell(1, found(false));
        functions.tell(1, found(true));
        assert!(!functions.comes_back(32));
        assert!(functions.comes_back(16) && !functions.is_start(17));
    }
}
