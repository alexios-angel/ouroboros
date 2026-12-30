//! What the steps of a function read and write, by variables.

use std::ops::Range;
use std::slice;

use fixedbitset::FixedBitSet;
use rustc_hash::FxHashMap;

use super::effects::Effect;
use super::variables::{Part, Variables};
use crate::conventions::Conventions;
use crate::flow::{ByBlock, Does, Flow, Spot, Step};
use crate::place::Place;
use crate::ssa::Changes;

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
    /// The stack pointer, when a callee moves it.
    pub pointer: Option<u32>,
    /// What calls do, by where they go.
    effects: FxHashMap<Option<u64>, Effect>,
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
        flow: &'a Flow,
        conventions: &'a Conventions,
        changes: &Changes,
    ) -> Option<Self> {
        let does = |does: fn(&Does) -> bool| flow.steps.iter().any(|step| does(&step.does));
        let calls = does(|does| matches!(does, Does::Call(_)));
        let returns = does(|does| *does == Does::Leave);
        let mut places = flow.places.clone();
        let arguments = add(&mut places, &conventions.arguments, calls);
        let results = add(&mut places, &conventions.results, calls || returns);
        let pops = calls && conventions.extra_pop != 0;
        let pointer = add(&mut places, slice::from_ref(&conventions.pointer), pops);
        let mut used = Self {
            flow,
            conventions,
            steps: flow.by_block(),
            variables: Variables::of(&places, conventions)?,
            arguments,
            results,
            pointer: pops.then_some(pointer.start),
            effects: FxHashMap::default(),
        };
        used.find_effects(changes);
        Some(used)
    }

    /// Find what the calls of each function do.
    fn find_effects(&mut self, changes: &Changes) {
        for step in &self.flow.steps {
            let Does::Call(target) = step.does else {
                continue;
            };
            self.effects.entry(target).or_insert_with(|| {
                let registers = (&self.variables, self.results.clone());
                Effect::of(target, registers, (self.conventions, changes))
            });
        }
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
    pub(super) fn beside(&self, step: &Step) -> Range<u32> {
        match step.does {
            Does::Call(_) => self.arguments.clone(),
            Does::Leave => self.results.clone(),
            _ => 0..0,
        }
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

    /// What a step puts its output into, when that is in a variable.
    pub(super) fn written_by(&self, step: &Step) -> Option<Part> {
        let output = step.output.as_ref().and_then(place_of);
        output.map(|place| self.part(place))
    }
}

/// The place that a spot is, when it is one.
fn place_of(spot: &Spot) -> Option<u32> {
    match spot {
        Spot::Place(place) => Some(*place),
        Spot::Number(..) | Spot::Memory(..) => None,
    }
}
