//! Which steps of a function make something that is read later.

use std::mem::take;

use fixedbitset::FixedBitSet;
use rustc_hash::FxHashMap;

use super::effects::Effect;
use super::used::Used;
use super::variables::{Part, Variables};
use crate::dominance::walk;
use crate::function::{BlockId, Function};

/// What of a step's output is read later.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Output {
    /// Nothing.
    Unread,
    /// Some of it, and nothing of its variable beside it before all that is read of that
    /// is written again.
    Alone,
    /// Some of it, and maybe what its variable holds beside it. What is put into
    /// memory counts as this.
    Among,
}

/// What is read later by a step that matters itself.
pub(super) struct Needed {
    /// What is of what a step makes, by the step's number.
    pub outputs: Vec<Output>,
    /// The variables whose values are where a block begins, by its number.
    pub entering: Vec<FixedBitSet>,
    /// The variables whose values are right after a call, by the number of its
    /// step.
    pub after: FxHashMap<usize, FixedBitSet>,
}

impl Needed {
    /// `by_bytes` tells apart which bytes of a variable are read. Without it whoever
    /// reads some of them reads all, and no output is alone but a whole variable.
    pub(super) fn of(function: &Function, used: &Used, by_bytes: bool) -> Self {
        let mut search = Search {
            function,
            used,
            later: Later::none(used, by_bytes),
            found: Self {
                outputs: vec![Output::Unread; used.flow.steps.len()],
                entering: vec![used.no_variables(); function.blocks.len()],
                after: FxHashMap::default(),
            },
        };
        // Each block comes after those it leads to, but for ways back. So it comes again
        // when more turns out to be read where one of them starts.
        let order = walk(function, used.flow.order[0]).postorder;
        let mut due = vec![false; function.blocks.len()];
        for block in &order {
            due[block.index()] = true;
        }
        while due.contains(&true) {
            search.round(&order, &mut due);
        }
        search.found
    }
}

/// A search for what is needed, from the end of each block to its start.
struct Search<'a> {
    function: &'a Function,
    used: &'a Used<'a>,
    /// What is read after the step that it is at.
    later: Later,
    found: Needed,
}

impl Search<'_> {
    /// Go over the blocks that are due, and have those be due that lead to one where more
    /// is read now.
    fn round(&mut self, order: &[BlockId], due: &mut [bool]) {
        for block in order {
            if take(&mut due[block.index()]) && self.block(*block) {
                let before = self.function.branches_to(*block);
                let before = before.filter_map(|branch| self.function[branch.op].block);
                before.for_each(|block| due[block.index()] = true);
            }
        }
    }

    /// Go over a block. True if more is read where it starts than was known.
    fn block(&mut self, block: BlockId) -> bool {
        self.later.begin();
        for next in self.function.successors(block) {
            let entering = &self.found.entering[next.index()];
            self.later.variables.union_with(entering);
        }
        for number in self.used.steps.of(block).iter().rev() {
            self.step(*number);
        }
        let entering = &mut self.found.entering[block.index()];
        let changed = *entering != self.later.variables;
        if changed {
            entering.clone_from(&self.later.variables);
        }
        changed
    }

    /// Go over a step.
    fn step(&mut self, number: usize) {
        let (used, later) = (self.used, &mut self.later);
        let step = &used.flow.steps[number];
        if let Some(effect) = used.effect(step) {
            self.found.after.insert(number, later.variables.clone());
            later.call(used, effect);
        }
        let output = match used.written_by(step) {
            Some(part) => later.write(&used.variables, part),
            None if step.stores() => Output::Among,
            None => Output::Unread,
        };
        self.found.outputs[number] = output;
        if output != Output::Unread || step.acts() {
            for part in used.read_by(step) {
                later.read(&used.variables, part);
            }
        }
    }
}

/// What is read from some place in a block on.
struct Later {
    /// The variables of which something is.
    variables: FixedBitSet,
    /// Which bytes of each of these are, a bit for each. All, when a block after this one
    /// reads some, as nobody keeps which.
    bytes: Vec<u64>,
    /// The variables for which `bytes` may not say all.
    told: Vec<usize>,
    by_bytes: bool,
}

/// All bytes of a variable, however many it has.
const ALL: u64 = !0;

impl Later {
    fn none(used: &Used, by_bytes: bool) -> Self {
        Self {
            variables: used.no_variables(),
            bytes: vec![ALL; used.variables.whole.len()],
            told: Vec::new(),
            by_bytes,
        }
    }

    /// Go to another block, of which nothing is known yet.
    fn begin(&mut self) {
        self.variables.clear();
        for variable in self.told.drain(..) {
            self.bytes[variable] = ALL;
        }
    }

    /// A part of a variable is read.
    fn read(&mut self, variables: &Variables, part: Part) {
        let bytes = variables.bytes(part).filter(|_| self.by_bytes);
        let bytes = bytes.unwrap_or(ALL);
        let is_read = self.variables.put(part.of);
        let others = if is_read { self.bytes[part.of] } else { 0 };
        self.bytes[part.of] = others | bytes;
        self.told.push(part.of);
    }

    /// A part of a variable is written. Says what is read of it.
    fn write(&mut self, variables: &Variables, part: Part) -> Output {
        if !self.variables.contains(part.of) {
            return Output::Unread;
        }
        let read = self.bytes[part.of];
        // A variable with more bytes than that has is one of which all are read.
        let written = variables.bytes(part).unwrap_or(ALL);
        if read & written == 0 {
            return Output::Unread;
        }
        if variables.is_whole(part) || read & !written == 0 && read != ALL {
            self.variables.set(part.of, false);
            return Output::Alone;
        }
        // It goes between the others, so all of them have to be there.
        self.bytes[part.of] = ALL;
        Output::Among
    }

    /// Go over what a call does besides reading: before it, nobody reads the variables it
    /// sets or leaves unknown. The stack pointer is only moved, all of it.
    fn call(&mut self, used: &Used, effect: &Effect) {
        for place in &effect.sets {
            let part = used.part(*place);
            if used.variables.is_whole(part) {
                self.variables.set(part.of, false);
            }
            self.bytes[part.of] = ALL;
        }
        if let Some(pointer) = used.pointer {
            self.bytes[used.part(pointer).of] = ALL;
        }
        self.variables.difference_with(&effect.lost);
    }
}
