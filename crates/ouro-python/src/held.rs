//! A function between two compiled passes.
//!
//! [`Held`] is a function as a compiled pass left it, kept as the numbers it
//! is written whole in. The pass after it asks its question of those numbers
//! here, and no Python object is made for the function until a pass needs
//! one: `ouroboros.passes.context.laid_out` then gives [`Held::numbers`] to
//! `rebuild.build`.
//!
// ponytail: every question reads the numbers into a function of its own. Keep
// the function itself when a profile shows the reading.

use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::errors;
use crate::simplify::groups_of;

/// A function that is held: written whole, as `flat.write` writes one with the
/// language's spaces.
#[pyclass(frozen, module = "_ouro")]
pub struct Held {
    numbers: Vec<i64>,
}

impl Held {
    /// Hold a function written whole.
    pub const fn of(numbers: Vec<i64>) -> Self {
        Self { numbers }
    }
}

#[pymethods]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
impl Held {
    /// Hold a function as `flat.write` wrote it whole.
    #[new]
    const fn new(numbers: Vec<i64>) -> Self {
        Self::of(numbers)
    }

    /// The function, as the list `rebuild.build` takes.
    fn numbers<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        PyList::new(py, &self.numbers)
    }

    /// Whether a rule of `groups` has an answer for some computation of the
    /// function. Raises `IrError` when that cannot be told.
    #[pyo3(signature = (groups, variables = 0))]
    fn fits(&self, groups: Vec<String>, variables: usize) -> PyResult<bool> {
        let groups = groups_of(&groups, variables)?;
        errors::run(|| ouro_ir::fits(&self.numbers, &groups))
    }

    /// `simplify` of the function with the rules of `groups` and, with `look`,
    /// the look at what is left for the folds of `settle`.
    ///
    /// Gives what the step answers, as the function `simplify` of this module
    /// does, and the function as it then is. This one stays as it was, also
    /// where `IrError` is raised.
    #[pyo3(signature = (groups, look = false, variables = 0))]
    fn simplified(
        &self,
        groups: Vec<String>,
        look: bool,
        variables: usize,
    ) -> PyResult<(i64, Self)> {
        let groups = groups_of(&groups, variables)?;
        let (answered, numbers) =
            errors::run(|| ouro_ir::simplify_whole(&self.numbers, &groups, look))?;
        Ok((answered, Self::of(numbers)))
    }
}
