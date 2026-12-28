//! A function between two passes.
//!
//! [`Function`] is a function as a compiled pass left it. The pass after it
//! goes on with it here, and no xDSL object is made for it until a pass needs
//! one: `ouroboros.passes.pcode.rebuild.lay_out` then gives
//! [`Function::numbers`] to `rebuild.build`.

use ouro_ir::Stop;
use pyo3::prelude::*;

use crate::errors;
use crate::simplify::{groups_of, with_memory};

/// A function, which the compiled passes work on.
#[pyclass(module = "_ouro")]
pub struct Function {
    held: ouro_ir::Function,
}

impl From<ouro_ir::Function> for Function {
    fn from(held: ouro_ir::Function) -> Self {
        Self { held }
    }
}

#[pymethods]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
impl Function {
    /// The function that `flat.write` wrote whole, with the language's spaces.
    /// Raises `IrError` when the numbers are none.
    #[new]
    fn new(numbers: Vec<i64>) -> PyResult<Self> {
        errors::run(|| ouro_ir::Function::from_numbers(&numbers)).map(Self::from)
    }

    /// The function, as the list `rebuild.build` takes.
    fn numbers(&self) -> PyResult<Vec<i64>> {
        errors::run(|| self.held.to_numbers())
    }

    /// Whether a rule of `groups` has an answer for some computation of the
    /// function. Raises `IrError` when that cannot be told.
    #[pyo3(signature = (groups, variables = 0))]
    fn fits(&mut self, groups: Vec<String>, variables: usize) -> PyResult<bool> {
        let groups = groups_of(&groups, variables)?;
        errors::run(|| self.held.fits(&groups))
    }

    /// Run the rules of `groups` and the clean-ups until nothing changes.
    ///
    /// Gives whether the function came to rest. It is still what it was where
    /// `IrError` is raised.
    #[pyo3(signature = (groups, variables = 0))]
    fn simplify(&mut self, groups: Vec<String>, variables: usize) -> PyResult<bool> {
        let groups = groups_of(&groups, variables)?;
        let mut left = self.held.clone();
        let rested = errors::run(|| left.simplify(&groups))?;
        self.held = left;
        Ok(rested)
    }

    /// `settle` of the function, as the function of this name in this module
    /// does it. Gives what `simplify` gives. It is still what it was where
    /// `IrError` or what `stored` raised is raised.
    #[pyo3(signature = (groups, stored, variables = 0))]
    fn settle(
        &mut self,
        groups: Vec<String>,
        stored: &Bound<'_, PyAny>,
        variables: usize,
    ) -> PyResult<bool> {
        let groups = groups_of(&groups, variables)?;
        let mut left = self.held.clone();
        let rested = with_memory(stored, |memory| -> Result<_, Stop> {
            left.settle(&groups, memory)
        })?;
        self.held = left;
        Ok(rested)
    }
}
