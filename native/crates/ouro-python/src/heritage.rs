//! The first half of the decompiler's `heritage`: one run of it on a function
//! written whole.
//!
//! [`heritage`] takes the place of the steps of `ouroboros.passes.ssa` and of
//! the `simplify` after them, between `ouroboros.passes.flat.write` with the
//! language's spaces and `flat.build`. What it computes is `ouro_ir`.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};

use ouro_ir::{Conventions, Place, Stop, Upto};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::host::Asked;

static COUNTS: Counts = Counts::new();

/// How often a twin answered for a function.
pub struct Counts {
    /// How many functions the twin described.
    described: AtomicU64,
    /// How many it left to the Python.
    left: AtomicU64,
    /// How many of those because of a fault of its own.
    faults: AtomicU64,
}

impl Counts {
    pub const fn new() -> Self {
        Self {
            described: AtomicU64::new(0),
            left: AtomicU64::new(0),
            faults: AtomicU64::new(0),
        }
    }

    /// What the Python is given for one run of a twin, counted. `run` is
    /// what `catch_unwind` gave: a panic in the twin leaves the function to
    /// the Python like any stop, and `failed` says so in words.
    pub fn answer(
        &self,
        run: std::thread::Result<Result<(bool, Vec<i64>), Stop>>,
        failed: &str,
    ) -> Answer {
        let count = |counter: &AtomicU64| counter.fetch_add(1, Ordering::Relaxed);
        match run {
            Ok(Ok(described)) => {
                count(&self.described);
                Answer::Described(described)
            }
            Ok(Err(stop)) => {
                count(&self.left);
                Answer::Left(stop.to_string())
            }
            Err(_) => {
                count(&self.left);
                count(&self.faults);
                Answer::Left(failed.to_owned())
            }
        }
    }

    /// The three counts, in the order they stand in.
    pub fn read(&self) -> (u64, u64, u64) {
        let read = |counter: &AtomicU64| counter.load(Ordering::Relaxed);
        (read(&self.described), read(&self.left), read(&self.faults))
    }
}

/// What [`heritage`] gives back, and `lift` of this module's neighbour.
#[derive(IntoPyObject)]
pub enum Answer {
    /// Whether `simplify` left the function at rest, and the function as it
    /// now is: the list `flat.build` takes.
    Described((bool, Vec<i64>)),
    /// Why the function is left to the Python, in words. Nothing was changed.
    Left(String),
}

/// A place as the Python hands it over: its space, its offset and its size.
type Told = (u32, u64, u32);

fn place((space, offset, size): Told) -> Place {
    Place {
        space,
        offset,
        size,
    }
}

fn places(told: Vec<Told>) -> Vec<Place> {
    told.into_iter().map(place).collect()
}

/// What the Python tells of the language and the calling convention: an
/// object with these attributes, each as `ouro_ir::Conventions` has it.
#[derive(FromPyObject)]
pub struct Facts {
    bigendian: bool,
    register: Option<u32>,
    unique: Option<u32>,
    ranks: Vec<u32>,
    arguments: Vec<Told>,
    results: Vec<Told>,
    unaffected: Vec<Told>,
    pointer: Told,
    extra_pop: i64,
}

impl From<Facts> for Conventions {
    fn from(facts: Facts) -> Self {
        Self {
            bigendian: facts.bigendian,
            register: facts.register,
            unique: facts.unique,
            ranks: facts.ranks,
            arguments: places(facts.arguments),
            results: places(facts.results),
            unaffected: places(facts.unaffected),
            pointer: place(facts.pointer),
            extra_pop: facts.extra_pop,
        }
    }
}

/// Put a function as decoded into SSA form and simplify it once.
///
/// `written` is the function as `flat.write` wrote it whole, and `upto` the
/// number of an `ouro_ir::Upto`: 6 is every step, and the numbers below it
/// stop after one of the steps before. Gives whether the function came to
/// rest and the list `flat.build` takes or, when the function is left to the
/// Python, the reason in words.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn heritage(
    written: Vec<i64>,
    facts: Facts,
    upto: u32,
    evaluate: &Bound<'_, PyAny>,
) -> PyResult<Answer> {
    let upto = Upto::from_number(upto).ok_or_else(|| PyValueError::new_err("no such step"))?;
    let conventions = Conventions::from(facts);
    let mut asked = Asked::new(evaluate, None);
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| {
        ouro_ir::heritage(&written, &conventions, upto, &mut asked)
    }));
    if let Some(interrupt) = asked.interrupt {
        return Err(interrupt);
    }
    Ok(COUNTS.answer(run, "the compiled heritage failed"))
}

/// How many functions the twin described, how many it left to the Python,
/// and how many of those because of a fault of its own.
#[pyfunction]
pub fn heritage_counts() -> (u64, u64, u64) {
    COUNTS.read()
}
