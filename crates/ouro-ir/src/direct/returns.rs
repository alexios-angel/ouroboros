//! Which of the registers for results a return reads.
//!
//! There is something in each of them wherever a function returns, and most of it is only
//! left over. Later steps tell which of it is a result: [`crate::pairs`] for the second
//! register, and [`crate::given`] for the other two. Often a look at what was put there
//! last is enough to say that they will find none. Then nobody has to know what the
//! register held, on any way to the return.

use std::ops::Range;

use fixedbitset::FixedBitSet;
use ouro_core::Opcode::IntZExt;

use super::used::Used;
use crate::flow::{Does, Step};
use crate::function::{BlockId, Function};
use crate::pairs::SECOND;

/// The registers for results, by their numbers among the places, without the last ones as
/// far as these surely hold none. It is known that no caller reads the second register.
pub(super) fn returned(function: &Function, used: &Used) -> Range<u32> {
    let all = used.results.clone();
    let up_to = |index: usize| all.start..all.start + index as u32;
    let put_into = |index: usize| sources((function, used), used.part(up_to(index).end).of);
    if all.len() <= SECOND || put_into(SECOND).iter().all(|step| may_be_half(*step)) {
        return all;
    }
    // What the caller had there does not show that it is a number.
    let mut steps = put_into(1).into_iter().flatten();
    let is_real = steps.any(|step| used.gives_real(step));
    up_to(if is_real { SECOND } else { 1 })
}

/// Whether what a step puts into a register may be the upper half of a number, which is
/// worked out as such.
fn may_be_half(step: Option<&Step>) -> bool {
    step.is_some_and(|step| matches!(step.does, Does::Compute(opcode) if opcode != IntZExt))
}

/// The steps that may have put into a variable what it holds where the function returns.
/// None for what the caller had there.
fn sources<'a>((function, used): (&Function, &'a Used), variable: usize) -> Vec<Option<&'a Step>> {
    let blocks = function.blocks_in_order();
    let mut waiting: Vec<BlockId> = blocks.filter(|block| used.returns(*block)).collect();
    let mut seen = FixedBitSet::with_capacity(function.blocks.len());
    let mut found = Vec::new();
    while let Some(block) = waiting.pop() {
        if seen.put(block.index()) {
            continue;
        }
        let steps = used.steps.of(block).iter().rev();
        let mut steps = steps.map(|number| &used.flow.steps[*number]);
        let last = steps.find(|step| used.changes(step, variable));
        if last.is_some() || function.entry() == Some(block) {
            found.push(last);
        }
        if last.is_none() {
            let branches = function.branches_to(block);
            waiting.extend(branches.filter_map(|branch| function[branch.op].block));
        }
    }
    found
}
