//! How a compiled pass that cannot go on looks from Python.

use std::fmt::Display;
use std::panic::{AssertUnwindSafe, catch_unwind};

use pyo3::create_exception;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;

create_exception!(
    _ouro,
    IrError,
    PyException,
    "A compiled pass could not go on with a function, which is still as it was."
);

create_exception!(
    _ouro,
    DecodeError,
    PyException,
    "The bytes are not an instruction of this language."
);

/// Run a compiled pass on a function. What stops it is raised as an
/// [`IrError`].
///
/// So is a panic, which is a fault of the pass. Python's own exception for one
/// is no `Exception`, and would go past whoever goes on with the next function.
pub fn run<T, E: Display>(pass: impl FnOnce() -> Result<T, E>) -> PyResult<T> {
    match catch_unwind(AssertUnwindSafe(pass)) {
        Ok(done) => done.map_err(|stop| IrError::new_err(stop.to_string())),
        Err(_) => Err(IrError::new_err(
            "a compiled pass failed: a fault of its own",
        )),
    }
}
