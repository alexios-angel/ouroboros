//! What the steps of a function read and write, by variables.

use std::collections::hash_map::Entry;
use std::ops::Range;
use std::slice;

use fixedbitset::FixedBitSet;
use rustc_hash::{FxHashMap, FxHashSet};

use super::effects::Effect;
use super::variables::{Part, Variables};
use crate::Stop;
use crate::conventions::Conventions;
use crate::flow::{ByBlock, Does, Flow, Spot, Step};
use crate::function::BlockId;
use crate::place::Place;
use crate::ssa::Changes;

/// Says for where a call goes, or for one of an address that was worked out, in
/// which registers it may pass something, and whether it surely gives back a
/// floating-point number.
pub(super) type Passes<'p> = &'p mut dyn FnMut(Option<u64>) -> Result<(Vec<Place>, bool), Stop>;

/// What a function does, and which variables its steps read and write.
pub(super) struct Used<'a> {
    pub flow: &'a Flow,
    pub conventions: &'a Conventions,
    pub steps: ByBlock,
    /// The variables of the places of the flow, and of the registers calls and
    /// returns use. Those have the numbers after the others.
    pub variables: Variables,
    /// The registers for arguments, when the function calls any other.
    arguments: Range<u32>,
    /// The registers for results.
    pub results: Range<u32>,
    /// Those of them that a return reads.
    pub returned: Range<u32>,
    /// The stack pointer, when a callee moves it.
    pub pointer: Option<u32>,
    /// What calls do, by where they go.
    effects: FxHashMap<Option<u64>, Effect>,
    /// The addresses of the instructions that stop the program.
    traps: FxHashSet<u64>,
}

/// Whether a step calls what the operation just before it gives, which the processor
/// knows and is told nothing but numbers for. An instruction that stops the program is
/// decoded to these two.
fn is_trap(flow: &Flow, before: &Step, step: &Step) -> bool {
    let is_number = |input: &Spot| matches!(input, Spot::Number(..));
    step.does == Does::Call(None)
        && matches!(before.does, Does::Other(_))
        && flow.inputs(before).iter().all(is_number)
        && before.output.as_ref() == flow.inputs(step).first()
}

/// The addresses of the instructions that stop the program.
fn traps(flow: &Flow) -> FxHashSet<u64> {
    let steps = flow.steps.iter();
    let pairs = steps.clone().zip(steps.skip(1));
    let traps = pairs.filter(|(before, step)| is_trap(flow, before, step));
    traps.filter_map(|(_, step)| step.at).collect()
}

/// Add registers to the places, if they are used. Gives their numbers.
fn add(places: &mut Vec<Place>, registers: &[Place], used: bool) -> Range<u32> {
    let from = places.len() as u32;
    if used {
        places.extend(registers);
    }
    from..places.len() as u32
}

impl<'a> Used<'a> {
    /// None for a function with a place that can't be part of a variable.
    pub(super) fn of(
        (flow, conventions): (&'a Flow, &'a Conventions),
        (changes, passes): (&Changes, Passes<'_>),
    ) -> Result<Option<Self>, Stop> {
        let does = |does: fn(&Does) -> bool| flow.steps.iter().any(|step| does(&step.does));
        let calls = does(|does| matches!(does, Does::Call(_)));
        let returns = does(|does| *does == Does::Leave);
        let mut places = flow.places.clone();
        let arguments = add(&mut places, &conventions.arguments, calls);
        let results = add(&mut places, &conventions.results, calls || returns);
        let pops = calls && conventions.extra_pop != 0;
        let pointer = add(&mut places, slice::from_ref(&conventions.pointer), pops);
        let Some(variables) = Variables::of(&places, conventions) else {
            return Ok(None);
        };
        let mut used = Self {
            flow,
            conventions,
            steps: flow.by_block(),
            variables,
            arguments,
            returned: results.clone(),
            results,
            pointer: pops.then_some(pointer.start),
            effects: FxHashMap::default(),
            traps: traps(flow),
        };
        used.find_effects(changes, passes)?;
        Ok(Some(used))
    }

    /// Find what the calls of each function do.
    fn find_effects(&mut self, changes: &Changes, passes: Passes<'_>) -> Result<(), Stop> {
        for step in &self.flow.steps {
            let Does::Call(target) = step.does else {
                continue;
            };
            if let Entry::Vacant(free) = self.effects.entry(target) {
                let registers = (&self.variables, self.results.clone());
                let effect = Effect::of(target, registers, (self.conventions, changes));
                let (passed, gives_real) = passes(target)?;
                let arguments = self.arguments.clone().zip(&self.conventions.arguments);
                let reads = arguments.filter(|(_, register)| passed.contains(register));
                let reads = reads.map(|(number, _)| number).collect();
                free.insert(Effect {
                    reads,
                    gives_real,
                    ..effect
                });
            }
        }
        Ok(())
    }

    /// A set of variables with none in it.
    pub(super) fn no_variables(&self) -> FixedBitSet {
        FixedBitSet::with_capacity(self.variables.whole.len())
    }

    /// What a step does to variables besides writing its output, if it calls.
    pub(super) fn effect(&self, step: &Step) -> Option<&Effect> {
        match step.does {
            Does::Call(target) => self.effects.get(&target),
            _ => None,
        }
    }

    /// The registers a step reads besides its inputs.
    pub(super) fn beside(&self, step: &Step) -> impl Iterator<Item = u32> + use<'_> {
        let results = match step.does {
            Does::Leave => self.returned.clone(),
            _ => 0..0,
        };
        let is_trap = |step: &Step| step.at.is_some_and(|at| self.traps.contains(&at));
        let effect = self.effect(step).filter(|_| !is_trap(step));
        let reads = effect.map(|effect| &effect.reads[..]);
        reads.unwrap_or_default().iter().copied().chain(results)
    }

    /// The registers for arguments that a call reads.
    pub(super) fn registers_read(&self, call: &Step) -> impl Iterator<Item = Place> + use<'_> {
        let first = self.arguments.start;
        let registers = &self.conventions.arguments;
        self.beside(call)
            .map(move |number| registers[(number - first) as usize])
    }

    /// What a place is part of.
    pub(super) fn part(&self, place: u32) -> Part {
        self.variables.parts[place as usize]
    }

    /// What a step reads of variables.
    pub(super) fn read_by(&self, step: &Step) -> impl Iterator<Item = Part> {
        let inputs = self.flow.inputs(step).iter().filter_map(place_of);
        inputs
            .chain(self.beside(step))
            .map(|place| self.part(place))
    }

    /// Whether a block ends with a return.
    pub(super) fn returns(&self, block: BlockId) -> bool {
        let last = self.steps.of(block).last();
        last.is_some_and(|last| self.flow.steps[*last].does == Does::Leave)
    }

    /// Whether a variable may hold something else after a step.
    pub(super) fn changes(&self, step: &Step, variable: usize) -> bool {
        let is_it = |part: Part| part.of == variable;
        self.written_by(step).is_some_and(is_it)
            || self.effect(step).is_some_and(|effect| {
                let mut sets = effect.sets.iter().map(|place| self.part(*place));
                effect.lost.contains(variable) || sets.any(is_it)
            })
    }

    /// Whether what a step leaves in the register for floating-point numbers may be one. Of
    /// a call it is only where the callee is known to give one.
    pub(super) fn gives_real(&self, step: &Step) -> bool {
        self.effect(step).is_none_or(|effect| effect.gives_real)
    }

    /// What a step puts its output into, when that is in a variable.
    pub(super) fn written_by(&self, step: &Step) -> Option<Part> {
        let output = step.output.as_ref().and_then(place_of);
        output.map(|place| self.part(place))
    }
}

/// The place that a spot is, when it is one.
pub(super) fn place_of(spot: &Spot) -> Option<u32> {
    match spot {
        Spot::Place(place) => Some(*place),
        Spot::Number(..) | Spot::Memory(..) => None,
    }
}
