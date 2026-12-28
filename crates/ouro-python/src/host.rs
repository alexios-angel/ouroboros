//! The Python, as a compiled pass asks it while it works.

use ouro_ir::Stop;
use pyo3::call::PyCallArgs;
use pyo3::prelude::*;
use pyo3::types::PyString;

/// The Python answered a question with something of another kind than was
/// asked for.
pub const NOT_HELD: Stop = Stop::NotRepeated("an answer of another kind than was asked for");

/// What a compiled pass does when the Python raised as it was asked: it stops,
/// and `raised` keeps the error, to be raised again once it has.
pub fn stopped(error: PyErr, raised: &mut Option<PyErr>) -> Stop {
    *raised = Some(error);
    Stop::NotRepeated("the Python raised when it was asked")
}

/// Ask an object of the Python's the question of this name, which is to
/// call its method of that name. When the Python raises, the pass stops as
/// [`stopped`] says.
pub fn ask<'py, A>(
    object: &Bound<'py, PyAny>,
    question: &Bound<'py, PyString>,
    arguments: A,
    raised: &mut Option<PyErr>,
) -> Result<Bound<'py, PyAny>, Stop>
where
    A: PyCallArgs<'py>,
{
    object
        .call_method1(question, arguments)
        .map_err(|error| stopped(error, raised))
}
