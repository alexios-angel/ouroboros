//! The value sets of a function: what each register and stack slot can hold,
//! without following paths, and from that where its computed jumps can go.
//!
//! A value is a set of numbers, listed while they are few and as a strided
//! interval once they are not, in one of two regions: plain numbers, or
//! offsets from the stack pointer the function was entered with. A branch
//! narrows what it tested on each way out, which is what bounds the index of
//! a jump table.
//!
//! A solve has four parts:
//!
//! 1. [`graph`] holds the function's p-code as nodes, and orders them.
//! 2. `engine` carries states from node to node until nothing changes.
//! 3. `step` is what one operation does to a state. It reads places
//!    (`reads`) and works out what a computation makes of sets
//!    (`arithmetic`, which asks [`ouro_core::evaluate`] number by number).
//! 4. `branches` is what a branch taken one way says of what it tested.
//!
//! [`vsa`] puts them together and answers where each computed jump can go.
//!
//! [`Pointers`] is a question about the data of the whole program: which
//! addresses it may hold.
//!
//! # What there is no room for
//!
//! A plain number is a `u128`, as wide as a register of sixteen bytes, and an
//! offset from the stack pointer is an `i128`. Of a place that would hold a
//! wider number, and of an address that 64 bits do not hold, nothing is
//! known. That is always a right answer, and only makes the next one less
//! exact.
//!
//! Nothing here knows about Python objects. The `ouro-python` crate wraps
//! this one for the interpreter.

#![forbid(unsafe_code)]

mod arithmetic;
mod branches;
mod engine;
pub mod graph;
mod pointers;
mod reads;
pub mod state;
mod step;
#[cfg(test)]
mod testing;
pub mod value_set;
pub mod vsa;

pub use graph::{Graph, Point};
pub use pointers::Pointers;
pub use state::{Comparison, Key, STACK, Same, State, Test, Tested};
pub use value_set::{Plain, Single, Stack, ValueSet};
pub use vsa::{Program, Solved, Told, ValueSets};

/// Why a function could not be solved.
#[derive(Clone, Copy, Debug, PartialEq, Eq, thiserror::Error)]
pub enum Stop {
    /// What was given is not the graph of a function, for this reason.
    #[error("not the graph of a function: {0}")]
    Malformed(&'static str),
    /// The program was asked something, and could not answer.
    #[error("the program could not answer")]
    Unanswered,
}

/// All ones in the low `size` bytes, when a plain number has as many.
pub(crate) fn mask(size: u32) -> Option<u128> {
    match size {
        0..16 => Some((1 << (8 * size)) - 1),
        16 => Some(u128::MAX),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_mask_reaches_as_far_as_a_plain_number_does() {
        assert_eq!([0, 1, 15].map(mask), [0, 0xFF, u128::MAX >> 8].map(Some));
        assert_eq!([16, 17].map(mask), [Some(u128::MAX), None]);
    }
}
