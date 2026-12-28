//! The context each address of a program is decoded in, as Python sees it.

use ouro_sleigh::context::{Context, Contexts};
use pyo3::prelude::*;
use pyo3::types::PyInt;

use crate::decoder::{context_from, context_number};

/// The context value at every address.
///
/// It starts as one default value. An instruction can commit a new value from
/// some address on, which holds until the next address that has its own.
#[pyclass(module = "_ouro")]
pub struct ContextDatabase {
    pub inner: Contexts,
}

#[pymethods]
impl ContextDatabase {
    #[new]
    fn new(#[pyo3(from_py_with = context_from)] default: Context) -> Self {
        Self {
            inner: Contexts::new(default),
        }
    }

    /// The value at `address`. No instruction can be at a number that is no
    /// address, and the value there is the default.
    fn get<'py>(&self, address: &Bound<'py, PyInt>) -> PyResult<Bound<'py, PyInt>> {
        let context = match address.extract() {
            Ok(address) => self.inner.get(address),
            Err(_) => self.inner.default,
        };
        context_number(address.py(), context)
    }

    /// From `address` on, the bits of `mask` take the bits of `value`.
    fn set(
        &mut self,
        address: u64,
        #[pyo3(from_py_with = context_from)] mask: Context,
        #[pyo3(from_py_with = context_from)] value: Context,
    ) {
        self.inner.set(address, mask, value);
    }

    /// How many values were set.
    #[getter]
    fn changes(&self) -> u64 {
        self.inner.changes
    }
}
