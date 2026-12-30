//! The decompiler's `heritage`: one run of it on a function written whole, by
//! `ouroboros.passes.pcode.flat.write` with the names of the language's spaces.
//! `rebuild.build` makes the function it gives back. What it computes is
//! `ouro_ir`.

use ouro_ir::{Conventions, Done, Name, Place, Runs, Second, StackArguments, Stop, Upto};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::calls::Callees;
use crate::errors;
use crate::function::Function;

/// A function as the Python is given it, by the names of these fields.
#[derive(IntoPyObject)]
pub struct Described {
    /// Whether it is at rest.
    rested: bool,
    function: Handed,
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
#[expect(clippy::large_enum_variant, reason = "one is made for each call")]
enum Handed {
    /// As the list `rebuild.build` takes.
    Written(Vec<i64>),
    /// Held here for the pass after.
    Held(Function),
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
    /// Each with the number of its space, which the stack has none of.
    registers: Vec<(Option<u32>, i128, u32)>,
    overwrites: Option<Runs>,
}

impl Described {
    /// With `hold` the function stays here, held, and the Python is given that
    /// in place of its numbers.
    pub fn of(done: Done, hold: bool) -> Result<Self, Stop> {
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
                .map(|home| match home.stack_offset() {
                    Some(offset) => (None, offset.into(), home.size),
                    None => (Some(home.space), home.offset.into(), home.size),
                })
                .collect(),
            overwrites,
        });
        Ok(Self {
            rested: done.rested,
            function: if hold {
                Handed::Held(done.function.into())
            } else {
                Handed::Written(done.function.to_numbers()?)
            },
            signature,
            pairs: done.pairs,
            frame: done.frame,
        })
    }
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

/// Take a function as decoded through the steps of `heritage`.
///
/// `written` is the function as `flat.write` wrote it whole, which starts at
/// `entry`. `calls` answers where each call goes, and `upto` is the number of
/// an `ouro_ir::Upto`: 13 is every step, and the numbers below it stop after
/// one of the steps before. Gives the function as it then is.
///
/// Raises what `calls` raised, or `IrError` when it cannot go on.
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
) -> PyResult<Described> {
    let upto = Upto::from_number(upto).ok_or_else(|| PyValueError::new_err("no such step"))?;
    let conventions = Conventions::from(facts);
    let mut callees = Callees::new(calls);
    let done = errors::run(|| ouro_ir::heritage(&written, &conventions, entry, upto, &mut callees));
    callees
        .raised
        .map_or(done, Err)
        .and_then(|done| errors::run(|| Described::of(done, false)))
}
