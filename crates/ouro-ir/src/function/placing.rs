//! Putting operations into blocks and blocks into regions, and taking them out.

use super::{BlockId, Function, OpId, RegionId, ValueId};
use crate::kinds::{Does, Kind, Pcode};
use crate::stop::Stop;

impl Function {
    /// The rules of some groups, a bit each, may have an answer for an operation.
    pub(crate) fn is_quiet_no_more(&mut self, op: OpId, groups: u8) {
        self[op].quiet &= !groups;
        if let Some(block) = self[op].block {
            self[block].quiet &= !groups;
        }
    }

    /// An operation comes to be part of a block. No rule asks where one is, so what
    /// is known of one that was in another stays.
    fn comes_in(&mut self, op: OpId, block: BlockId) {
        self[op].block = Some(block);
        if self[op].kind.opcode().is_some() {
            self[block].quiet &= self[op].quiet;
        }
        self[block].is_numbered = false;
        self[block].sorts |= self[op].kind.sort();
        self.may_be_dead(op);
        self.may_repeat(op);
        if self[op].kind.does() == Does::Ends {
            self.leads_anew();
            self.hands_anew(op);
        }
    }

    /// Have an operation in a block do something else with what it reads.
    pub(crate) fn becomes(&mut self, op: OpId, kind: Kind) {
        self[op].kind = kind;
        if let Some(block) = self[op].block {
            self[block].sorts |= self[op].kind.sort();
        }
    }

    /// An operation is new or reads something else, so that it may do now what
    /// another does.
    pub(super) fn may_repeat(&mut self, op: OpId) {
        if let Some(searched) = &mut self.searched
            && self.ops[op.index()].kind.may_repeat()
        {
            searched.new.push(op);
        }
    }

    /// Where an operation is in its block: the later, the higher. That holds until
    /// another is put into the block.
    pub(crate) fn place_of(&mut self, op: OpId) -> u32 {
        if let Some(block) = self[op].block
            && !std::mem::replace(&mut self[block].is_numbered, true)
        {
            let mut at = self[block].first_op;
            for place in 0.. {
                let Some(next) = at else { break };
                self[next].place = place;
                at = self[next].next;
            }
        }
        self[op].place
    }

    /// Nothing reads a result of an operation.
    pub(super) fn may_be_dead(&mut self, op: OpId) {
        if self[op].kind == Pcode::Load
            && let Some(loads) = &mut self.due.loads
        {
            loads.push(op);
        }
        if let Some(maybe_dead) = &mut self.maybe_dead {
            maybe_dead.push(op);
        }
    }

    /// Something with an effect may no longer depend on a value, if it ever did. What is
    /// computed from nothing is not noted: [`crate::wanted`] says why.
    pub(crate) fn may_be_unwanted(&mut self, value: ValueId) {
        let may_go =
            |op: OpId| self[op].kind.does() == Does::Computes && !self[op].operands.is_empty();
        if value.index() < self.wanted
            && self.maybe_unwanted.last() != Some(&value)
            && self.maker(value).is_none_or(may_go)
        {
            self.maybe_unwanted.push(value);
        }
    }

    /// An ending leads to a block no more. What is no branch was taken to read all
    /// that the block takes.
    pub(super) fn leads_there_no_more(&mut self, ending: OpId, block: BlockId) {
        if !self.is_branch(Some(ending)) {
            for at in 0..self[block].args.len() {
                self.may_be_unwanted(self[block].args[at]);
            }
        }
    }

    /// A block leads elsewhere than before, or is new, or is gone.
    pub(super) fn leads_anew(&mut self) {
        self.walked.take();
        self.due.repeats = true;
        self.due.ways = true;
        self.due.ends = true;
    }

    /// A block is handed something else, or on other ways. One that takes more than before
    /// is noted by that as well, as each way has to hand on more.
    pub(super) fn is_handed_anew(&mut self, block: BlockId) {
        if let Some(handed) = &mut self.due.handed
            && handed.last() != Some(&block)
            && !self.blocks[block.index()].args.is_empty()
        {
            handed.push(block);
        }
    }

    /// The blocks that an ending leads to are handed something else, or on other ways.
    pub(super) fn hands_anew(&mut self, ending: OpId) {
        for at in 0..self[ending].successors.len() {
            self.is_handed_anew(self[ending].successors[at]);
        }
    }

    /// `block.insert_op_before(new, existing)`.
    pub(crate) fn insert_before(&mut self, new: OpId, existing: OpId) -> Result<(), Stop> {
        let Some(block) = self[existing].block else {
            return Err(Stop::NotRepeated(
                "an operation is put before one that is in no block",
            ));
        };
        self.comes_in(new, block);
        let before = self[existing].prev;
        self[new].prev = before;
        self[new].next = Some(existing);
        self[existing].prev = Some(new);
        match before {
            Some(before) => self[before].next = Some(new),
            None => self[block].first_op = Some(new),
        }
        Ok(())
    }

    /// `block.insert_op_after(new, existing)`.
    pub(crate) fn insert_after(&mut self, new: OpId, existing: OpId) -> Result<(), Stop> {
        let Some(block) = self[existing].block else {
            return Err(Stop::NotRepeated(
                "an operation is put after one that is in no block",
            ));
        };
        self.comes_in(new, block);
        let after = self[existing].next;
        self[new].prev = Some(existing);
        self[new].next = after;
        self[existing].next = Some(new);
        match after {
            Some(after) => self[after].prev = Some(new),
            None => self[block].last_op = Some(new),
        }
        Ok(())
    }

    /// `block.insert_ops_before(new, existing)`: they keep their order.
    pub(crate) fn insert_all_before(&mut self, new: &[OpId], existing: OpId) -> Result<(), Stop> {
        new.iter()
            .try_for_each(|op| self.insert_before(*op, existing))
    }

    /// `block.insert_ops_after(new, existing)`: they keep their order.
    pub(crate) fn insert_all_after(&mut self, new: &[OpId], existing: OpId) -> Result<(), Stop> {
        let mut before = existing;
        for op in new {
            self.insert_after(*op, before)?;
            before = *op;
        }
        Ok(())
    }

    /// `block.add_op(op)`: an operation in no block becomes the block's last.
    pub(crate) fn add_last(&mut self, block: BlockId, op: OpId) {
        self.comes_in(op, block);
        let before = self[block].last_op;
        self[op].prev = before;
        self[op].next = None;
        match before {
            Some(before) => self[before].next = Some(op),
            None => self[block].first_op = Some(op),
        }
        self[block].last_op = Some(op);
    }

    /// An operation in no block becomes the block's first:
    /// `InsertPoint.at_start(block)`.
    pub(crate) fn add_first(&mut self, block: BlockId, op: OpId) {
        self.comes_in(op, block);
        let after = self[block].first_op;
        self[op].prev = None;
        self[op].next = after;
        match after {
            Some(after) => self[after].prev = Some(op),
            None => self[block].last_op = Some(op),
        }
        self[block].first_op = Some(op);
    }

    /// `region.add_block(block)`: a block in no region becomes its last.
    pub(crate) fn add_block(&mut self, region: RegionId, block: BlockId) {
        self.leads_anew();
        let before = self[region].last_block;
        self[block].region = Some(region);
        self[block].prev = before;
        self[block].next = None;
        match before {
            Some(before) => self[before].next = Some(block),
            None => self[region].first_block = Some(block),
        }
        self[region].last_block = Some(block);
    }

    /// The region a block is in, which a block that others are put beside
    /// has to be in.
    fn region_of(&self, block: BlockId) -> Result<RegionId, Stop> {
        self[block].region.ok_or(Stop::NotRepeated(
            "a block is put beside one that is in no region",
        ))
    }

    /// `region.insert_block_after(new, existing)`.
    pub(crate) fn insert_block_after(
        &mut self,
        new: BlockId,
        existing: BlockId,
    ) -> Result<(), Stop> {
        self.leads_anew();
        let region = self.region_of(existing)?;
        let after = self[existing].next;
        self[new].region = Some(region);
        self[new].prev = Some(existing);
        self[new].next = after;
        self[existing].next = Some(new);
        match after {
            Some(after) => self[after].prev = Some(new),
            None => self[region].last_block = Some(new),
        }
        Ok(())
    }

    /// `region.insert_block_before(new, existing)`.
    pub(crate) fn insert_block_before(
        &mut self,
        new: BlockId,
        existing: BlockId,
    ) -> Result<(), Stop> {
        self.leads_anew();
        let region = self.region_of(existing)?;
        let before = self[existing].prev;
        self[new].region = Some(region);
        self[new].prev = before;
        self[new].next = Some(existing);
        self[existing].prev = Some(new);
        match before {
            Some(before) => self[before].next = Some(new),
            None => self[region].first_block = Some(new),
        }
        Ok(())
    }

    /// `block.detach_op(op)`.
    pub(crate) fn detach_op(&mut self, op: OpId) {
        let Some(block) = self[op].block.take() else {
            return;
        };
        let (before, after) = (self[op].prev.take(), self[op].next.take());
        match before {
            Some(before) => self[before].next = after,
            None => self[block].first_op = after,
        }
        match after {
            Some(after) => self[after].prev = before,
            None => self[block].last_op = before,
        }
    }

    /// `region.detach_block(block)`, for the region the block is in.
    pub(crate) fn detach_block(&mut self, block: BlockId) {
        let Some(region) = self[block].region.take() else {
            return;
        };
        self.leads_anew();
        let (before, after) = (self[block].prev.take(), self[block].next.take());
        match before {
            Some(before) => self[before].next = after,
            None => self[region].first_block = after,
        }
        match after {
            Some(after) => self[after].prev = before,
            None => self[region].last_block = before,
        }
    }
}
