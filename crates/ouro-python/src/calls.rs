//! Where a function's calls go, as the twin of `heritage` asks the Python.
//!
//! [`Callees`] is `ouroboros.passes.pcode.prototype.Calls` seen from the twin. It
//! answers the Python's own `trim_calls` as well, so both are told the same.

use ouro_ir::{Called, Calls, Count, Gives, Runs, Stop};
use pyo3::call::PyCallArgs;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::PyString;

use crate::host::{NOT_HELD, ask};

/// A callee as the Python hands it over: the number its name is written as,
/// when it has a name, then the way its arguments are counted and the two
/// numbers that go with the way, as `ouro_ir::Count::from_numbers` takes them,
/// and which registers it gives something back in, as
/// `ouro_ir::Gives::from_number` takes it.
type Answered = (Option<u32>, u32, u32, u32, u32);

/// The Python's `Calls`, with the name of each callee given as the number
/// `flat.py` writes it as.
pub struct Callees<'a, 'py> {
    calls: &'a Bound<'py, PyAny>,
    /// What the Python raised that is no error of its own (the user's
    /// Ctrl+C), to be raised again once the twin has stopped.
    pub interrupt: Option<PyErr>,
}

impl<'a, 'py> Callees<'a, 'py> {
    pub fn new(calls: &'a Bound<'py, PyAny>) -> Self {
        Self {
            calls,
            interrupt: None,
        }
    }

    /// Ask the question of this name, whose answer is a callee.
    fn callee<A>(&mut self, question: &Bound<'py, PyString>, arguments: A) -> Result<Called, Stop>
    where
        A: PyCallArgs<'py>,
    {
        let told = ask(self.calls, question, arguments, &mut self.interrupt)?;
        let (name, way, count, format, gives): Answered = told.extract().map_err(|_| NOT_HELD)?;
        let count = Count::from_numbers(way, count, format).ok_or(NOT_HELD)?;
        let gives = Gives::from_number(gives).ok_or(NOT_HELD)?;
        Ok(Called { name, count, gives })
    }
}

impl Calls for Callees<'_, '_> {
    fn at(&mut self, target: u64) -> Result<Called, Stop> {
        let py = self.calls.py();
        self.callee(intern!(py, "at"), (target,))
    }

    fn through(&mut self, slot: u64) -> Result<Called, Stop> {
        let py = self.calls.py();
        self.callee(intern!(py, "through"), (slot,))
    }

    fn nobody(&mut self) -> Result<Called, Stop> {
        let py = self.calls.py();
        self.callee(intern!(py, "nobody"), ())
    }

    fn overwrites(&mut self, target: u64) -> Result<Option<Runs>, Stop> {
        let py = self.calls.py();
        let question = intern!(py, "overwrites");
        let told = ask(self.calls, question, (target,), &mut self.interrupt)?;
        told.extract().map_err(|_| NOT_HELD)
    }

    fn conversions(&mut self, address: u64) -> Result<Option<u32>, Stop> {
        let py = self.calls.py();
        let told = ask(
            self.calls,
            intern!(py, "conversions"),
            (address,),
            &mut self.interrupt,
        )?;
        told.extract().map_err(|_| NOT_HELD)
    }

    fn depth(&mut self) -> Result<i64, Stop> {
        let question = intern!(self.calls.py(), "depth");
        let told = ask(self.calls, question, (), &mut self.interrupt)?;
        told.extract().map_err(|_| NOT_HELD)
    }
}
