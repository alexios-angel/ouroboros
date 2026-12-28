//! The value sets of `ouro`'s analysis, compiled.
//!
//! This crate is a *twin* of the Python in `src/ouroboros/analysis/vsa.py`
//! and of the worklist engine it runs on (`analysis/dataflow/engine.py`, with
//! the order `analysis/dataflow/graph.py` gives the nodes). It repeats what
//! they do, step for step, and must leave the same state before every node of
//! every function. The Python stays the reference. When the two disagree the
//! Rust is wrong.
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
//! # What is left to the Python
//!
//! Python's integers have no widest. A plain number here is a `u128`, as
//! wide as a sixteen-byte register, and an offset from the stack pointer is
//! an `i128`. Wherever the reference would hold a wider number, or would
//! fail, this crate does not guess: it stops with a [`Stop`], and the caller
//! runs the Python on that function instead. So the crate is free to be
//! simple, and is still exact.
//!
//! Nothing here knows about Python objects. The `ouro-python` crate wraps
//! this one for the interpreter.

#![forbid(unsafe_code)]

mod arithmetic;
mod branches;
mod engine;
pub mod graph;
mod reads;
pub mod state;
mod step;
#[cfg(test)]
mod testing;
pub mod value_set;
pub mod vsa;

pub use graph::{Graph, Point};
pub use state::{Comparison, Key, STACK, Same, State, Test, Tested};
pub use value_set::{Plain, Single, Stack, ValueSet};
pub use vsa::{Program, Solved, Told, ValueSets};

/// Why the twin leaves a function to the Python, in words.
#[derive(Clone, Copy, Debug, PartialEq, Eq, thiserror::Error)]
#[error("left to the Python: {0}")]
pub struct Stop(pub &'static str);

/// An operation reads an input it does not have, where the Python would fail.
pub(crate) const TOO_FEW: Stop = Stop("an operation with fewer inputs than it reads");
/// A number that the twin's numbers have no room for.
pub(crate) const TOO_WIDE: Stop = Stop("a number of more than sixteen bytes");

/// All ones in the low `size` bytes.
pub(crate) fn mask(size: u32) -> Result<u128, Stop> {
    match size {
        0..16 => Ok((1 << (8 * size)) - 1),
        16 => Ok(u128::MAX),
        _ => Err(TOO_WIDE),
    }
}
