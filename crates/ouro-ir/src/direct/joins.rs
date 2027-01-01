//! Where values of one variable meet.

use fixedbitset::FixedBitSet;

use super::used::Used;
use crate::dominance::DominatorTree;
use crate::function::Function;

/// The variables each block gives a new value, by the block's number.
fn written(function: &Function, used: &Used) -> Vec<FixedBitSet> {
    let mut written = vec![used.no_variables(); function.blocks.len()];
    for step in &used.flow.steps {
        let written = &mut written[step.block.index()];
        written.extend(used.written_by(step).map(|part| part.of));
        if let Some(effect) = used.effect(step) {
            written.union_with(&effect.lost);
            let places = effect.sets.iter().chain(&used.pointer);
            written.extend(places.map(|place| used.part(*place).of));
        }
    }
    written
}

/// The variables of which more than one value may get to a block, by the
/// block's number: those written in a block whose dominance ends there, or for
/// which such a block takes an argument.
pub(super) fn joins(function: &Function, tree: &DominatorTree, used: &Used) -> Vec<FixedBitSet> {
    let mut new = written(function, used);
    let frontiers = tree.frontiers(function);
    let mut joins = vec![used.no_variables(); function.blocks.len()];
    let mut work: Vec<_> = function.blocks_in_order().collect();
    while let Some(block) = work.pop() {
        let far = frontiers.of_block(block).iter().copied();
        work.extend(far.filter(|far| {
            let grows = add(&mut joins[far.index()], &new[block.index()]);
            // An argument is a new value of the variable as well.
            new[far.index()].union_with(&joins[far.index()]);
            grows
        }));
    }
    joins
}

/// Add variables to a set. True if it did not have all of them.
fn add(variables: &mut FixedBitSet, more: &FixedBitSet) -> bool {
    let grows = !more.is_subset(variables);
    variables.union_with(more);
    grows
}
