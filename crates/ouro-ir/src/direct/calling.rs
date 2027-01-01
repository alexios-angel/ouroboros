//! The calls of a function in SSA form.

use fixedbitset::FixedBitSet;

use super::filling::Filling;
use crate::Stop;
use crate::flow::Step;
use crate::function::{NewOp, OpId, TypeId, ValueId};
use crate::kinds::{Kind, Pcode};
use crate::lift::At;
use crate::make::{compute, constant_of, int_type};
use crate::place::Place;
use crate::ssa::known_or;
use ouro_core::Opcode::IntAdd;
use ouro_core::number::as_bits;

impl Filling<'_> {
    /// Make a call, which is the step of this number.
    pub(super) fn call(&mut self, number: usize) -> Result<(), Stop> {
        let step = &self.used.flow.steps[number];
        let reads = self.reads(step)?;
        let call = self.with_registers(step, &reads)?;
        self.making.function.add_last(step.block, call);
        let later = self.needed.after.remove(&number).unwrap_or_default();
        self.forget(step, &later)?;
        self.put_results((step, call), &later)?;
        self.pop(step, &later)
    }

    /// The call that a step makes. It has a result for each register that one
    /// comes back in.
    fn with_registers(&mut self, step: &Step, reads: &[ValueId]) -> Result<OpId, Stop> {
        let Kind::Pcode(kind) = self.used.flow.decoded(step) else {
            return Err(Stop::NotRepeated("a call that is none"));
        };
        let conventions = self.used.conventions;
        let reads_from: Vec<Place> = self.used.registers_read(step).collect();
        let kind = kind.with_registers(&reads_from, &conventions.results);
        let function = &mut self.making.function;
        let results = conventions.results.iter();
        let types: Vec<TypeId> = results
            .map(|place| int_type(function, u64::from(place.size)))
            .collect::<Result<_, _>>()?;
        let call = NewOp::reading(kind, reads).making(&types);
        Ok(function.create(call.from(step.at)))
    }

    /// After a call, nothing is known of what the callee may have overwritten.
    fn forget(&mut self, step: &Step, later: &FixedBitSet) -> Result<(), Stop> {
        let Some(effect) = self.used.effect(step) else {
            return Ok(());
        };
        for variable in effect.lost.intersection(later) {
            let place = self.used.variables.whole[variable];
            let function = &mut self.making.function;
            let entered = &self.used.conventions.entered;
            let made = known_or(function, (place, Pcode::Undef), entered)?;
            let registers = &mut self.making.registers;
            let held = registers.add_last(function, step.block, made)?;
            registers.set(variable, held);
        }
        Ok(())
    }

    /// Put what a call gives back into the registers its callee sets.
    fn put_results(
        &mut self,
        (step, call): (&Step, OpId),
        later: &FixedBitSet,
    ) -> Result<(), Stop> {
        let sets = self.used.effect(step).map(|effect| &effect.sets[..]);
        let block = step.block;
        for place in sets.unwrap_or_default().iter().copied() {
            if !later.contains(self.used.part(place).of) {
                continue;
            }
            let first = self.making.function.result(call).index();
            let index = (place - self.used.results.start) as usize;
            let value = ValueId::new(first + index);
            self.making.write(At { block, place }, value)?;
        }
        Ok(())
    }

    /// The callee takes the return address off the stack again.
    fn pop(&mut self, step: &Step, later: &FixedBitSet) -> Result<(), Stop> {
        let read = |place: &u32| later.contains(self.used.part(*place).of);
        let Some(place) = self.used.pointer.filter(read) else {
            return Ok(());
        };
        let at = At {
            block: step.block,
            place,
        };
        let old = self.making.read(at)?;
        let conventions = self.used.conventions;
        let size = conventions.pointer.size;
        let function = &mut self.making.function;
        let registers = &mut self.making.registers;
        let bytes = constant_of(function, as_bits(conventions.extra_pop), size)?;
        let bytes = registers.add_last(function, at.block, bytes)?;
        let moved = compute(function, IntAdd, &[old, bytes], u64::from(size))?;
        let moved = registers.add_last(function, at.block, moved)?;
        self.making.write(at, moved)
    }
}
