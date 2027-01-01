//! A function as whoever is outside this crate has it.
//!
//! It comes in as numbers, which `flat.py` writes, and goes out as numbers. In
//! between it is worked on in place, so an operation keeps its [`OpId`]
//! through every pass, for as long as it is part of the function.
//!
//! [`OpId`]: crate::function::OpId

use crate::function::{Block, BlockId, Function, Op, OpId, RegionId, ValueId};
use crate::kinds::{Cf, Kind};
use crate::rewrite::Apply;
use crate::{Group, Memory, Stop, folds, rewrite, simplify, switches, wire};

/// Reading an operation that is part of a function.
impl Op {
    /// What it is.
    #[must_use]
    pub const fn kind(&self) -> &Kind {
        &self.kind
    }

    /// The values it reads.
    #[must_use]
    pub fn operands(&self) -> &[ValueId] {
        &self.operands
    }

    /// How many values it makes.
    #[must_use]
    pub const fn makes(&self) -> usize {
        self.results as usize
    }

    /// The address of the instruction it came from.
    #[must_use]
    pub const fn address(&self) -> Option<u64> {
        self.at
    }

    /// The block it is in.
    #[must_use]
    pub const fn block(&self) -> Option<BlockId> {
        self.block
    }

    /// The operation after it in its block.
    #[must_use]
    pub const fn next(&self) -> Option<OpId> {
        self.next
    }
}

/// Reading a block that is part of a function.
impl Block {
    /// The values it is handed by the branches that lead to it.
    #[must_use]
    pub fn args(&self) -> &[ValueId] {
        &self.args
    }

    /// Its last operation, which says how it goes on.
    #[must_use]
    pub const fn last(&self) -> Option<OpId> {
        self.last_op
    }
}

/// How many of each there ever were, as long as a table beside them has to be.
impl Function {
    /// How many values were made.
    #[must_use]
    pub fn value_count(&self) -> usize {
        self.values.len()
    }

    /// How many operations were made.
    #[must_use]
    pub fn op_count(&self) -> usize {
        self.ops.len()
    }

    /// How many blocks were made.
    #[must_use]
    pub fn block_count(&self) -> usize {
        self.blocks.len()
    }

    /// The blocks of the function, from the last one on.
    pub fn blocks_backwards(&self) -> impl Iterator<Item = BlockId> {
        let last = self[RegionId::TOP].last_block;
        std::iter::successors(last, |block| self[*block].prev)
    }

    /// The operations of a block, from the last one on.
    pub fn ops_backwards(&self, block: BlockId) -> impl Iterator<Item = OpId> {
        std::iter::successors(self[block].last_op, |op| self[*op].prev)
    }

    /// Where control goes on from an operation that ends a block, and what it
    /// hands to each block. Only a branch of `cf` hands on anything.
    pub fn ways(&self, op: OpId) -> impl Iterator<Item = (BlockId, &[ValueId])> {
        let held = &self[op];
        let (mut left, counts) = match &held.kind {
            Kind::Cf(Cf::Branch) => (&held.operands[..], None),
            // The first operand is what the branch goes by.
            Kind::Cf(Cf::CondBranch { handed }) => (&held.operands[1..], Some(&handed[..])),
            Kind::Cf(Cf::Switch { handed, .. }) => (&held.operands[1..], Some(&handed[..])),
            _ => (&[][..], None),
        };
        held.successors.iter().enumerate().map(move |(at, block)| {
            let count = counts.map_or(left.len(), |counts| counts[at] as usize);
            let (handed, others) = left.split_at(count);
            left = others;
            (*block, handed)
        })
    }
}

impl Function {
    /// The function these numbers are, written whole as `flat.py` writes one.
    ///
    /// # Errors
    ///
    /// [`Stop::Malformed`], when they are none.
    pub fn from_numbers(written: &[i64]) -> Result<Self, Stop> {
        wire::read(written)
    }

    /// The function as numbers, written whole.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when something in it reads what is no longer there.
    pub fn to_numbers(&self) -> Result<Vec<i64>, Stop> {
        wire::write_whole(self)
    }

    /// The rules of `groups` and the clean-ups, round after round, until
    /// nothing changes. Gives whether the function came to rest: run again on
    /// it then, with the same groups or fewer, this would change nothing.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn simplify(&mut self, groups: &[Group]) -> Result<bool, Stop> {
        simplify::simplify(self, &mut Apply::new(groups))
    }

    /// Fold everything that is settled, until nothing more is:
    /// [`Function::simplify`], loads of what `memory` says is stored for good,
    /// jumps through a table made switches, and what is one number on every
    /// way that can run. Gives whether the function came to rest.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn settle(&mut self, groups: &[Group], memory: &mut Memory<'_>) -> Result<bool, Stop> {
        folds::settle(self, &mut Apply::new(groups), memory)
    }

    /// Have each computed jump that is left go by its address. This is for
    /// whoever knows every place that these jumps may lead to, and for the
    /// end: a switch by a number says more. Gives whether there was one.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn go_by_addresses(&mut self) -> Result<bool, Stop> {
        switches::go_by_address(self)
    }

    /// Whether a rule of `groups` has an answer for some computation. It is
    /// left as it was.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a rule cannot go on.
    pub fn fits(&mut self, groups: &[Group]) -> Result<bool, Stop> {
        rewrite::any_fits(self, groups)
    }
}
