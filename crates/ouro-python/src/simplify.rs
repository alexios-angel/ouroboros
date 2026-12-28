//! `simplify` of the decompiler: one run of it on a function written out as
//! numbers.
//!
//! [`simplify`] takes the place of the rounds of
//! `ouroboros.passes.pcode.simplify.simplify` for one function, between
//! `ouroboros.passes.pcode.flat.write` and `rebuild.put`. What it computes is `ouro_ir`.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};

use ouro_core::Opcode;
use ouro_ir::kinds::{is_commutative, is_truth};
use ouro_ir::{Group, Step};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::host::Asked;

/// A rule group as the Python tells it: the number of an `ouro_ir::Group`
/// and the setting told with it.
pub type Told = (u32, i64);

/// The rule groups the Python told, in their order.
pub fn groups_of(told: Vec<Told>) -> PyResult<Vec<Group>> {
    told.into_iter()
        .map(|(number, setting)| Group::from_number(number, setting))
        .collect::<Option<Vec<_>>>()
        .ok_or_else(|| PyValueError::new_err("no such group"))
}

/// How many functions the twin described.
static DESCRIBED: AtomicU64 = AtomicU64::new(0);
/// How many it left to the Python.
static LEFT: AtomicU64 = AtomicU64::new(0);
/// How many of those because of a fault of its own.
static FAULTS: AtomicU64 = AtomicU64::new(0);

/// What [`simplify`] gives back.
#[derive(IntoPyObject)]
pub enum Answer {
    /// The function as it now is: the list `rebuild.put` takes.
    Described(Vec<i64>),
    /// Why the function is left to the Python, in words. Nothing was changed.
    Left(String),
}

/// Run one step of `simplify` on a function as `flat.write` wrote it.
///
/// `step` is the number of an `ouro_ir::Step`: 0 is the whole of `simplify`.
/// `groups` are the rule groups whose rules are asked, in their order: each
/// the number of an `ouro_ir::Group` and the setting told with it.
/// Gives the list `rebuild.put` takes or, when the function is left to the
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
    groups: Vec<Told>,
) -> PyResult<Answer> {
    let step = Step::from_number(step).ok_or_else(|| PyValueError::new_err("no such step"))?;
    let groups = groups_of(groups)?;
    let mut asked = Asked::new(evaluate, Some(extras));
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

/// What the twin takes the computation of a number for: the names of the
/// rules the group of that number asks of it, in the order it asks them,
/// whether its two inputs may change places, and whether its result is a
/// truth. A test holds these against the Python's own tables.
#[pyfunction]
pub fn simplify_knows(opcode: u32, group: u32) -> PyResult<(Vec<&'static str>, bool, bool)> {
    let opcode = Opcode::from_number(opcode)
        .filter(|opcode| opcode.is_computation())
        .ok_or_else(|| PyValueError::new_err("no such computation"))?;
    let group =
        Group::from_number(group, 0).ok_or_else(|| PyValueError::new_err("no such group"))?;
    let rules = group.rules(opcode).iter().map(|rule| rule.name).collect();
    Ok((rules, is_commutative(opcode), is_truth(opcode)))
}
