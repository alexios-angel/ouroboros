//! `simplify` of `ouro`'s decompiler, compiled.
//!
//! This crate is a *twin* of the Python in `src/ouroboros/passes/`. It repeats
//! what that code does to one function, in the order it does it, and must
//! leave the same function: the same operations in the same blocks, and every
//! value's readers in the same order. The Python stays the reference. When
//! the two disagree the Rust is wrong.
//!
//! | Module         | Repeats                                             |
//! |----------------|-----------------------------------------------------|
//! | `wire`         | the layout of `flat.py`                             |
//! | `function`     | the lists xDSL keeps (`xdsl/ir/core.py`)            |
//! | `number`       | the Python's whole numbers, in 512 bits             |
//! | `worklist`     | `xdsl/utils/worklist.py`                            |
//! | `rewrite`      | how a rule is applied (`rules.py`, xDSL's rewriter) |
//! | [`rules`]      | the rules of the group `simplify` (`simplify.py`)   |
//! | `cleanups`     | the three clean-ups of `simplify.py`                |
//! | `dominance`    | `dominance.py`                                      |
//! | `regions`      | `clean_regions` of `simplify_regions.py`            |
//! | `liveness`     | what is live there, and the deleting of the rest    |
//! | `merge_blocks` | the merging of blocks that do the same, there       |
//! | `simplify`     | the rounds of `simplify.py`                         |
//!
//! # How a function comes in and goes out
//!
//! `flat.py` writes one function's region as a list of whole numbers, and
//! [`run`] gives back a list that describes the function as it then is. The
//! Python puts that onto its own objects. Nothing here holds a Python object,
//! so until the answer is put, the function on the Python side is untouched.
//!
//! # What is left to the Python
//!
//! The twin never guesses. Where the Python would do something this crate
//! does not repeat (a constant wider than 512 bits, an edge out of a branch it
//! does not know, anything that would raise an error there), it stops with a
//! [`Stop`], and the Python runs on the function it still has. So the crate
//! is free to be simple, and is still exact.
//!
//! Two things the twin asks of the Python while it works, through a [`Host`]:
//! what a computation of constants comes to, and whether two operations it
//! knows nothing more of carry the same attributes.

#![forbid(unsafe_code)]

mod cleanups;
mod dominance;
mod function;
pub mod kinds;
mod liveness;
mod merge_blocks;
mod number;
mod regions;
mod rewrite;
pub mod rules;
mod simplify;
mod wire;
mod worklist;

pub use number::Number;

/// Why the twin gave a function back untouched.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum Stop {
    /// The numbers are not a function as `passes/flat.py` writes one.
    #[error("not a written function: {0}")]
    Malformed(&'static str),
    /// The Python would do something here that this crate does not repeat.
    #[error("left to the Python: {0}")]
    NotRepeated(&'static str),
}

/// What the twin asks of the Python while it works.
pub trait Host {
    /// What the computation `opcode` makes of constant inputs: `evaluate` of
    /// `emulation/vm.py`. `sizes` are the widths of the inputs in bytes and
    /// `size` that of the result. `None` when it is not worked out there.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what is no [`Number`].
    fn evaluate(
        &mut self,
        opcode: u32,
        values: &[Number],
        sizes: &[u32],
        size: u32,
    ) -> Result<Option<Number>, Stop>;

    /// A number that two written operations share exactly when their
    /// attributes and properties are equal, but for the ones this crate
    /// holds itself: a constant's number and what a branch hands on. Zero
    /// means an operation has none, as one made here never has.
    ///
    /// # Errors
    ///
    /// When the Python fails.
    fn extras(&mut self, op: u32) -> Result<u32, Stop>;
}

/// Which part of `simplify` to run. The parts exist so that a test can hold
/// each against the Python's alone; `ouro` itself only asks for the whole.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Step {
    /// `simplify`: every part below, round after round, until nothing changes.
    Simplify,
    /// `run_rules` for the group `simplify`.
    Rules,
    /// `narrow_arguments`.
    NarrowArguments,
    /// `merge_repeats`.
    MergeRepeats,
    /// `drop_unused_loads`.
    DropUnusedLoads,
    /// `clean_regions`.
    CleanRegions,
}

impl Step {
    /// The step the Python names by this number.
    #[must_use]
    pub const fn from_number(number: u32) -> Option<Self> {
        Some(match number {
            0 => Self::Simplify,
            1 => Self::Rules,
            2 => Self::NarrowArguments,
            3 => Self::MergeRepeats,
            4 => Self::DropUnusedLoads,
            5 => Self::CleanRegions,
            _ => return None,
        })
    }
}

/// Run one step on a written function and describe what is left of it.
///
/// The second number of the answer is what the step itself answered. For
/// [`Step::Simplify`] it is 1 when the function came to rest. For the others
/// it is 1 when the step changed something; [`Step::CleanRegions`] adds 2
/// when an argument went that did not count as a change.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot do what the Python would. Nothing has
/// happened then that the caller could see.
pub fn run(written: &[i64], step: Step, host: &mut dyn Host) -> Result<Vec<i64>, Stop> {
    let mut function = wire::read(written)?;
    let answered = match step {
        Step::Simplify => i64::from(simplify::simplify(&mut function, host)?),
        Step::Rules => i64::from(rewrite::run_rules(&mut function, host)?),
        Step::NarrowArguments => i64::from(cleanups::narrow_arguments(&mut function)?),
        Step::MergeRepeats => i64::from(cleanups::merge_repeats(&mut function)?),
        Step::DropUnusedLoads => i64::from(cleanups::drop_unused_loads(&mut function)?),
        Step::CleanRegions => {
            let cleaned = regions::clean_regions(&mut function, host)?;
            i64::from(cleaned.changed) | (i64::from(cleaned.uncounted) << 1)
        }
    };
    wire::write(&function, answered)
}
