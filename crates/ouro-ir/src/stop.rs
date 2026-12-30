//! What ends the work on a function before it is done.

/// Why a function was given back untouched.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum Stop {
    /// The numbers are not a function as `passes/pcode/flat.py` writes one.
    #[error("not a written function: {0}")]
    Malformed(&'static str),
    /// This crate cannot go on from here. The Python does where the pass is a
    /// twin.
    #[error("stopped: {0}")]
    NotRepeated(&'static str),
}
