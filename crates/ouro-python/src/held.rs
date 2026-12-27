//! A function between two compiled passes.
//!
//! [`Held`] is a function as a twin left it, kept as the numbers it is
//! written whole in. The pass after it asks its question of those numbers
//! here, and no Python object is made for the function until a pass needs
//! one: `ouroboros.passes.context.laid_out` then gives [`Held::numbers`] to
//! `rebuild.build`.
//!
// ponytail: every question reads the numbers into a function of its own, so
// that it sees exactly what it would see of a function the Python wrote. Keep
// the function itself when a profile shows the reading.

use std::panic::{AssertUnwindSafe, catch_unwind};

use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::heritage::Counts;
use crate::host::Asked;
use crate::simplify::{Told, groups_of};

static COUNTS: Counts = Counts::new();

/// A function the twins hold: written whole, as `flat.write` writes one with
/// the language's spaces.
#[pyclass(frozen, module = "_ouro")]
pub struct Held {
    numbers: Vec<i64>,
}

/// What [`Held::fits`] gives back.
#[derive(IntoPyObject)]
pub enum Fits {
    /// Whether a rule has an answer.
    Said(bool),
    /// Why the question is left to the Python, in words.
    Left(String),
}

/// What [`Held::simplified`] gives back.
#[derive(IntoPyObject)]
pub enum Simplified {
    /// What `simplify` answered, and the function as it then is.
    Described((i64, Held)),
    /// Why the function is left to the Python, in words. It is held as it was.
    Left(String),
}

impl Held {
    /// Hold a function written whole.
    pub const fn of(numbers: Vec<i64>) -> Self {
        Self { numbers }
    }
}

#[pymethods]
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
    /// function: `any_fits` of `ouroboros.passes.pcode.rules`. `groups` are told as
    /// `simplify` is told them. Gives the answer or, when the question is
    /// left to the Python, the reason in words.
    fn fits(&self, groups: Vec<Told>, evaluate: &Bound<'_, PyAny>) -> PyResult<Fits> {
        let groups = groups_of(groups)?;
        let mut asked = Asked::new(evaluate, None);
        // A panic in the twin leaves the question to the Python, like any stop.
        let run = catch_unwind(AssertUnwindSafe(|| {
            ouro_ir::fits(&self.numbers, &groups, &mut asked)
        }));
        if let Some(interrupt) = asked.interrupt {
            return Err(interrupt);
        }
        Ok(match COUNTS.tally(run, "the compiled rules failed") {
            Ok(said) => Fits::Said(said),
            Err(why) => Fits::Left(why),
        })
    }

    /// `simplify` of the function with the rules of `groups` and, with
    /// `look`, the look at what is left for the folds of `settle`. Gives what
    /// `ouroboros.passes.pcode.simplify._run` answers for it and the function as it
    /// then is or, when it is left to the Python, the reason in words.
    fn simplified(
        &self,
        groups: Vec<Told>,
        look: bool,
        evaluate: &Bound<'_, PyAny>,
    ) -> PyResult<Simplified> {
        let groups = groups_of(groups)?;
        let mut asked = Asked::new(evaluate, None);
        // A panic in the twin leaves the function to the Python, like any stop.
        let run = catch_unwind(AssertUnwindSafe(|| {
            ouro_ir::simplify_whole(&self.numbers, &groups, look, &mut asked)
        }));
        if let Some(interrupt) = asked.interrupt {
            return Err(interrupt);
        }
        Ok(match COUNTS.tally(run, "the compiled simplify failed") {
            Ok((answered, numbers)) => Simplified::Described((answered, Self::of(numbers))),
            Err(why) => Simplified::Left(why),
        })
    }
}

/// How many questions the twins answered of functions they hold, how many
/// they left to the Python, and how many of those because of a fault of
/// their own.
#[pyfunction]
pub fn held_counts() -> (u64, u64, u64) {
    COUNTS.read()
}
