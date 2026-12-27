//! The raising of a function to structured control flow, on a function
//! written out as numbers.
//!
//! [`structure`] takes the place of the steps of
//! `ouroboros.passes.pcode.structuring.Structuring.apply` for one function, between
//! `ouroboros.passes.pcode.flat.write` and `rebuild.put_nested`. What it computes is
//! `ouro_ir`.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};

use ouro_ir::{Stop, Until};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::host::{Asked, raised};
use crate::simplify::Answer;

/// How many functions the twin described.
static DESCRIBED: AtomicU64 = AtomicU64::new(0);
/// How many it left to the Python.
static LEFT: AtomicU64 = AtomicU64::new(0);
/// How many of those because of a fault of its own.
static FAULTS: AtomicU64 = AtomicU64::new(0);

/// Take a function as `flat.write` wrote it through the structuring pass.
///
/// `until` is the number of an `ouro_ir::Until`: 0 stops after the clean-ups
/// the pass begins with, 1 after the lifting, 2 after the loops' guards and 3
/// after the clearing away, which is the whole pass. `exits` is what
/// `flat.exits_of` gave for the written function. Gives the list `rebuild.put`
/// takes after the clean-ups and the one `rebuild.put_nested` takes from the
/// lifting on or, when the function is left to the Python, the reason in
/// words.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn structure(
    written: Vec<i64>,
    until: u32,
    evaluate: &Bound<'_, PyAny>,
    extras: &Bound<'_, PyAny>,
    exits: &Bound<'_, PyAny>,
) -> PyResult<Answer> {
    let until = Until::from_number(until).ok_or_else(|| PyValueError::new_err("no such stop"))?;
    let mut asked = Asked::new(evaluate, Some(extras));
    // What the Python raised when it was asked for the class of a way out,
    // where that is no error of its own.
    let mut interrupt = None;
    let mut class_of = |op: u32| {
        let class = exits
            .call1((op,))
            .map_err(|error| raised(exits.py(), error, &mut interrupt))?;
        class
            .extract()
            .map_err(|_| Stop::NotRepeated("a way out whose class has no number"))
    };
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| {
        ouro_ir::structure(&written, until, &mut asked, &mut class_of)
    }));
    if let Some(interrupt) = asked.interrupt.or(interrupt) {
        return Err(interrupt);
    }
    let count = |counter: &AtomicU64| counter.fetch_add(1, Ordering::Relaxed);
    Ok(match run {
        Ok(Ok(described)) => {
            count(&DESCRIBED);
            Answer::Described(described)
        }
        Ok(Err(stop)) => {
            count(&LEFT);
            Answer::Left(stop.to_string())
        }
        Err(_) => {
            count(&LEFT);
            count(&FAULTS);
            Answer::Left("the compiled structuring failed".to_owned())
        }
    })
}

/// How many functions the twin described, how many it left to the Python,
/// and how many of those because of a fault of its own.
#[pyfunction]
pub fn structure_counts() -> (u64, u64, u64) {
    let read = |counter: &AtomicU64| counter.load(Ordering::Relaxed);
    (read(&DESCRIBED), read(&LEFT), read(&FAULTS))
}
