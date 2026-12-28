//! The decompiler's `heritage`: one run of it on a function written whole.
//!
//! [`heritage`] takes the place of the steps of `Heritage.apply` in
//! `ouroboros.passes.pcode.heritage`, between `ouroboros.passes.pcode.flat.write` with
//! the language's spaces and `rebuild.build`. What it computes is `ouro_ir`.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};

use ouro_ir::{Conventions, Done, Name, Place, Runs, Second, StackArguments, Stop, Upto};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::calls::Callees;
use crate::held::Held;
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

    /// Count one run of a twin: what it made, or why the function is left
    /// to the Python, in words. `run` is what `catch_unwind` gave: a panic
    /// in the twin leaves the function to the Python like any stop, and
    /// `failed` says so.
    pub fn tally<T, S: ToString>(
        &self,
        run: std::thread::Result<Result<T, S>>,
        failed: &str,
    ) -> Result<T, String> {
        let count = |counter: &AtomicU64| counter.fetch_add(1, Ordering::Relaxed);
        match run {
            Ok(Ok(made)) => {
                count(&self.described);
                Ok(made)
            }
            Ok(Err(stop)) => {
                count(&self.left);
                Err(stop.to_string())
            }
            Err(_) => {
                count(&self.left);
                count(&self.faults);
                Err(failed.to_owned())
            }
        }
    }

    /// What the Python is given for one run of `heritage` or of `lift`,
    /// counted as [`Counts::tally`] counts it. With `hold` the function stays
    /// here, held, and the Python is given that in place of its numbers.
    pub fn answer(
        &self,
        run: std::thread::Result<Result<Done, Stop>>,
        failed: &str,
        hold: bool,
    ) -> Answer {
        match self.tally(run, failed) {
            Ok(done) => Answer::Described(Described::of(done, hold)),
            Err(why) => Answer::Left(why),
        }
    }

    /// The three counts, in the order they stand in.
    pub fn read(&self) -> (u64, u64, u64) {
        let read = |counter: &AtomicU64| counter.load(Ordering::Relaxed);
        (read(&self.described), read(&self.left), read(&self.faults))
    }
}

/// A function as the Python is given it, by the names of these fields.
#[derive(IntoPyObject)]
pub struct Described {
    /// Whether it is at rest.
    rested: bool,
    function: Function,
    /// What it takes and hands back, once that was looked for.
    signature: Option<Signature>,
    /// The functions it takes a result of two registers from.
    pairs: Vec<u64>,
    /// Where each object in its stack frame starts and how many bytes it is,
    /// once that was looked for.
    frame: Option<Vec<(i64, i64)>>,
}

/// The function itself.
#[derive(IntoPyObject)]
enum Function {
    /// As the list `rebuild.build` takes.
    Written(Vec<i64>),
    /// Held here for the pass after.
    Held(Held),
}

/// `ouro_ir::Signature`, and which registers a call of the function may leave
/// changed, where that is known.
#[derive(IntoPyObject)]
struct Signature {
    params: u32,
    returns: bool,
    real_result: Option<u32>,
    reals: Vec<(u32, u32)>,
    /// What a signature is stored with for the second register of a result.
    second: Option<&'static str>,
    registers: Vec<Told>,
    overwrites: Option<Runs>,
}

impl Described {
    fn of(done: Done, hold: bool) -> Self {
        let overwrites = done.overwrites;
        let signature = done.signature.map(|found| Signature {
            params: found.params,
            returns: found.returns,
            real_result: found.real_result,
            reals: found.reals,
            second: match found.second {
                Second::Unsaid => None,
                Second::Pair => Some("pair"),
                Second::Kept => Some("keeps"),
            },
            registers: found
                .registers
                .iter()
                .map(|home| (home.space, home.offset, home.size))
                .collect(),
            overwrites,
        });
        Self {
            rested: done.rested,
            function: if hold {
                Function::Held(Held::of(done.function))
            } else {
                Function::Written(done.function)
            },
            signature,
            pairs: done.pairs,
            frame: done.frame,
        }
    }
}

/// What [`heritage`] gives back, and `lift` of this module's neighbour.
#[derive(IntoPyObject)]
pub enum Answer {
    /// The function as it now is.
    Described(Described),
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
    integers: Vec<Told>,
    integer_result: Option<Told>,
    reals: Vec<Told>,
    by_place: bool,
    /// How far past the stack pointer a call's first argument on the stack
    /// is, how many bytes a word has, and whether a `long` has 32 bits.
    stack: Option<(i64, u32, bool)>,
    guards: Vec<String>,
    writes: Vec<(String, usize, usize)>,
    memory_bigendian: bool,
    entered: Vec<(Told, u64)>,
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
            integers: places(facts.integers),
            integer_result: facts.integer_result.map(place),
            reals: places(facts.reals),
            by_place: facts.by_place,
            stack: facts.stack.map(|(first, word, windows)| StackArguments {
                first,
                word,
                windows,
            }),
            guards: facts.guards.into_iter().map(Name::from).collect(),
            writes: facts
                .writes
                .into_iter()
                .map(|(name, to, count)| (name.into(), to, count))
                .collect(),
            memory_bigendian: facts.memory_bigendian,
            entered: facts
                .entered
                .into_iter()
                .map(|(register, held)| (place(register), held))
                .collect(),
        }
    }
}

/// Take a function as decoded through the steps of `Heritage.apply`.
///
/// `written` is the function as `flat.write` wrote it whole, which starts at
/// `entry`. `calls` answers where each call goes, and `upto` is the number of
/// an `ouro_ir::Upto`: 13 is every step, and the numbers below it stop after
/// one of the steps before. Gives the function as it then is or, when it is
/// left to the Python, the reason in words.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn heritage(
    written: Vec<i64>,
    facts: Facts,
    calls: &Bound<'_, PyAny>,
    entry: u64,
    upto: u32,
    evaluate: &Bound<'_, PyAny>,
) -> PyResult<Answer> {
    let upto = Upto::from_number(upto).ok_or_else(|| PyValueError::new_err("no such step"))?;
    let conventions = Conventions::from(facts);
    let mut asked = Asked::new(evaluate, None);
    let mut callees = Callees::new(calls);
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| {
        ouro_ir::heritage(
            &written,
            &conventions,
            entry,
            upto,
            &mut asked,
            &mut callees,
        )
    }));
    if let Some(interrupt) = asked.interrupt.or(callees.interrupt) {
        return Err(interrupt);
    }
    Ok(COUNTS.answer(run, "the compiled heritage failed", false))
}

/// How many functions the twin described, how many it left to the Python,
/// and how many of those because of a fault of its own.
#[pyfunction]
pub fn heritage_counts() -> (u64, u64, u64) {
    COUNTS.read()
}
