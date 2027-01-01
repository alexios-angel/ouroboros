//! The value each variable has, while a walk goes over a function.

use ouro_core::Opcode::{IntSExt, IntZExt, Piece};
use ouro_core::number::Number;

use super::variables::{Part, Variables};
use crate::Stop;
use crate::function::{BlockId, Function, OpId, ValueId};
use crate::kinds::{Kind, Pcode};
use crate::lift::{At, Registers};
use crate::make::constant_of;
use crate::repeats::Met;
use crate::rewrite::Apply;
use crate::ssa::{Parts, read_part, write_part};

/// What a variable holds: a value in some of its bytes. Nobody reads the others.
#[derive(Clone, Copy)]
struct Held {
    value: ValueId,
    /// How many bytes of the variable are below the value's.
    below: u32,
    size: u32,
}

/// The value each variable has where the walk has come to.
pub(super) struct Values<'a> {
    pub variables: &'a Variables,
    /// None for one that nobody reads before it is written again.
    now: Vec<Option<Held>>,
    /// The variables that were given a value, in order, with what each held
    /// before.
    before: Vec<(usize, Option<Held>)>,
    /// Whether nobody reads the bytes beside what is written next before all of its
    /// variable is written again.
    pub is_alone: bool,
    /// Asked of each computation as it is made.
    pub rules: Apply,
    /// The computations made so far, so that none is made twice.
    pub met: Met,
    /// The block all constants are in, which comes before the others.
    head: BlockId,
}

impl<'a> Values<'a> {
    pub(super) fn of(variables: &'a Variables, head: BlockId, (rules, met): (Apply, Met)) -> Self {
        Self {
            variables,
            now: vec![None; variables.whole.len()],
            before: Vec::new(),
            is_alone: false,
            rules,
            met,
            head,
        }
    }

    /// Have a variable hold a value from now on.
    pub(super) fn set(&mut self, variable: usize, value: ValueId) {
        let size = self.variables.whole[variable].size;
        self.hold(
            variable,
            Held {
                value,
                below: 0,
                size,
            },
        );
    }

    fn hold(&mut self, variable: usize, held: Held) {
        let before = self.now[variable].replace(held);
        self.before.push((variable, before));
    }

    /// What a variable holds, all of it.
    pub(super) fn held(&self, variable: usize) -> Result<ValueId, Stop> {
        let all = Part {
            of: variable,
            below: 0,
            size: self.variables.whole[variable].size,
        };
        let (value, _) = self.with(all)?;
        Ok(value)
    }

    /// A value that has all bytes of a part, and how many of its own are below them.
    fn with(&self, part: Part) -> Result<(ValueId, u32), Stop> {
        let held = self.now[part.of].filter(|held| {
            held.below <= part.below && part.below + part.size <= held.below + held.size
        });
        let held = held.ok_or(Stop::NotRepeated("a variable is read that holds no value"))?;
        Ok((held.value, part.below - held.below))
    }

    /// How many times a variable was given a value on the way here.
    pub(super) fn count(&self) -> usize {
        self.before.len()
    }

    /// Have each variable hold again what it did when that was the count.
    pub(super) fn go_back(&mut self, count: usize) {
        for (variable, value) in self.before.drain(count..).rev() {
            self.now[variable] = value;
        }
    }

    /// A number, made the first time it is asked for.
    pub(super) fn constant(
        &mut self,
        function: &mut Function,
        (number, size): (u64, u32),
    ) -> Result<ValueId, Stop> {
        if let Some(made) = self.rules.kept.constants.get(&(number, size)) {
            return Ok(*made);
        }
        let made = constant_of(function, Number::from(number), size)?;
        self.add_last(function, self.head, made)
    }

    /// Put an operation that was just made last in a block. Gives the value it comes to:
    /// the rules may make something else of it, and one before it may do the same.
    ///
    /// Nobody reads it yet but others that were made for the same answer.
    pub(super) fn add_last(
        &mut self,
        function: &mut Function,
        block: BlockId,
        op: OpId,
    ) -> Result<ValueId, Stop> {
        let Some((mut made, mut answer)) = self.rules.answer_when_made(function, op)? else {
            return Ok(self.keep(function, block, op));
        };
        made.reverse();
        while let Some(new) = made.pop() {
            let value = function.result(new);
            let comes_to = self.add_last(function, block, new)?;
            for later in &made {
                exchange(&mut function[*later].operands, value, comes_to);
            }
            exchange(std::slice::from_mut(&mut answer), value, comes_to);
        }
        Ok(answer)
    }

    /// The same for one that no rule has an answer for.
    fn keep(&mut self, function: &mut Function, block: BlockId, op: OpId) -> ValueId {
        if let Kind::Pcode(Pcode::Const { value }) = function[op].kind {
            let made = self.keep_first(function, op);
            if let (Ok(number), Ok(size)) = (u64::try_from(value), function.size_of(made)) {
                self.rules.kept.constants.insert((number, size), made);
            }
            return made;
        }
        let first = self.met.first_of(function, (block, op));
        if first.is_none() {
            function.add_last(block, op);
        }
        function.result(first.unwrap_or(op))
    }

    /// The same for one that reads nothing and goes first of all.
    pub(super) fn keep_first(&mut self, function: &mut Function, op: OpId) -> ValueId {
        let first = self.met.first_of(function, (self.head, op));
        if first.is_none() {
            function.add_first(self.head, op);
        }
        function.result(first.unwrap_or(op))
    }
}

/// Where some bytes of a value come from, when it was put together from others: the value
/// they are of, and how many of its own are below them. The rules come to the same, with
/// two operations for each that is passed here.
fn source(
    function: &Function,
    (mut whole, mut below): (ValueId, u32),
    size: u32,
) -> Result<(ValueId, u32), Stop> {
    while let Some(maker) = function.maker(whole) {
        let inputs = &function[maker].operands;
        (whole, below) = match (&function[maker].kind, &inputs[..]) {
            (Kind::Compute(Piece | IntZExt | IntSExt), [.., low])
                if below + size <= function.size_of(*low)? =>
            {
                (*low, below)
            }
            (Kind::Compute(Piece), [high, low]) if below >= function.size_of(*low)? => {
                (*high, below - function.size_of(*low)?)
            }
            _ => break,
        };
    }
    Ok((whole, below))
}

/// Have another value stand wherever this one does.
fn exchange(values: &mut [ValueId], this: ValueId, other: ValueId) {
    let stand = values.iter_mut().filter(|value| **value == this);
    stand.for_each(|value| *value = other);
}

/// What takes or puts a part of a variable goes last in a block.
struct Last<'v, 'a> {
    values: &'v mut Values<'a>,
    block: BlockId,
}

impl Parts for Last<'_, '_> {
    fn number(&mut self, function: &mut Function, number: (u64, u32)) -> Result<ValueId, Stop> {
        self.values.constant(function, number)
    }

    fn put(&mut self, function: &mut Function, made: OpId) -> Result<ValueId, Stop> {
        self.values.add_last(function, self.block, made)
    }
}

impl Registers for Values<'_> {
    fn put(
        &mut self,
        function: &mut Function,
        (block, made): (BlockId, OpId),
    ) -> Result<ValueId, Stop> {
        self.add_last(function, block, made)
    }

    fn read(&mut self, function: &mut Function, at: At) -> Result<ValueId, Stop> {
        let part = self.variables.parts[at.place as usize];
        let (mut whole, mut below) = self.with(part)?;
        if self.now[part.of].is_some_and(|held| held.size == part.size) {
            return Ok(whole);
        }
        if self.rules.asks_any() {
            (whole, below) = source(function, (whole, below), part.size)?;
            if function.size_of(whole)? == part.size {
                return Ok(whole);
            }
        }
        let bytes = (below.into(), part.size.into());
        let block = at.block;
        read_part(
            function,
            whole,
            bytes,
            &mut Last {
                values: self,
                block,
            },
        )
    }

    fn write(&mut self, function: &mut Function, at: At, value: ValueId) -> Result<(), Stop> {
        let part = self.variables.parts[at.place as usize];
        let whole = self.variables.whole[part.of].size;
        if part.size == whole || self.is_alone {
            let Part { of, below, size } = part;
            self.hold(of, Held { value, below, size });
        } else if self.now[part.of].is_some() {
            let old = self.held(part.of)?;
            let bytes = (part.below.into(), part.size.into(), whole.into());
            let block = at.block;
            let last = &mut Last {
                values: self,
                block,
            };
            let value = write_part(function, (old, value), bytes, last)?;
            self.set(part.of, value);
        }
        Ok(())
    }

    fn number(
        &mut self,
        function: &mut Function,
        _: BlockId,
        number: (u64, u32),
    ) -> Result<ValueId, Stop> {
        self.constant(function, number)
    }
}
