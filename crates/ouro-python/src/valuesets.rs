//! The value sets of one function, for `ouroboros.analysis.vsa`. What it
//! computes is `ouro_analysis`.

use ouro_analysis::{
    Graph, Key, Point, Program, STACK, State, Stop, Test, Tested, Told, ValueSet, ValueSets,
};
use ouro_core::Opcode;
use ouro_sleigh::pcode::{PcodeOp, Varnode};
use pyo3::prelude::*;
use pyo3::{IntoPyObjectExt, intern};

use crate::errors::run;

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
    let unnamed = Stop::Malformed("an operation has a number that names none");
    Ok(PcodeOp {
        opcode: Opcode::from_number(opcode).ok_or(unnamed)?,
        output: output.map(varnode),
        inputs: inputs.into_iter().map(varnode).collect(),
    })
}

/// The graph the Python hands over, node by node.
fn graph(nodes: Vec<Node>, entry: Point) -> Result<Graph, Stop> {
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
pub struct Facts {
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
    /// What the Python raised when it was asked, or that its answer was of
    /// another kind, to be raised once the solve has stopped.
    raised: Option<PyErr>,
}

impl Asked<'_, '_> {
    fn answer<T>(&mut self, told: PyResult<T>) -> Result<T, Stop> {
        told.map_err(|error| {
            self.raised = Some(error);
            Stop::Unanswered
        })
    }
}

impl Program for Asked<'_, '_> {
    fn fixed(&mut self, address: u64, size: u32) -> Result<Option<u128>, Stop> {
        let question = intern!(self.known.py(), "fixed");
        let told = self.known.call_method1(question, (address, size));
        self.answer(told.and_then(|told| told.extract()))
    }

    fn leaves_memory(&mut self, address: u64) -> Result<bool, Stop> {
        let question = intern!(self.known.py(), "leaves_memory");
        let told = self.known.call_method1(question, (address,));
        self.answer(told.and_then(|told| told.extract()))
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

/// A place: its space, its offset and its size.
type Keyed = (Space, i128, u32);

fn keyed(key: &Key) -> Keyed {
    let space = if key.space == STACK {
        Space::Frame("stack")
    } else {
        Space::Numbered(key.space)
    };
    (space, key.offset, key.size)
}

/// A set: its bits, its stride, its bounds, its members rising when they are
/// listed, and whether they are offsets from the stack pointer.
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

/// A test as nested tuples, with a comparison as its p-code number.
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

/// A state: what each place holds, how often it was written, which place's
/// value plus what number it is, and what each truth value was computed from.
/// Each is a list of items in their order.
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

/// What [`value_sets`] gives back: the jumps found and, when they were asked
/// for, the state before each node in the order the nodes were given: none for
/// a node nothing leads to.
type Answer<'py> = (Jumps, Option<Vec<Option<Described<'py>>>>);

/// Solve the value sets of one function.
///
/// `nodes` is the function's graph as a list of each node's label, its
/// operations and its successors' labels, `entry` is the label it is entered
/// at, and `known` is a `Known`. With `states` the answer carries the state
/// before every node. What the program raises when it is asked is raised as it
/// is.
#[pyfunction]
pub fn value_sets<'py>(
    nodes: Vec<Node>,
    entry: Point,
    known: &Bound<'py, PyAny>,
    states: bool,
) -> PyResult<Answer<'py>> {
    let py = known.py();
    let told: Told = known.extract::<Facts>()?.into();
    let mut asked = Asked {
        known,
        raised: None,
    };
    let solved = run(|| ValueSets::new(&told, &mut asked).solve(&graph(nodes, entry)?));
    if let Some(raised) = asked.raised {
        return Err(raised);
    }
    let solved = solved?;
    let jumps = solved.jumps.iter();
    let jumps = jumps.map(|(address, targets)| (*address, targets.to_vec()));
    let before = if states {
        let each = solved.before.iter();
        let each = each.map(|state| state.as_ref().map(|state| described(py, state)).transpose());
        Some(each.collect::<PyResult<_>>()?)
    } else {
        None
    };
    Ok((jumps.collect(), before))
}
