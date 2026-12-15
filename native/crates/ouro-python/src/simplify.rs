//! `simplify` of the decompiler: one run of it on a function written out as
//! numbers.
//!
//! [`simplify`] takes the place of the rounds of
//! `ouroboros.passes.simplify.simplify` for one function, between
//! `ouroboros.passes.flat.write` and `flat.put`. What it computes is `ouro_ir`.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};

use num_bigint::BigUint;
use ouro_ir::{Group, Host, Number, Step, Stop};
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
        values: &[Number],
        sizes: &[u32],
        size: u32,
    ) -> Result<Option<Number>, Stop> {
        let values: Vec<BigUint> = values.iter().map(to_python).collect();
        let known = self
            .evaluate
            .call1((opcode, values, sizes.to_vec(), size))
            .map_err(|raised| self.raised(raised))?;
        let no_number = Stop::NotRepeated("a computation comes to no number that 512 bits hold");
        match known.extract::<Option<BigUint>>() {
            Ok(Some(known)) => from_python(&known).map(Some).ok_or(no_number),
            Ok(None) => Ok(None),
            Err(_) => Err(no_number),
        }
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

/// A number as it is handed to the Python: a `BigUint`, which like a Python
/// integer has no widest. It goes over as its bytes, the lowest first.
fn to_python(number: &Number) -> BigUint {
    BigUint::from_bytes_le(&number.to_le_bytes::<{ Number::BYTES }>())
}

/// What the Python answered as a number, or none when 512 bits do not hold it.
fn from_python(whole: &BigUint) -> Option<Number> {
    Number::try_from_le_slice(&whole.to_bytes_le())
}

/// Run one step of `simplify` on a function as `flat.write` wrote it.
///
/// `step` is the number of an `ouro_ir::Step`: 0 is the whole of `simplify`.
/// `groups` are the rule groups whose rules are asked, in their order: each
/// the number of an `ouro_ir::Group` and the setting told with it.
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
    groups: Vec<(u32, i64)>,
) -> PyResult<Answer> {
    let step = Step::from_number(step).ok_or_else(|| PyValueError::new_err("no such step"))?;
    let groups = groups
        .into_iter()
        .map(|(number, setting)| Group::from_number(number, setting))
        .collect::<Option<Vec<_>>>()
        .ok_or_else(|| PyValueError::new_err("no such group"))?;
    let mut asked = Asked {
        evaluate,
        extras,
        interrupt: None,
    };
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| {
        ouro_ir::run(&written, step, &groups, &mut asked)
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

/// What the twin takes a kind of operation for: the names of the rules the
/// group of that number asks of it, in the order it asks them, whether its
/// two inputs may change places, and whether its result is a truth. A test
/// holds these against the Python's own tables.
#[pyfunction]
pub fn simplify_knows(kind: u32, group: u32) -> PyResult<(Vec<&'static str>, bool, bool)> {
    let group =
        Group::from_number(group, 0).ok_or_else(|| PyValueError::new_err("no such group"))?;
    let rules = group.rules(kind).iter().map(|rule| rule.name).collect();
    Ok((
        rules,
        ouro_ir::kinds::is_commutative(kind),
        ouro_ir::kinds::is_truth(kind),
    ))
}
