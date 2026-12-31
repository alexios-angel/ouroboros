//! One block for every kind of way out of a region.

use super::Lifting;
use crate::Stop;
use crate::function::{BlockId, Function, OpId, RegionId};
use crate::make::switch;

/// Gives every kind of way out one block the whole region leaves by.
pub(super) struct ExitCombiner {
    region: RegionId,
    /// Per kind of way out: the first one seen, and the block it now ends.
    exits: Vec<(OpId, BlockId)>,
}

impl ExitCombiner {
    pub(super) fn new(region: RegionId) -> Self {
        Self {
            region,
            exits: Vec::new(),
        }
    }
}

impl Function {
    /// Whether two ways out are of one kind, which they are when they differ in
    /// what they read and in nothing else.
    fn one_kind(&self, left: OpId, right: OpId) -> bool {
        self.do_the_same(left, right) && self[left].at == self[right].at
    }
}

impl Lifting<'_> {
    /// Have the way out `op` leave by the block of its kind, which the first
    /// of a kind is moved to.
    pub(super) fn combine(&mut self, op: OpId) -> Result<(), Stop> {
        let mut exits = self.combiner.exits.iter().copied();
        let known = exits.find(|(first, _)| self.function.one_kind(*first, op));
        if known.is_some_and(|(first, _)| first == op) {
            return Ok(());
        }
        let leave = if let Some((_, leave)) = known {
            leave
        } else {
            let leave = self.function.new_block();
            self.function.add_block(self.combiner.region, leave);
            for operand in self.function[op].operands.clone() {
                let ty = self.function[operand].ty;
                self.function.add_arg(leave, ty);
            }
            self.combiner.exits.push((op, leave));
            leave
        };
        if self.function[op].block.is_none() {
            return Err(Stop::NotRepeated("a way out that is in no block"));
        }
        let zero = self.switch_value(0);
        let handed = self.function[op].operands.clone();
        let branch = switch(self.function, zero, &[], (leave, &handed));
        self.function.insert_before(branch, op)?;
        if known.is_some() {
            return self.function.erase_op(op, true);
        }
        self.function.detach_op(op);
        self.function.add_last(leave, op);
        let arguments = self.function[leave].args.clone();
        self.function.set_operands(op, &arguments);
        Ok(())
    }
}
