//! Lifting: one function made from the bytes of its blocks and taken through
//! `heritage`, with no Python object made for the function as decoded.
//!
//! What it computes is `ouro_ir::lift_by_steps`. The instructions that asks for are
//! decoded here by `ouro_sleigh`, each in the context of its address.
//! Everything else it asks goes to `ouroboros.passes.pcode.lift.Facts`.

use ouro_ir::{Callee, Conventions, Layout, Machine, Program, Stop, Upto, Userop};
use ouro_sleigh::decoder::decode;
use ouro_sleigh::image;
use ouro_sleigh::pcode::{Ops, Pcode, Varnode};
use pyo3::call::PyCallArgs;
use pyo3::exceptions::{PyLookupError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};

use crate::calls::Callees;
use crate::contexts::ContextDatabase;
use crate::decoder::{Image, run};
use crate::errors;
use crate::heritage::{Described, Facts};
use crate::host::{NOT_HELD, ask, stopped};

/// What the Python tells of the language and of how the program's
/// instructions are decoded: an object with these attributes. The last three
/// are as `ouro_ir::Machine` has them.
#[derive(FromPyObject)]
pub struct Decoding<'py> {
    /// The language, as `ouroboros.sleigh.image` laid it out.
    image: Bound<'py, Image>,
    /// The context each address of the program is decoded in.
    contexts: Bound<'py, ContextDatabase>,
    /// How many bytes a decoder is shown: `WINDOW` of `analysis/session.py`.
    window: usize,
    ram: u32,
    spaces: u32,
    pointer_size: u32,
}

impl From<&Decoding<'_>> for Machine {
    fn from(told: &Decoding<'_>) -> Self {
        Self {
            ram: told.ram,
            spaces: told.spaces,
            pointer_size: told.pointer_size,
        }
    }
}

/// One of the function's blocks: where it starts, where it ends, and the
/// program's bytes from its start to a decoder's window past its end. There are
/// none where one read does not give them: each instruction is read then.
type Block<'py> = (u64, u64, Option<Bound<'py, PyBytes>>);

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
    contexts: &'a Bound<'py, ContextDatabase>,
    window: usize,
    blocks: &'a [Block<'py>],
    /// `ouroboros.passes.pcode.lift.Facts`.
    facts: &'a Bound<'py, PyAny>,
    /// What the Python raised when it was asked, or what is wrong with an
    /// instruction: raised once the lifting has stopped.
    raised: Option<PyErr>,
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
        ask(self.facts, question, arguments, &mut self.raised)
    }

    /// Decode the instruction that `bytes` start with, and give its length.
    fn decoded(&self, bytes: &[u8], address: u64, ops: &mut Pcode) -> PyResult<u32> {
        let context = self.contexts.borrow().inner.get(address);
        let instruction = run(|| decode(self.image, bytes, address, context))?;
        for change in instruction.commits() {
            let mut contexts = self.contexts.borrow_mut();
            contexts
                .inner
                .set(change.address, change.mask, change.value);
        }
        let mut own = Vec::new();
        run(|| instruction.pcode(self.image, bytes, address, &mut own))?;
        ops.clear();
        ops.extend(&own);
        Ok(instruction.length())
    }
}

impl<'held> Program<'held> for Shown<'_, '_> {
    fn pcode(
        &mut self,
        span: usize,
        address: u64,
        ops: &mut Pcode,
    ) -> Result<(u32, Option<Ops<'held>>), Stop> {
        let (start, _, block) = &self.blocks[span];
        let read;
        let bytes = if let Some(block) = block {
            let from = usize::try_from(address - start).map_err(|_| NOT_HELD)?;
            block.as_bytes().get(from..).ok_or(NOT_HELD)?
        } else {
            read = self.ask(intern!(self.facts.py(), "read"), (address,))?;
            read.cast::<PyBytes>().map_err(|_| NOT_HELD)?.as_bytes()
        };
        let shown = &bytes[..bytes.len().min(self.window)];
        let decoded = self.decoded(shown, address, ops);
        let length = decoded.map_err(|error| stopped(error, &mut self.raised))?;
        Ok((length, None))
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
            .map_err(|error| stopped(error, &mut self.raised))
    }

    fn jumps(&mut self, address: u64) -> Result<Vec<u64>, Stop> {
        let py = self.facts.py();
        let told = self.ask(intern!(py, "jumps"), (address,))?;
        told.extract().map_err(|_| NOT_HELD)
    }

    fn userop(&mut self, address: u64, index: u64, has_output: bool) -> Result<Userop, Stop> {
        let py = self.facts.py();
        let told = self.ask(intern!(py, "userop"), (address, index, has_output))?;
        if let Ok(name) = told.extract::<String>() {
            return Ok(Userop::Named(name.into()));
        }
        let (label, taken, result): (String, Vec<Told>, Told) =
            told.extract().map_err(|_| NOT_HELD)?;
        Ok(Userop::Service {
            label: label.into(),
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
/// `ouro_ir::Upto`: at 0 the function is as it was decoded. What is given back
/// is what [`heritage`](crate::heritage::heritage) gives. With `hold` the
/// function is given as a [`Function`](crate::function::Function), for the pass after to
/// go on from.
///
/// Raises what `program` or `calls` raised, `DecodeError` where there is no
/// instruction, `LookupError` where no block starts at `entry`, or `IrError`
/// when it cannot go on.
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
    hold: bool,
) -> PyResult<Described> {
    let upto = Upto::from_number(upto).ok_or_else(|| PyValueError::new_err("no such step"))?;
    if blocks.iter().all(|(start, _, _)| *start != entry) {
        let text = format!("no code was found at the function's entry, {entry:#x}");
        return Err(PyLookupError::new_err(text));
    }
    let machine = Machine::from(&decoding);
    let conventions = Conventions::from(facts);
    let spans = blocks.iter().map(|(start, stop, _)| (*start, *stop));
    let spans: Vec<(u64, u64)> = spans.collect();
    let mut shown = Shown {
        image: &decoding.image.get().inner,
        contexts: &decoding.contexts,
        window: decoding.window,
        blocks: &blocks,
        facts: program,
        raised: None,
    };
    let layout = Layout {
        entry,
        spans: &spans,
    };
    let mut callees = Callees::new(calls);
    let done = errors::run(|| {
        ouro_ir::lift_by_steps(
            &mut shown,
            &machine,
            layout,
            &conventions,
            upto,
            &mut callees,
        )
    });
    let raised = shown.raised.or(callees.raised);
    raised
        .map_or(done, Err)
        .and_then(|done| errors::run(|| Described::of(done, hold)))
}
