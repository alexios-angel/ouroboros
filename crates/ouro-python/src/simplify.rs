//! `simplify`, `settle`, `promote` and `structure` of the decompiler, for a
//! function made of Python's objects.
//!
//! It is written out as numbers by `ouroboros.passes.pcode.flat.write`, and
//! `rebuild.put` puts what became of it onto the same objects.

use num_bigint::BigUint;
use ouro_core::Number;
use ouro_ir::{Group, Memory, Step, Stop};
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
/// Gives the list that `rebuild.put` takes, whose first number is what the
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

/// Fold everything that is settled in a function as `flat.write` wrote it,
/// with the rules of `groups`. `stored` is called with an address and a size
/// in bytes. It gives the number stored there where the program cannot change
/// it, and `None` anywhere else.
///
/// Gives the list that `rebuild.put` takes, whose first number is 1 when the
/// function came to rest. Raises what `stored` raised, or `IrError` when it
/// cannot go on.
#[pyfunction]
#[pyo3(signature = (written, groups, stored, variables = 0))]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn settle(
    written: Vec<i64>,
    groups: Vec<String>,
    stored: &Bound<'_, PyAny>,
    variables: usize,
) -> PyResult<Vec<i64>> {
    let groups = groups_of(&groups, variables)?;
    with_memory(stored, |memory| ouro_ir::settle(&written, &groups, memory))
}

/// Make values of the variables a function reads and writes by their places,
/// and `simplify` it. One read before anything wrote it is 0. The function is
/// written whole, by `flat.write` with the names of its spaces.
///
/// Gives the list that `rebuild.put` takes, whose first number is 1 when the
/// function came to rest. Raises `IrError` when it cannot go on.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn promote(written: Vec<i64>) -> PyResult<Vec<i64>> {
    errors::run(|| ouro_ir::promote(&written))
}

/// Raise the blocks and branches of a function as `flat.write` wrote it to
/// structured control flow.
///
/// Gives why it is left as blocks and branches, or `None` when it is not, and
/// the list that `rebuild.put` takes. Raises `IrError` when it cannot go on.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn structure(written: Vec<i64>) -> PyResult<(Option<&'static str>, Vec<i64>)> {
    errors::run(|| ouro_ir::structure(&written))
}

/// Run a compiled pass that asks a callable of the Python's what is stored
/// where. Once that raises it is asked nothing more, and what it raised is
/// raised again when the pass has ended.
pub fn with_memory<T>(
    stored: &Bound<'_, PyAny>,
    pass: impl FnOnce(&mut Memory<'_>) -> Result<T, Stop>,
) -> PyResult<T> {
    let mut raised = None;
    let ask = |address: u64, size: u32| -> PyResult<Option<BigUint>> {
        stored.call1((address, size))?.extract()
    };
    let mut memory = |address, size| {
        if raised.is_some() {
            return None;
        }
        let number = ask(address, size).unwrap_or_else(|error| {
            raised = Some(error);
            None
        });
        // One that is longer than numbers are here is not known.
        Number::try_from_le_slice(&number?.to_bytes_le())
    };
    let done = errors::run(|| pass(&mut memory));
    raised.map_or(done, Err)
}
