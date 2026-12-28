//! The Python, as a twin of the decompiler asks it while it works.

use ouro_ir::{Host, Stop};
use pyo3::call::PyCallArgs;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::PyString;

/// The Python answered a question with what a twin does not hold.
pub const NOT_HELD: Stop = Stop::NotRepeated("the Python answered what the twin does not hold");

/// What a twin does when the Python raised as it was asked: it stops. An
/// error is the Python's own to raise again, in its own words, when it does
/// the work instead. What is no error (the user's Ctrl+C) is kept in
/// `interrupt`, to be raised again once the twin has stopped.
pub fn raised(py: Python<'_>, raised: PyErr, interrupt: &mut Option<PyErr>) -> Stop {
    if !raised.is_instance_of::<PyException>(py) {
        *interrupt = Some(raised);
    }
    Stop::NotRepeated("the Python raised when it was asked")
}

/// Ask an object of the Python's the question of this name, which is to
/// call its method of that name. When the Python raises, the twin stops as
/// [`raised`] says.
pub fn ask<'py, A>(
    object: &Bound<'py, PyAny>,
    question: &Bound<'py, PyString>,
    arguments: A,
    interrupt: &mut Option<PyErr>,
) -> Result<Bound<'py, PyAny>, Stop>
where
    A: PyCallArgs<'py>,
{
    object
        .call_method1(question, arguments)
        .map_err(|error| raised(object.py(), error, interrupt))
}

/// What a twin asks of the Python: what an operation carries whose record was
/// not written.
pub struct Asked<'a, 'py> {
    /// What `ouroboros.passes.pcode.flat.extras_of` gave for the written function.
    /// None for a function written whole, which nobody has to be asked of.
    extras: Option<&'a Bound<'py, PyAny>>,
    /// What the Python raised that is no error of its own (the user's
    /// Ctrl+C), to be raised again once the twin has stopped.
    pub interrupt: Option<PyErr>,
}

impl<'a, 'py> Asked<'a, 'py> {
    pub const fn new(extras: Option<&'a Bound<'py, PyAny>>) -> Self {
        Self {
            extras,
            interrupt: None,
        }
    }
}

impl Host for Asked<'_, '_> {
    fn extras(&mut self, op: u32) -> Result<u32, Stop> {
        let extras = self.extras.ok_or(Stop::NotRepeated(
            "there is nobody to ask what an operation carries",
        ))?;
        let number = extras
            .call1((op,))
            .map_err(|error| raised(extras.py(), error, &mut self.interrupt))?;
        number
            .extract()
            .map_err(|_| Stop::NotRepeated("an operation's attributes have no number"))
    }
}
