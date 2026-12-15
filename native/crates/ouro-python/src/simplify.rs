//! `simplify` of the decompiler: one run of it on a function written out as
//! numbers.
//!
//! [`simplify`] takes the place of the rounds of
//! `ouroboros.passes.simplify.simplify` for one function, between
//! `ouroboros.passes.flat.write` and `flat.put`. What it computes is `ouro_ir`.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};

use ouro_ir::{Host, Step, Stop};
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;

/// How many functions the twin described.
static DESCRIBED: AtomicU64 = AtomicU64::new(0);
/// How many it left to the Python.
static LEFT: AtomicU64 = AtomicU64::new(0);
/// How many of those because of a fault of its own.
static FAULTS: AtomicU64 = AtomicU64::new(0);

/// What [`simplify`] gives back.
#[derive(IntoPyObject)]
pub enum Answer {
    /// The function as it now is: the list `flat.put` takes.
    Described(Vec<i64>),
    /// Why the function is left to the Python, in words. Nothing was changed.
    Left(String),
}

/// The Python, as the twin asks it while it works.
struct Asked<'a, 'py> {
    /// `ouroboros.emulation.vm.evaluate`.
    evaluate: &'a Bound<'py, PyAny>,
    /// What `ouroboros.passes.flat.extras_of` gave for the written function.
    extras: &'a Bound<'py, PyAny>,
    /// What the Python raised that is no error of its own (the user's
    /// Ctrl+C), to be raised again once the twin has stopped.
    interrupt: Option<PyErr>,
}

impl Asked<'_, '_> {
    /// The Python raised when it was asked. An error is its own to raise
    /// again, in its own words, when it runs on the function instead.
    fn raised(&mut self, raised: PyErr) -> Stop {
        if !raised.is_instance_of::<PyException>(self.evaluate.py()) {
            self.interrupt = Some(raised);
        }
        Stop::NotRepeated("the Python raised when it was asked")
    }
}

impl Host for Asked<'_, '_> {
    fn evaluate(
        &mut self,
        opcode: u32,
        values: &[u128],
        sizes: &[u32],
        size: u32,
    ) -> Result<Option<u128>, Stop> {
        let known = self
            .evaluate
            .call1((opcode, values.to_vec(), sizes.to_vec(), size))
            .map_err(|raised| self.raised(raised))?;
        known
            .extract()
            .map_err(|_| Stop::NotRepeated("a computation comes to more than 128 bits hold"))
    }

    fn extras(&mut self, op: u32) -> Result<u32, Stop> {
        let number = self
            .extras
            .call1((op,))
            .map_err(|raised| self.raised(raised))?;
        number
            .extract()
            .map_err(|_| Stop::NotRepeated("an operation's attributes have no number"))
    }
}

/// Run one step of `simplify` on a function as `flat.write` wrote it.
///
/// `step` is the number of an `ouro_ir::Step`: 0 is the whole of `simplify`.
/// Gives the list `flat.put` takes or, when the function is left to the
/// Python, the reason in words.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn simplify(
    written: Vec<i64>,
    step: u32,
    evaluate: &Bound<'_, PyAny>,
    extras: &Bound<'_, PyAny>,
) -> PyResult<Answer> {
    let step = Step::from_number(step).ok_or_else(|| PyValueError::new_err("no such step"))?;
    let mut asked = Asked {
        evaluate,
        extras,
        interrupt: None,
    };
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| {
        ouro_ir::run(&written, step, &mut asked)
    }));
    if let Some(interrupt) = asked.interrupt {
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
            Answer::Left("the compiled simplify failed".to_owned())
        }
    })
}

/// How many functions the twin described, how many it left to the Python,
/// and how many of those because of a fault of its own.
#[pyfunction]
pub fn simplify_counts() -> (u64, u64, u64) {
    let read = |counter: &AtomicU64| counter.load(Ordering::Relaxed);
    (read(&DESCRIBED), read(&LEFT), read(&FAULTS))
}

/// What the twin takes a kind of operation for: the names of the rules it
/// asks of it, in the order it asks them, whether its two inputs may change
/// places, and whether its result is a truth. A test holds these against the
/// Python's own tables.
#[pyfunction]
pub fn simplify_knows(kind: u32) -> (Vec<&'static str>, bool, bool) {
    let rules = ouro_ir::rules::of(kind)
        .iter()
        .map(|rule| rule.name)
        .collect();
    (
        rules,
        ouro_ir::kinds::is_commutative(kind),
        ouro_ir::kinds::is_truth(kind),
    )
}
