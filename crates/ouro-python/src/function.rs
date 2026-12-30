//! A function between two passes.
//!
//! [`Function`] is a function as a compiled pass left it. The pass after it
//! goes on with it here, and no xDSL object is made for it until a pass needs
//! one: `ouroboros.passes.pcode.rebuild.lay_out` then gives
//! [`Function::numbers`] to `rebuild.build`.
//!
//! The second half is for the handles of `ouroboros.ir`: a question or a
//! change about one operation, value or block, each by its number.

use ouro_ir::edit::{New, Put, Source};
use ouro_ir::{BlockId, Name, OpId, Stop, ValueId};
use pyo3::exceptions::PyIndexError;
use pyo3::prelude::*;

use crate::attributes;
use crate::errors::{self, refused};
use crate::simplify::{groups_of, with_memory};

/// A function, which the compiled passes work on.
#[pyclass(module = "_ouro")]
pub struct Function {
    held: ouro_ir::Function,
}

impl From<ouro_ir::Function> for Function {
    fn from(held: ouro_ir::Function) -> Self {
        Self { held }
    }
}

#[pymethods]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
impl Function {
    /// The function that `flat.write` wrote whole, with the language's spaces.
    /// Raises `IrError` when the numbers are none.
    #[new]
    fn new(numbers: Vec<i64>) -> PyResult<Self> {
        errors::run(|| ouro_ir::Function::from_numbers(&numbers)).map(Self::from)
    }

    /// The function, as the list `rebuild.build` takes.
    fn numbers(&self) -> PyResult<Vec<i64>> {
        errors::run(|| self.held.to_numbers())
    }

    /// Whether a rule of `groups` has an answer for some computation of the
    /// function. Raises `IrError` when that cannot be told.
    #[pyo3(signature = (groups, variables = 0))]
    fn fits(&mut self, groups: Vec<String>, variables: usize) -> PyResult<bool> {
        let groups = groups_of(&groups, variables)?;
        errors::run(|| self.held.fits(&groups))
    }

    /// Run the rules of `groups` and the clean-ups until nothing changes.
    ///
    /// Gives whether the function came to rest. It is still what it was where
    /// `IrError` is raised.
    #[pyo3(signature = (groups, variables = 0))]
    fn simplify(&mut self, groups: Vec<String>, variables: usize) -> PyResult<bool> {
        let groups = groups_of(&groups, variables)?;
        let mut left = self.held.clone();
        let rested = errors::run(|| left.simplify(&groups))?;
        self.held = left;
        Ok(rested)
    }

    /// `settle` of the function, as the function of this name in this module
    /// does it. Gives what `simplify` gives. It is still what it was where
    /// `IrError` or what `stored` raised is raised.
    #[pyo3(signature = (groups, stored, variables = 0))]
    fn settle(
        &mut self,
        groups: Vec<String>,
        stored: &Bound<'_, PyAny>,
        variables: usize,
    ) -> PyResult<bool> {
        let groups = groups_of(&groups, variables)?;
        let mut left = self.held.clone();
        let rested = with_memory(stored, |memory| -> Result<_, Stop> {
            left.settle(&groups, memory)
        })?;
        self.held = left;
        Ok(rested)
    }

    /// The function a text says, in MLIR's generic form. `spaces` are the
    /// names of the address spaces, by their numbers.
    #[staticmethod]
    fn read(text: &str, spaces: Vec<String>) -> PyResult<Self> {
        let read = ouro_ir::Function::from_text(text, &names(spaces));
        read.map(Self::from).map_err(refused)
    }

    /// The function as such a text.
    fn text(&self, spaces: Vec<String>) -> String {
        self.held.to_text("f", &names(spaces))
    }

    /// The number of every operation, one before what its regions hold; or,
    /// with a `name`, those it is the name of.
    #[pyo3(signature = (name = None))]
    fn operations(&self, name: Option<&str>) -> Vec<u32> {
        let found = name.map_or_else(|| self.held.operations(), |name| self.held.named(name));
        numbers(&found, OpId::number)
    }

    /// The blocks of the function, without those that an operation holds.
    fn blocks(&self) -> Vec<u32> {
        numbers(&self.held.all_blocks(), BlockId::number)
    }

    /// Whether an operation is still part of the function.
    fn has(&self, op: u32) -> PyResult<bool> {
        Ok(self.held.has(self.op(op)?))
    }

    /// Whether a value is still part of the function.
    fn has_value(&self, value: u32) -> PyResult<bool> {
        Ok(self.held.has_value(self.value(value)?))
    }

    /// Whether a block is still part of the function.
    fn has_block(&self, block: u32) -> PyResult<bool> {
        Ok(self.held.has_block(self.block(block)?))
    }

    /// An operation's name in the text form. A removed one still has it.
    fn name(&self, op: u32) -> PyResult<String> {
        Ok(self.held.name_of(self.op(op)?))
    }

    /// An operation's name, with the address it came from.
    fn told(&self, op: u32) -> PyResult<String> {
        Ok(self.held.told(self.op(op)?))
    }

    /// The address of the instruction an operation came from.
    fn at(&self, op: u32) -> PyResult<Option<u64>> {
        self.held.address_of(self.op(op)?).map_err(refused)
    }

    /// The block an operation is in.
    fn block_of(&self, op: u32) -> PyResult<u32> {
        let block = self.held.block_of(self.op(op)?).map_err(refused)?;
        Ok(block.number())
    }

    /// The values an operation reads, in order.
    fn operands(&self, op: u32) -> PyResult<Vec<u32>> {
        let read = self.held.read_by(self.op(op)?).map_err(refused)?;
        Ok(numbers(read, ValueId::number))
    }

    /// The values an operation makes, in order.
    fn results(&self, op: u32) -> PyResult<Vec<u32>> {
        let made = self.held.made_by(self.op(op)?).map_err(refused)?;
        Ok(numbers(&made, ValueId::number))
    }

    /// The blocks an operation leads to, in order.
    fn successors(&self, op: u32) -> PyResult<Vec<u32>> {
        let led_to = self.held.led_to_by(self.op(op)?).map_err(refused)?;
        Ok(numbers(led_to, BlockId::number))
    }

    /// The blocks of each region an operation holds.
    fn regions(&self, op: u32) -> PyResult<Vec<Vec<u32>>> {
        let held = self.held.held_by(self.op(op)?).map_err(refused)?;
        let regions = held.iter().map(|blocks| numbers(blocks, BlockId::number));
        Ok(regions.collect())
    }

    /// What an operation carries, by the names the text form has for it.
    fn properties<'py>(
        &self,
        py: Python<'py>,
        op: u32,
    ) -> PyResult<Vec<(String, Bound<'py, PyAny>)>> {
        let kind = self.held.kind_of(self.op(op)?).map_err(refused)?;
        let held = kind.properties();
        held.iter()
            .map(|(name, attr)| Ok((name.to_string(), attributes::shown(py, attr)?)))
            .collect()
    }

    /// What makes a value: whether it is an operation and not a block, the
    /// number of that, and as which of its results or arguments.
    fn source(&self, value: u32) -> PyResult<(bool, u32, u32)> {
        Ok(match self.held.source_of(self.value(value)?) {
            Source::Result(op, index) => (true, op.number(), index),
            Source::Argument(block, index) => (false, block.number(), index),
        })
    }

    /// How many bits a value has, or `None` for one that has no width.
    fn bits(&self, value: u32) -> PyResult<Option<u32>> {
        Ok(self.held.bits_of(self.value(value)?))
    }

    /// The operations that read a value, each with which of its operands it
    /// is, newest first.
    fn readers(&self, value: u32) -> PyResult<Vec<(u32, u32)>> {
        let readers = self.held.readers_of(self.value(value)?);
        let readers = readers.into_iter().map(|(op, index)| (op.number(), index));
        Ok(readers.collect())
    }

    /// Whether two values are one, or are worked out alike.
    fn say_the_same(&self, left: u32, right: u32) -> PyResult<bool> {
        let (left, right) = (self.value(left)?, self.value(right)?);
        Ok(self.held.say_the_same(left, right))
    }

    /// The operations of a block, in order.
    fn block_operations(&self, block: u32) -> PyResult<Vec<u32>> {
        let ops = self.held.all_ops_of(self.block(block)?);
        Ok(numbers(&ops, OpId::number))
    }

    /// The arguments of a block, in order.
    fn arguments(&self, block: u32) -> PyResult<Vec<u32>> {
        let held = self.held.arguments_of(self.block(block)?);
        Ok(numbers(held, ValueId::number))
    }

    /// Put a new operation into the function, and give its number.
    ///
    /// `where` is `before`, `after` or `instead` of the operation of the
    /// number `beside`, or `last` in the block of that number.
    #[expect(clippy::too_many_arguments, reason = "an operation has as many parts")]
    fn put(
        &mut self,
        name: &str,
        reads: Vec<u32>,
        bits: Vec<u32>,
        properties: Vec<(String, Bound<'_, PyAny>)>,
        leads_to: Vec<u32>,
        at: Option<u64>,
        r#where: &str,
        beside: u32,
    ) -> PyResult<u32> {
        let new = New {
            name: name.into(),
            held: attributes::all_of(properties)?,
            reads: self.values(&reads)?,
            bits,
            leads_to: leads_to
                .into_iter()
                .map(|block| self.block(block))
                .collect::<PyResult<_>>()?,
            at,
        };
        let place = match r#where {
            "before" => Put::Before(self.op(beside)?),
            "after" => Put::After(self.op(beside)?),
            "instead" => Put::InsteadOf(self.op(beside)?),
            _ => Put::Last(self.block(beside)?),
        };
        let made = self.held.put(&new, place).map_err(refused)?;
        Ok(made.number())
    }

    /// Have what reads the values of an operation read these, and remove it.
    fn give_way(&mut self, op: u32, to: Vec<u32>) -> PyResult<()> {
        let (op, to) = (self.op(op)?, self.values(&to)?);
        self.held.give_way(op, &to).map_err(refused)
    }

    /// Take an operation that nothing reads out of the function.
    fn remove(&mut self, op: u32) -> PyResult<()> {
        let op = self.op(op)?;
        self.held.remove(op).map_err(refused)
    }

    /// Have an operation read another value as one of its operands.
    fn have_read(&mut self, op: u32, index: usize, value: u32) -> PyResult<()> {
        let (op, value) = (self.op(op)?, self.value(value)?);
        self.held.have_read(op, index, value).map_err(refused)
    }

    /// What is amiss in the function, with the address it is at, or `None`.
    fn fault(&self) -> Option<(Option<u64>, String)> {
        let fault = self.held.check().err()?;
        Some((fault.at, fault.what))
    }
}

/// What numbers from Python stand for.
impl Function {
    fn op(&self, number: u32) -> PyResult<OpId> {
        self.held.op_numbered(number).ok_or_else(nothing)
    }

    fn value(&self, number: u32) -> PyResult<ValueId> {
        self.held.value_numbered(number).ok_or_else(nothing)
    }

    fn block(&self, number: u32) -> PyResult<BlockId> {
        self.held.block_numbered(number).ok_or_else(nothing)
    }

    fn values(&self, numbers: &[u32]) -> PyResult<Vec<ValueId>> {
        numbers.iter().map(|number| self.value(*number)).collect()
    }
}

fn names(spaces: Vec<String>) -> Vec<Name> {
    spaces.into_iter().map(Name::from).collect()
}

fn nothing() -> PyErr {
    PyIndexError::new_err("the function has nothing of this number")
}

fn numbers<T: Copy>(ids: &[T], number: impl Fn(T) -> u32) -> Vec<u32> {
    ids.iter().map(|id| number(*id)).collect()
}
