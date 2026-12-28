//! The value sets of one function: one solve of `ouroboros.analysis.vsa`.
//!
//! [`value_sets`] takes the place of `ValueSets(analysis, graph)` and of the
//! first half of its `jump_targets`. What it computes is `ouro_analysis`.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};

use ouro_analysis::{
    Graph, Key, Point, Program, STACK, Solved, State, Stop, Test, Tested, Told, ValueSet, ValueSets,
};
use ouro_core::Opcode;
use ouro_sleigh::pcode::{PcodeOp, Varnode};
use pyo3::prelude::*;
use pyo3::{IntoPyObjectExt, intern};

use crate::host::ask;

static COUNTS: Counts = Counts::new();

/// How often a twin answered for a function.
struct Counts {
    /// How many functions the twin described.
    described: AtomicU64,
    /// How many it left to the Python.
    left: AtomicU64,
    /// How many of those because of a fault of its own.
    faults: AtomicU64,
}

impl Counts {
    const fn new() -> Self {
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
    fn tally<T, S: ToString>(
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

    /// The three counts, in the order they stand in.
    fn read(&self) -> (u64, u64, u64) {
        let read = |counter: &AtomicU64| counter.load(Ordering::Relaxed);
        (read(&self.described), read(&self.left), read(&self.faults))
    }
}

const UNREAD: Stop = Stop("a graph or a language the twin does not read");
const RAISED: Stop = Stop("the Python raised when it was asked");
const NOT_HELD: Stop = Stop("the Python answered what the twin does not hold");
/// The Python fails when it looks up the name of such an operation.
const UNNAMED: Stop = Stop("an operation of a number that names none");

/// A place as the Python hands it over: its space, its offset and its size.
type Place = (u32, u64, u32);
/// An operation as the Python hands it over: its number, where its result
/// goes, and what it reads.
type Op = (u32, Option<Place>, Vec<Place>);
/// A node as the Python hands it over: its label, its operations and the
/// labels of its successors.
type Node = (Point, Vec<Op>, Vec<Point>);

fn varnode((space, offset, size): Place) -> Varnode {
    Varnode {
        space,
        size,
        offset,
    }
}

fn op((opcode, output, inputs): Op) -> Result<PcodeOp, Stop> {
    Ok(PcodeOp {
        opcode: Opcode::from_number(opcode).ok_or(UNNAMED)?,
        output: output.map(varnode),
        inputs: inputs.into_iter().map(varnode).collect(),
    })
}

/// The graph the Python hands over, node by node.
fn graph(nodes: &Bound<'_, PyAny>, entry: &Bound<'_, PyAny>) -> Result<Graph, Stop> {
    let nodes: Vec<Node> = nodes.extract().map_err(|_| UNREAD)?;
    let entry: Point = entry.extract().map_err(|_| UNREAD)?;
    let nodes = nodes.into_iter().map(|(label, ops, successors)| {
        let ops = ops.into_iter().map(op).collect::<Result<_, _>>()?;
        Ok((label, ops, successors))
    });
    Graph::new(nodes.collect::<Result<_, _>>()?, entry)
}

/// What the Python tells of the language and the calling convention: the
/// attributes of `ouroboros.analysis.vsa.Known`, each as
/// `ouro_analysis::Told` has it.
#[derive(FromPyObject)]
struct Facts {
    ram: u32,
    pointer: u32,
    sp: Place,
    killed: Vec<Place>,
    extra_pop: i128,
    bigendian: Vec<bool>,
}

impl From<Facts> for Told {
    fn from(facts: Facts) -> Self {
        let key = |place| Key::of(&varnode(place));
        Self {
            ram: facts.ram,
            pointer: facts.pointer,
            sp: key(facts.sp),
            killed: facts.killed.into_iter().map(key).collect(),
            extra_pop: facts.extra_pop,
            bigendian: facts.bigendian,
        }
    }
}

/// The Python's `Known`, as a solve asks it of the program.
struct Asked<'a, 'py> {
    known: &'a Bound<'py, PyAny>,
    /// What the Python raised when it was asked, to be raised again once the
    /// twin has stopped.
    raised: Option<PyErr>,
}

impl Program for Asked<'_, '_> {
    fn fixed(&mut self, address: u64, size: u32) -> Result<Option<u128>, Stop> {
        let question = intern!(self.known.py(), "fixed");
        let told = ask(self.known, question, (address, size), &mut self.raised);
        told.map_err(|_| RAISED)?.extract().map_err(|_| NOT_HELD)
    }

    fn leaves_memory(&mut self, address: u64) -> Result<bool, Stop> {
        let question = intern!(self.known.py(), "leaves_memory");
        let told = ask(self.known, question, (address,), &mut self.raised);
        told.map_err(|_| RAISED)?.extract().map_err(|_| NOT_HELD)
    }
}

/// A space as the Python names it: by its number, or `"stack"` for the
/// function's own frame.
#[derive(IntoPyObject)]
pub enum Space {
    /// A space of the language.
    Numbered(u32),
    /// The frame, by the name the Python gives it.
    Frame(&'static str),
}

/// A place as the Python's `State` keys it.
type Keyed = (Space, i128, u32);

fn keyed(key: &Key) -> Keyed {
    let space = if key.space == STACK {
        Space::Frame("stack")
    } else {
        Space::Numbered(key.space)
    };
    (space, key.offset, key.size)
}

/// A set as the fields of the Python's `ValueSet`: its bits, its stride, its
/// bounds, its members rising when they are listed, and whether they are
/// offsets from the stack pointer.
#[derive(IntoPyObject)]
pub enum Set {
    /// Plain numbers.
    Plain((u32, u128, u128, u128, Option<Vec<u128>>, bool)),
    /// Offsets from the stack pointer.
    Stack((u32, u128, i128, i128, Vec<i128>, bool)),
}

fn set(set: &ValueSet) -> Set {
    match set {
        ValueSet::Plain(plain) => {
            let members = plain.members.as_deref().map(<[u128]>::to_vec);
            Set::Plain((
                plain.bits,
                plain.stride,
                plain.low,
                plain.high,
                members,
                false,
            ))
        }
        ValueSet::Stack(stack) => {
            let members = stack.members.to_vec();
            let low = members.first().copied().unwrap_or_default();
            let high = members.last().copied().unwrap_or_default();
            Set::Stack((stack.bits, stack.stride(), low, high, members, true))
        }
    }
}

/// A test as the Python's nested tuples, with a comparison's name as its
/// p-code number.
fn test<'py>(py: Python<'py>, told: &Test) -> PyResult<Bound<'py, PyAny>> {
    match &told.what {
        Tested::Compared(found) => (
            "cmp",
            found.opcode.number(),
            keyed(&found.key),
            found.version,
            found.number,
            found.subject_first,
            found.moved,
        )
            .into_bound_py_any(py),
        Tested::Not(inner) => ("not", test(py, inner)?).into_bound_py_any(py),
        Tested::And(first, second) => {
            ("and", test(py, first)?, test(py, second)?).into_bound_py_any(py)
        }
        Tested::Or(first, second) => {
            ("or", test(py, first)?, test(py, second)?).into_bound_py_any(py)
        }
    }
}

/// A state as the four dictionaries of the Python's `State`, each as its
/// items in their order.
type Described<'py> = (
    Vec<(Keyed, Set)>,
    Vec<(Keyed, u64)>,
    Vec<(Keyed, (Keyed, u64, i128))>,
    Vec<(Keyed, Bound<'py, PyAny>)>,
);

fn described<'py>(py: Python<'py>, state: &State) -> PyResult<Described<'py>> {
    let values = state.values.iter().map(|(key, one)| (keyed(key), set(one)));
    let versions = state
        .versions
        .iter()
        .map(|(key, count)| (keyed(key), *count));
    let same = state
        .same
        .iter()
        .map(|(key, fact)| (keyed(key), (keyed(&fact.key), fact.version, fact.add)));
    let tests = state
        .tests
        .iter()
        .map(|(key, told)| Ok((keyed(key), test(py, told)?)))
        .collect::<PyResult<_>>()?;
    Ok((values.collect(), versions.collect(), same.collect(), tests))
}

/// For each computed jump whose every target is listed: the address of its
/// instruction, and the targets, rising.
type Jumps = Vec<(u64, Vec<u128>)>;

/// What [`value_sets`] gives back.
#[derive(IntoPyObject)]
pub enum Answer<'py> {
    /// The jumps found and, when they were asked for, the state before each
    /// node in the order the nodes were given: none for a node nothing
    /// leads to.
    Solved((Jumps, Option<Vec<Option<Described<'py>>>>)),
    /// Why the function is left to the Python, in words.
    Left(String),
}

/// Solve the value sets of one function.
///
/// `nodes` is the function's graph as a list of each node's label, its
/// operations and its successors' labels, `entry` is the label it is entered
/// at, and `known` is the Python's `Known`. With `states` the answer carries
/// the state before every node, for a test to hold against the Python's.
/// Gives the jumps found or, when the function is left to the Python, the
/// reason in words.
#[pyfunction]
pub fn value_sets<'py>(
    nodes: &Bound<'py, PyAny>,
    entry: &Bound<'py, PyAny>,
    known: &Bound<'py, PyAny>,
    states: bool,
) -> PyResult<Answer<'py>> {
    let py = known.py();
    let mut asked = Asked {
        known,
        raised: None,
    };
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| -> Result<Solved, Stop> {
        let graph = graph(nodes, entry)?;
        let told: Told = known.extract::<Facts>().map_err(|_| UNREAD)?.into();
        ValueSets::new(&told, &mut asked).solve(&graph)
    }));
    if let Some(raised) = asked.raised {
        return Err(raised);
    }
    let solved = match COUNTS.tally(run, "the compiled value sets failed") {
        Ok(solved) => solved,
        Err(why) => return Ok(Answer::Left(why)),
    };
    let jumps = solved.jumps.iter();
    let jumps = jumps.map(|(address, targets)| (*address, targets.to_vec()));
    let before = if states {
        let each = solved.before.iter();
        let each = each.map(|state| state.as_ref().map(|state| described(py, state)).transpose());
        Some(each.collect::<PyResult<_>>()?)
    } else {
        None
    };
    Ok(Answer::Solved((jumps.collect(), before)))
}

/// How many functions the twin solved, how many it left to the Python, and
/// how many of those because of a fault of its own.
#[pyfunction]
pub fn value_sets_counts() -> (u64, u64, u64) {
    COUNTS.read()
}
