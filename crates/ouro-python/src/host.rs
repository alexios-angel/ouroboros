//! The Python, as a twin of the decompiler asks it while it works.

use num_bigint::BigUint;
use ouro_core::Opcode;
use ouro_ir::{Host, Number, Stop};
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

/// The two things a twin asks of the Python: what a computation of constants
/// comes to, and what an operation carries whose record was not written.
pub struct Asked<'a, 'py> {
    /// `ouroboros.emulation.vm.evaluate`.
    pub evaluate: &'a Bound<'py, PyAny>,
    /// What `ouroboros.passes.pcode.flat.extras_of` gave for the written function.
    /// None for a function written whole, which nobody has to be asked of.
    pub extras: Option<&'a Bound<'py, PyAny>>,
    /// What the Python raised that is no error of its own (the user's
    /// Ctrl+C), to be raised again once the twin has stopped.
    pub interrupt: Option<PyErr>,
}

impl<'a, 'py> Asked<'a, 'py> {
    pub fn new(evaluate: &'a Bound<'py, PyAny>, extras: Option<&'a Bound<'py, PyAny>>) -> Self {
        Self {
            evaluate,
            extras,
            interrupt: None,
        }
    }

    fn raised(&mut self, error: PyErr) -> Stop {
        raised(self.evaluate.py(), error, &mut self.interrupt)
    }
}

impl Host for Asked<'_, '_> {
    fn evaluate(
        &mut self,
        opcode: Opcode,
        values: &[Number],
        sizes: &[u32],
        size: u32,
    ) -> Result<Option<Number>, Stop> {
        let values: Vec<BigUint> = values.iter().map(to_python).collect();
        let known = self
            .evaluate
            .call1((opcode.number(), values, sizes.to_vec(), size))
            .map_err(|raised| self.raised(raised))?;
        let no_number = Stop::NotRepeated("a computation comes to no number that 512 bits hold");
        match known.extract::<Option<BigUint>>() {
            Ok(Some(known)) => from_python(&known).map(Some).ok_or(no_number),
            Ok(None) => Ok(None),
            Err(_) => Err(no_number),
        }
    }

    fn extras(&mut self, op: u32) -> Result<u32, Stop> {
        let extras = self.extras.ok_or(Stop::NotRepeated(
            "there is nobody to ask what an operation carries",
        ))?;
        let number = extras.call1((op,)).map_err(|raised| self.raised(raised))?;
        number
            .extract()
            .map_err(|_| Stop::NotRepeated("an operation's attributes have no number"))
    }
}

/// A number as it is handed to the Python: a `BigUint`, which like a Python
/// integer has no widest. It goes over as its bytes, the lowest first.
pub fn to_python(number: &Number) -> BigUint {
    BigUint::from_bytes_le(&number.to_le_bytes::<{ Number::BYTES }>())
}

/// What the Python answered as a number, or none when 512 bits do not hold it.
fn from_python(whole: &BigUint) -> Option<Number> {
    Number::try_from_le_slice(&whole.to_bytes_le())
}
