//! The constant propagation of the decompiler: which blocks of a function
//! written out as numbers can run, and which of its values are one number.
//!
//! [`constants`] takes the place of xDSL's solver in
//! `ouroboros.passes.pcode.dataflow.propagate_constants`, which then writes what
//! was found into the function itself. What it computes is `ouro_ir`.

use std::panic::{AssertUnwindSafe, catch_unwind};

use num_bigint::BigUint;
use ouro_ir::Seen;
use pyo3::prelude::*;

use crate::host::{Asked, to_python};

/// What [`constants`] gives back.
#[derive(IntoPyObject)]
pub enum Answer {
    /// Three lists: whether each block can run; whether each value was given
    /// anything on a way that can be taken; and each value's number, or none
    /// where it is not one number. Blocks and values are in the order
    /// `flat.write` wrote them.
    Found(Vec<bool>, Vec<bool>, Vec<Option<BigUint>>),
    /// Why the function is left to the Python's solver, in words.
    Left(String),
}

/// Find what `run` of `ouroboros.passes.pcode.dataflow` finds in a function as
/// `flat.write` wrote it. `evaluate` is `ouroboros.emulation.vm.evaluate`.
/// Nothing is changed.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn constants(written: Vec<i64>, evaluate: &Bound<'_, PyAny>) -> PyResult<Answer> {
    // The analysis never asks what an operation carries.
    let mut asked = Asked::new(evaluate, None);
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| {
        ouro_ir::constants(&written, &mut asked)
    }));
    if let Some(interrupt) = asked.interrupt {
        return Err(interrupt);
    }
    Ok(match run {
        Ok(Ok(found)) => {
            let given = found.seen.iter().map(|seen| *seen != Seen::Nothing);
            let numbers = found.seen.iter().map(|seen| match seen {
                Seen::One(number) => Some(to_python(number)),
                Seen::Nothing | Seen::Many => None,
            });
            Answer::Found(found.runs, given.collect(), numbers.collect())
        }
        Ok(Err(stop)) => Answer::Left(stop.to_string()),
        Err(_) => Answer::Left("the compiled constant propagation failed".to_owned()),
    })
}
