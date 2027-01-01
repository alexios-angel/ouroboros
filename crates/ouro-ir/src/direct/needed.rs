//! Which steps of a function make something that is read later.

use std::mem::take;

use fixedbitset::FixedBitSet;
use rustc_hash::FxHashMap;

use super::effects::Effect;
use super::used::Used;
use crate::dominance::walk;
use crate::function::{BlockId, Function};

/// What is read later by a step that matters itself.
pub(super) struct Needed {
    /// Whether what a step makes is, by the step's number. What is put into
    /// memory counts as read.
    pub outputs: Vec<bool>,
    /// The variables whose values are where a block begins, by its number.
    pub entering: Vec<FixedBitSet>,
    /// The variables whose values are right after a call, by the number of its
    /// step.
    pub after: FxHashMap<usize, FixedBitSet>,
}

impl Needed {
    pub(super) fn of(function: &Function, used: &Used) -> Self {
        let mut found = Self {
            outputs: vec![false; used.flow.steps.len()],
            entering: vec![used.no_variables(); function.blocks.len()],
            after: FxHashMap::default(),
        };
        // Each block comes after those it leads to, but for ways back. So it comes again
        // when more turns out to be read where one of them starts.
        let order = walk(function, used.flow.order[0]).postorder;
        let mut due = vec![false; function.blocks.len()];
        for block in &order {
            due[block.index()] = true;
        }
        while due.contains(&true) {
            found.round(used, function, (&order, &mut due));
        }
        found
    }

    /// Go over the blocks that are due, and have those be due that lead to one where more
    /// is read now.
    fn round(&mut self, used: &Used, function: &Function, blocks: (&[BlockId], &mut [bool])) {
        let (order, due) = blocks;
        for block in order {
            let leads_to = function.successors(*block);
            if take(&mut due[block.index()]) && self.block(used, (*block, leads_to)) {
                let before = function.branches_to(*block);
                let before = before.filter_map(|branch| function[branch.op].block);
                before.for_each(|block| due[block.index()] = true);
            }
        }
    }

    /// Go over a block from its end to its start. `leads_to` are the blocks
    /// after it. True if more is read later than was known.
    fn block(&mut self, used: &Used, (block, leads_to): (BlockId, &[BlockId])) -> bool {
        let mut later = used.no_variables();
        for next in leads_to {
            later.union_with(&self.entering[next.index()]);
        }
        for number in used.steps.of(block).iter().rev() {
            self.step(used, *number, &mut later);
        }
        let entering = &mut self.entering[block.index()];
        let changed = *entering != later;
        *entering = later;
        changed
    }

    /// Go over a step. `later` are the variables read after it, and then
    /// those read from it on.
    fn step(&mut self, used: &Used, number: usize, later: &mut FixedBitSet) {
        let step = &used.flow.steps[number];
        if let Some(effect) = used.effect(step) {
            self.after.insert(number, later.clone());
            call(used, effect, later);
        }
        let written = used.written_by(step).filter(|part| later.contains(part.of));
        self.outputs[number] = step.stores() || written.is_some();
        if let Some(part) = written {
            // What is put into a part leaves the bytes beside it as they were.
            later.set(part.of, !used.variables.is_whole(part));
        } else if !step.acts() {
            return;
        }
        later.extend(used.read_by(step).map(|part| part.of));
    }
}

/// Go over what a call does besides reading: before it, nobody reads the
/// variables it sets or leaves unknown. The stack pointer is only moved.
fn call(used: &Used, effect: &Effect, later: &mut FixedBitSet) {
    for place in &effect.sets {
        let part = used.part(*place);
        if used.variables.is_whole(part) {
            later.set(part.of, false);
        }
    }
    later.difference_with(&effect.lost);
}
