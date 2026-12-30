//! The value each variable has, while a walk goes over a function.

use ouro_core::number::Number;
use rustc_hash::FxHashMap;

use super::variables::Variables;
use crate::Stop;
use crate::function::{BlockId, Function, OpId, ValueId};
use crate::lift::{At, Registers};
use crate::make::constant_of;
use crate::ssa::{read_part, write_part};

/// The value each variable has where the walk has come to.
pub(super) struct Values<'a> {
    pub variables: &'a Variables,
    /// None for one that nobody reads before it is written again.
    now: Vec<Option<ValueId>>,
    /// The variables that were given a value, in order, with the one each had
    /// before.
    before: Vec<(usize, Option<ValueId>)>,
    /// The operations that take or put a part of a variable, while they are
    /// made.
    made: Vec<OpId>,
    /// The constants made so far, by their number and size. Each is made
    /// once, so that a variable set to one on all ways holds one value.
    numbers: FxHashMap<(u64, u32), ValueId>,
    /// The block they are in, which comes before all others.
    head: BlockId,
}

impl<'a> Values<'a> {
    pub(super) fn of(variables: &'a Variables, head: BlockId) -> Self {
        Self {
            variables,
            now: vec![None; variables.whole.len()],
            before: Vec::new(),
            made: Vec::new(),
            numbers: FxHashMap::default(),
            head,
        }
    }

    /// Have a variable hold a value from now on.
    pub(super) fn set(&mut self, variable: usize, value: ValueId) {
        let before = self.now[variable].replace(value);
        self.before.push((variable, before));
    }

    /// What a variable holds.
    pub(super) fn held(&self, variable: usize) -> Result<ValueId, Stop> {
        self.now[variable].ok_or(Stop::NotRepeated("a variable is read that holds no value"))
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

    /// Put what was just made last in a block.
    fn put_last(&mut self, function: &mut Function, block: BlockId) {
        for op in self.made.drain(..) {
            function.add_last(block, op);
        }
    }
}

impl Registers for Values<'_> {
    fn read(&mut self, function: &mut Function, at: At) -> Result<ValueId, Stop> {
        let part = self.variables.parts[at.place as usize];
        let whole = self.held(part.of)?;
        if self.variables.is_whole(part) {
            return Ok(whole);
        }
        let bytes = (part.below.into(), part.size.into());
        let read = read_part(function, whole, bytes, &mut self.made)?;
        self.put_last(function, at.block);
        Ok(read)
    }

    fn write(&mut self, function: &mut Function, at: At, value: ValueId) -> Result<(), Stop> {
        let part = self.variables.parts[at.place as usize];
        let whole = self.variables.whole[part.of].size;
        if part.size == whole {
            self.set(part.of, value);
        } else if let Some(old) = self.now[part.of] {
            let bytes = (part.below.into(), part.size.into(), whole.into());
            let value = write_part(function, (old, value), bytes, &mut self.made)?;
            self.put_last(function, at.block);
            self.set(part.of, value);
        }
        Ok(())
    }

    fn number(
        &mut self,
        function: &mut Function,
        _: BlockId,
        (number, size): (u64, u32),
    ) -> Result<ValueId, Stop> {
        if let Some(made) = self.numbers.get(&(number, size)) {
            return Ok(*made);
        }
        let made = constant_of(function, Number::from(number), size)?;
        function.add_first(self.head, made);
        let made = function.result(made);
        self.numbers.insert((number, size), made);
        Ok(made)
    }
}
