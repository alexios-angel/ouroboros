//! `simplify` of the decompiler, for a function made of Python's objects.
//!
//! It is written out as numbers by `ouroboros.passes.pcode.flat.write`, and
//! `rebuild.put` puts what became of it onto the same objects.

use ouro_ir::{Group, Step};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::errors;

/// The rule groups of these names, in their order. `variables` is for the
/// group `mba`.
pub fn groups_of(names: &[String], variables: usize) -> PyResult<Vec<Group>> {
    let named = |name: &String| {
        Group::named(name, variables).ok_or_else(|| {
            PyValueError::new_err(format!("no such group of compiled rules: {name}"))
        })
    };
    names.iter().map(named).collect()
}

/// Run one step of `simplify` on a function as `flat.write` wrote it.
///
/// `step` is the number of an `ouro_ir::Step`: 0 is the whole of `simplify`.
/// The rules asked are those of `groups`, in their order. An expression may
/// have as many as `variables` variables for the group `mba` to look at it.
///
/// Gives the list that `rebuild.put` takes, whose second number is what the
/// step answers. Raises `IrError` when it cannot go on.
#[pyfunction]
#[pyo3(signature = (written, step, groups, variables = 0))]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn simplify(
    written: Vec<i64>,
    step: u32,
    groups: Vec<String>,
    variables: usize,
) -> PyResult<Vec<i64>> {
    let step = Step::from_number(step).ok_or_else(|| PyValueError::new_err("no such step"))?;
    let groups = groups_of(&groups, variables)?;
    errors::run(|| ouro_ir::run(&written, step, &groups))
}
