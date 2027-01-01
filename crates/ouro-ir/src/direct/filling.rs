//! The filling of a function's blocks with what their steps come to.

use fixedbitset::FixedBitSet;

use super::needed::{Needed, Output};
use super::used::Used;
use super::values::Values;
use crate::Stop;
use crate::flow::{Does, Step};
use crate::function::{BlockId, Function, OpId, Operands};
use crate::kinds::{Cf, Kind, Pcode};
use crate::lift::{At, Making};
use crate::liveness::drop_unwanted;
use crate::make::int_type;
use crate::ssa::known_or;
use ouro_core::Opcode::Copy;

/// A function whose blocks are being filled.
pub(super) struct Filling<'a> {
    pub making: Making<'a, Values<'a>>,
    pub used: &'a Used<'a>,
    pub needed: Needed,
    /// The variables each block takes an argument for, by its number.
    pub takes: Vec<FixedBitSet>,
    /// How many operations there were when the walk began, and after each block.
    pub made: Vec<usize>,
    /// What ends each block, in the order of the walk.
    pub ends: Vec<OpId>,
}

impl Filling<'_> {
    /// Give the variables that are read before anything is put into them what
    /// they hold when the function is entered.
    pub(super) fn enter(&mut self, first: BlockId) -> Result<(), Stop> {
        for variable in self.needed.entering[first.index()].ones() {
            let varnode = self.used.variables.whole[variable];
            let input = Pcode::Input { varnode };
            let function = &mut self.making.function;
            let made = known_or(function, (varnode, input), &self.used.conventions.entered)?;
            let registers = &mut self.making.registers;
            let held = registers.keep_first(function, made);
            registers.set(variable, held);
        }
        Ok(())
    }

    /// Fill each block after the one that dominates it.
    pub(super) fn walk(&mut self, first: BlockId) -> Result<(), Stop> {
        // With each block goes what the variables held at the end of the one
        // above it. The last child is gone to first.
        let mut waiting = vec![(first, self.making.registers.count())];
        while let Some((block, count)) = waiting.pop() {
            self.making.registers.go_back(count);
            self.block(block)?;
            let count = self.making.registers.count();
            let under = self.making.registers.met.under(block).iter();
            waiting.extend(under.map(|child| (*child, count)));
        }
        Ok(())
    }

    /// Fill a block, which so far has only what ends it.
    fn block(&mut self, block: BlockId) -> Result<(), Stop> {
        self.take_arguments(block)?;
        let end = self.making.function[block].last_op;
        let end = end.ok_or(Stop::NotRepeated("a block that does not end"))?;
        self.making.function.detach_op(end);
        let mut reads = Operands::new();
        if let Some((last, steps)) = self.used.steps.of(block).split_last() {
            for number in steps {
                self.step(*number)?;
            }
            reads = self.goes_by(&self.used.flow.steps[*last])?;
        }
        self.hand_on(end, reads)?;
        let Making {
            function,
            registers,
            ..
        } = &mut self.making;
        function.add_last(block, end);
        registers.rules.is_done_with(function, block);
        self.made.push(function.ops.len());
        self.ends.push(end);
        Ok(())
    }

    /// The function without what nothing with an effect depends on. Who reads what is
    /// left is noted in the order in which it came to read it.
    pub(super) fn done(self) -> Result<Function, Stop> {
        let mut function = self.making.function;
        function.searched = Some(self.making.registers.met.searched);
        drop_unwanted(&mut function)?;
        let blocks = self.made.windows(2).zip(self.ends);
        function.note_readers(blocks.flat_map(|(made, end)| {
            let made = (made[0]..made[1]).map(OpId::new);
            made.chain([end])
        }));
        Ok(function)
    }

    /// Make a step, when it matters.
    fn step(&mut self, number: usize) -> Result<(), Stop> {
        let step = &self.used.flow.steps[number];
        let output = self.needed.outputs[number];
        self.making.registers.is_alone = output == Output::Alone;
        if matches!(step.does, Does::Call(_)) {
            return self.call(number);
        }
        if output == Output::Unread && !step.acts() {
            return Ok(());
        }
        if step.does == Does::Compute(Copy) && self.making.registers.rules.asks_any() {
            // The rules would say that it is what it reads.
            let inputs = self.making.inputs(step)?;
            return self.making.assign(step, inputs[0]);
        }
        self.making.step(step, output != Output::Unread)
    }

    /// Have a block take an argument for each variable of which values meet
    /// there.
    fn take_arguments(&mut self, block: BlockId) -> Result<(), Stop> {
        for variable in self.takes[block.index()].ones() {
            let size = self.used.variables.whole[variable].size;
            let ty = int_type(&mut self.making.function, u64::from(size))?;
            let argument = self.making.function.add_arg(block, ty);
            self.making.registers.set(variable, argument);
        }
        Ok(())
    }

    /// The values a step reads: its inputs, and the registers of the calling
    /// convention.
    pub(super) fn reads(&mut self, step: &Step) -> Result<Operands, Stop> {
        let block = step.block;
        let mut reads = self.making.inputs(step)?;
        for place in self.used.beside(step) {
            reads.push(self.making.read(At { block, place })?);
        }
        Ok(reads)
    }

    /// The values that the last step of a block goes by.
    fn goes_by(&mut self, step: &Step) -> Result<Operands, Stop> {
        let mut reads = self.reads(step)?;
        if matches!(step.does, Does::Split(_)) {
            // A branch goes by one bit, which is made of the flag.
            let function = &mut self.making.function;
            let bit = function.type_of_width(1);
            let flag = function.make(Pcode::Bool, &reads, bit);
            let registers = &mut self.making.registers;
            reads[0] = registers.add_last(function, step.block, flag)?;
        }
        Ok(reads)
    }

    /// Have what ends a block read what it goes by, and then what each block
    /// it leads to takes.
    fn hand_on(&mut self, end: OpId, mut reads: Operands) -> Result<(), Stop> {
        let mut counts = [0; 2];
        let ways = self.making.function[end].successors.clone();
        for (block, count) in ways.iter().zip(&mut counts) {
            let before = reads.len();
            for variable in self.takes[block.index()].ones() {
                reads.push(self.making.registers.held(variable)?);
            }
            *count = (reads.len() - before) as u32;
        }
        let function = &mut self.making.function;
        if let Kind::Cf(Cf::CondBranch { handed }) = &mut function[end].kind {
            *handed = counts;
        }
        function.set_operands(end, &reads);
        Ok(())
    }
}
