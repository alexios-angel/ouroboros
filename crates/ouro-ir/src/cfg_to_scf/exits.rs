//! One block for every kind of way out of a function.

use super::Lifting;
use crate::Stop;
use crate::function::{BlockId, Function, OpId, RegionId};
use crate::make::switch;

impl Function {
    /// Whether two ways out are of one kind, which they are when they differ in
    /// what they read and in nothing else.
    fn one_kind(&self, left: OpId, right: OpId) -> bool {
        self.do_the_same(left, right) && self[left].at == self[right].at
    }
}

impl Lifting<'_> {
    /// Have every way out of the function leave by the block of its kind.
    pub(super) fn combine_exits(&mut self) -> Result<(), Stop> {
        // The blocks added on the way are met too.
        let mut block = Some(self.entry);
        while let Some(at) = block {
            if self.function.successors(at).is_empty() {
                let terminator = self.terminator(at)?;
                self.combine(terminator)?;
            }
            block = self.function[at].next;
        }
        self.dominance.invalidate(RegionId::TOP);
        Ok(())
    }

    /// Have the way out `op` leave by the block of its kind, which the first
    /// of a kind is moved to.
    pub(super) fn combine(&mut self, op: OpId) -> Result<(), Stop> {
        let mut exits = self.exits.iter().copied();
        let known = exits.find(|(first, _)| self.function.one_kind(*first, op));
        if known.is_some_and(|(first, _)| first == op) {
            return Ok(());
        }
        let leave = known.map_or_else(|| self.exit_like(op), |(_, leave)| leave);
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

    /// A new block for the ways out of the kind of `op`, the first of them. It
    /// takes what that reads.
    fn exit_like(&mut self, op: OpId) -> BlockId {
        let leave = self.function.new_block();
        self.function.add_block(RegionId::TOP, leave);
        for ty in self.function.types_of(&self.function[op].operands) {
            self.function.add_arg(leave, ty);
        }
        self.exits.push((op, leave));
        leave
    }
}
