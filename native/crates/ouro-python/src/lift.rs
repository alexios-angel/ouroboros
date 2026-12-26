//! Lifting: one function made from the bytes of its blocks and taken through
//! `heritage`, with no Python object made for the function as decoded.
//!
//! [`lift`] takes the place of `ouroboros.passes.pcode.lift.lift_function`, of
//! `ouroboros.passes.pcode.flat.write` and of [`heritage`](crate::heritage::heritage)
//! after them. What it computes is `ouro_ir::lift`. The instructions that
//! asks for are decoded here by `ouro_sleigh`, each from the bytes
//! `Analysis.pcode` of `ouroboros.analysis.session` would show its decoder.
//! Everything else it asks goes to `ouroboros.passes.pcode.lift.Facts`.

use std::panic::{AssertUnwindSafe, catch_unwind};

use ouro_ir::{Callee, Conventions, Layout, Machine, Program, Stop, Upto, Userop};
use ouro_sleigh::decoder::decode;
use ouro_sleigh::image;
use ouro_sleigh::pcode::{PcodeOp, Varnode};
use pyo3::call::PyCallArgs;
use pyo3::exceptions::PyValueError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};

use crate::calls::Callees;
use crate::decoder::Image;
use crate::heritage::{Answer, Counts, Facts};
use crate::host::{Asked, NOT_HELD, ask, raised};

static COUNTS: Counts = Counts::new();

/// What the Python tells of the language and of how the program's
/// instructions are decoded: an object with these attributes. The last five
/// are as `ouro_ir::Machine` has them.
#[derive(FromPyObject)]
pub struct Decoding<'py> {
    /// The language, as `ouroboros.sleigh.image` laid it out.
    image: Bound<'py, Image>,
    /// The context every instruction of the program is decoded in.
    context: u64,
    /// How many bytes a decoder is shown: `WINDOW` of `analysis/session.py`.
    window: usize,
    ram: u32,
    spaces: u32,
    pointer_size: u32,
    computations: Vec<u32>,
    unimplemented: u32,
}

/// One of the function's blocks: where it starts, where it ends, and the
/// program's bytes from its start to a decoder's window past its end.
type Block<'py> = (u64, u64, Bound<'py, PyBytes>);

/// A varnode as the Python hands it over: its space, its offset and its size.
type Told = (u32, u64, u32);

fn varnode((space, offset, size): Told) -> Varnode {
    Varnode {
        space,
        size,
        offset,
    }
}

/// The program as lifting asks it.
struct Shown<'a, 'py> {
    image: &'a image::Image,
    context: u64,
    window: usize,
    blocks: &'a [Block<'py>],
    /// `ouroboros.passes.pcode.lift.Facts`, with each name the language has for
    /// something given as the number `flat.py` writes it as.
    facts: &'a Bound<'py, PyAny>,
    /// What the Python raised that is no error of its own, to be raised
    /// again once the twin has stopped.
    interrupt: Option<PyErr>,
}

impl<'py> Shown<'_, 'py> {
    /// Ask the Python's facts the question of this name.
    fn ask<A>(
        &mut self,
        question: &Bound<'py, PyString>,
        arguments: A,
    ) -> Result<Bound<'py, PyAny>, Stop>
    where
        A: PyCallArgs<'py>,
    {
        ask(self.facts, question, arguments, &mut self.interrupt)
    }
}

impl Program for Shown<'_, '_> {
    fn pcode(&mut self, span: usize, address: u64, ops: &mut Vec<PcodeOp>) -> Result<u32, Stop> {
        // An instruction the decoder here does not take is met again by the
        // Python's own lifting, which does with it what it always did.
        const PYTHONS: Stop = Stop::NotRepeated("an instruction the Python has to decode");
        let rest = self
            .blocks
            .get(span)
            .and_then(|(start, _, bytes)| {
                let from = usize::try_from(address.checked_sub(*start)?).ok()?;
                bytes.as_bytes().get(from..)
            })
            .ok_or(Stop::NotRepeated(
                "an instruction outside the bytes of its block",
            ))?;
        let shown = &rest[..rest.len().min(self.window)];
        let instruction = decode(self.image, shown, address, self.context).map_err(|_| PYTHONS)?;
        ops.clear();
        instruction
            .pcode(self.image, shown, address, ops)
            .map_err(|_| PYTHONS)?;
        Ok(instruction.length())
    }

    fn callee(&mut self, target: u64) -> Result<Callee, Stop> {
        let py = self.facts.py();
        let told = self.ask(intern!(py, "callee"), (target,))?;
        if let Ok(function) = told.extract::<u64>() {
            return Ok(Callee::Function(function));
        }
        let register = told.extract::<Told>().map_err(|_| NOT_HELD)?;
        Ok(Callee::Held(varnode(register)))
    }

    fn no_return(&mut self, address: u64, direct: Option<u64>) -> Result<bool, Stop> {
        let py = self.facts.py();
        let told = self.ask(intern!(py, "no_return"), (address, direct))?;
        // The Python asks no more of the answer than whether it is true.
        told.is_truthy()
            .map_err(|error| raised(py, error, &mut self.interrupt))
    }

    fn jumps(&mut self, address: u64) -> Result<Vec<u64>, Stop> {
        let py = self.facts.py();
        let told = self.ask(intern!(py, "jumps"), (address,))?;
        told.extract().map_err(|_| NOT_HELD)
    }

    fn userop(&mut self, address: u64, index: u64, has_output: bool) -> Result<Userop, Stop> {
        let py = self.facts.py();
        let told = self.ask(intern!(py, "userop"), (address, index, has_output))?;
        if let Ok(name) = told.extract::<u32>() {
            return Ok(Userop::Named(name));
        }
        let (label, taken, result): (u32, Vec<Told>, Told) =
            told.extract().map_err(|_| NOT_HELD)?;
        Ok(Userop::Service {
            label,
            taken: taken.into_iter().map(varnode).collect(),
            result: varnode(result),
        })
    }
}

/// Lift the function at `entry` and take it through `heritage`.
///
/// `decoding` and `facts` say what the Python knows of the language and the
/// calling convention. `program` answers what lifting asks of the program,
/// and `calls` where each call goes. `blocks` are the function's blocks,
/// lowest first, each with its bytes. `upto` is the number of an
/// `ouro_ir::Upto`, and what is given back is what
/// [`heritage`](crate::heritage::heritage) gives for the function as the
/// Python would have lifted and written it. With `hold` the function is
/// given as a [`Held`](crate::held::Held), for the pass after to go on from.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
#[expect(
    clippy::too_many_arguments,
    reason = "each is one thing the Python hands over, as it has it"
)]
pub fn lift<'py>(
    decoding: Decoding<'py>,
    facts: Facts,
    program: &Bound<'py, PyAny>,
    calls: &Bound<'py, PyAny>,
    entry: u64,
    blocks: Vec<Block<'py>>,
    upto: u32,
    evaluate: &Bound<'py, PyAny>,
    hold: bool,
) -> PyResult<Answer> {
    let upto = Upto::from_number(upto).ok_or_else(|| PyValueError::new_err("no such step"))?;
    let machine = Machine {
        ram: decoding.ram,
        spaces: decoding.spaces,
        pointer_size: decoding.pointer_size,
        computations: decoding.computations.iter().copied().collect(),
        unimplemented: decoding.unimplemented,
    };
    let conventions = Conventions::from(facts);
    let spans: Vec<(u64, u64)> = blocks
        .iter()
        .map(|(start, stop, _)| (*start, *stop))
        .collect();
    let mut shown = Shown {
        image: &decoding.image.get().inner,
        context: decoding.context,
        window: decoding.window,
        blocks: &blocks,
        facts: program,
        interrupt: None,
    };
    let layout = Layout {
        entry,
        spans: &spans,
    };
    let mut asked = Asked::new(evaluate, None);
    let mut callees = Callees::new(calls);
    // A panic in the twin leaves the function to the Python, like any stop.
    let run = catch_unwind(AssertUnwindSafe(|| {
        ouro_ir::lift(
            &mut shown,
            &machine,
            layout,
            &conventions,
            upto,
            &mut asked,
            &mut callees,
        )
    }));
    let interrupt = shown.interrupt.or(asked.interrupt).or(callees.interrupt);
    if let Some(interrupt) = interrupt {
        return Err(interrupt);
    }
    Ok(COUNTS.answer(run, "the compiled lifting failed", hold))
}

/// How many functions the twin lifted, how many it left to the Python, and
/// how many of those because of a fault of its own.
#[pyfunction]
pub fn lift_counts() -> (u64, u64, u64) {
    COUNTS.read()
}
