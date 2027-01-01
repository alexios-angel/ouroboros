//! What is settled of a function before any of it is written, in one look at
//! each of its operations, from the last one to the first.

use ouro_ir::kinds::{Cf, Kind, Pcode};
use ouro_ir::{BlockId, Function, OpId, Place, Signature, ValueId};

use super::inline::InPlace;
use super::signs::Signs;

/// Whether an operation is how its block goes on to another.
const fn goes_on(kind: &Kind) -> bool {
    matches!(
        kind,
        Kind::Cf(Cf::Branch | Cf::CondBranch { .. } | Cf::Switch { .. })
    )
}

/// What is settled of a function.
pub(crate) struct Settled<'a> {
    pub(super) in_place: InPlace<'a>,
    pub(super) signs: Signs<'a>,
    /// Where the values came in that the function was given.
    pub(super) inputs: Vec<Place>,
    /// What the function gives, where it gives anything.
    pub(super) given: Option<ValueId>,
    /// The operations that are written as statements, but for those that are
    /// how a block goes on.
    standing: Vec<OpId>,
    /// The blocks in their order, and how many of `standing` each has.
    blocks: Vec<(BlockId, usize)>,
}

impl<'a> Settled<'a> {
    pub(super) fn of(function: &'a Function, signature: &Signature) -> Self {
        let mut found = Self {
            in_place: InPlace::new(function),
            signs: Signs::new(function),
            inputs: Vec::new(),
            given: None,
            standing: Vec::new(),
            blocks: Vec::new(),
        };
        for block in function.blocks_backwards() {
            let others = found.standing.len();
            for op in function.ops_backwards(block) {
                found.see(function, op);
            }
            found.blocks.push((block, found.standing.len() - others));
        }
        found.standing.reverse();
        found.blocks.reverse();
        found.signs.settle(signature);
        found
    }

    fn see(&mut self, function: &Function, op: OpId) {
        self.signs.hear(op);
        let held = &function[op];
        if self.in_place.choose(op) && !goes_on(held.kind()) {
            self.standing.push(op);
        }
        match held.kind() {
            Kind::Pcode(Pcode::Input { varnode }) => self.inputs.push(*varnode),
            // The first one that gives anything says what the function gives.
            Kind::Pcode(Pcode::Return { .. }) => {
                self.given = held.operands().first().copied().or(self.given);
            }
            _ => {}
        }
    }

    /// The block that is all there is of the function, where one is.
    pub(super) fn only(&self) -> Option<BlockId> {
        match self.blocks[..] {
            [(only, _)] => Some(only),
            _ => None,
        }
    }

    /// The blocks in their order, each with the operations that are written as
    /// statements, but for how it goes on.
    pub(crate) fn blocks(&self) -> impl Iterator<Item = (BlockId, &[OpId])> {
        let mut left = &self.standing[..];
        self.blocks.iter().map(move |(block, count)| {
            let (own, others) = left.split_at(*count);
            left = others;
            (*block, own)
        })
    }
}
