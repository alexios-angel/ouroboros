//! The raising of a function to structured control flow, on a function
//! written out as numbers.
//!
//! [`structure`] takes the place of the steps of
//! `ouroboros.passes.pcode.structuring.Structuring.apply` for one function, between
//! `ouroboros.passes.pcode.flat.write` and `rebuild.put_nested`. What it computes is
//! `ouro_ir`.

use std::panic::{AssertUnwindSafe, catch_unwind};

use ouro_ir::Until;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::heritage::Counts;

static COUNTS: Counts = Counts::new();

/// What [`structure`] gives back.
#[derive(IntoPyObject)]
pub enum Answer {
    /// The function as it now is.
    Described(Vec<i64>),
    /// Why the function is left to the Python, in words. Nothing was changed.
    Left(String),
}

/// Take a function as `flat.write` wrote it through the structuring pass.
///
/// `until` is the number of an `ouro_ir::Until`: 0 stops after the clean-ups
/// the pass begins with, 1 after the lifting, 2 after the loops' guards and 3
/// after the clearing away, which is the whole pass. Gives the list
/// `rebuild.put` takes after the clean-ups and the one `rebuild.put_nested`
/// takes from the lifting on or, when the function is left to the Python, the
/// reason in words.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn structure(written: Vec<i64>, until: u32) -> PyResult<Answer> {
    let until = Until::from_number(until).ok_or_else(|| PyValueError::new_err("no such stop"))?;
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| ouro_ir::structure(&written, until)));
    Ok(match COUNTS.tally(run, "the compiled structuring failed") {
        Ok(described) => Answer::Described(described),
        Err(why) => Answer::Left(why),
    })
}

/// How many functions the twin described, how many it left to the Python,
/// and how many of those because of a fault of its own.
#[pyfunction]
pub fn structure_counts() -> (u64, u64, u64) {
    COUNTS.read()
}
