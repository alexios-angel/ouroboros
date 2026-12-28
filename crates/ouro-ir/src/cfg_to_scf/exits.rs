//! One block for every kind of way out of a region: `_ExitCombiner` of
//! `passes/graph/cfg_to_scf.py`.

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use super::Lifting;
use super::multiplexer::make_switch;
use crate::Stop;
use crate::function::{BlockId, OpId, RegionId, TypeId};
use crate::kinds::Upstream;

/// The class of a `func.return` that carries nothing, among the numbers the
/// Python gives the classes of written ways out. It is the one way out that
/// is made here.
const PLAIN_RETURN: u32 = 0;

/// What two ways out share when they differ only in what they read.
#[derive(PartialEq, Eq, Hash)]
struct ExitKind {
    /// Its name and all it carries, as one number.
    class: u32,
    operands: usize,
    results: SmallVec<[TypeId; 1]>,
}

/// Gives every kind of way out one block the whole region leaves by.
pub(super) struct ExitCombiner {
    region: RegionId,
    /// Per kind of way out: the first one seen, and the block it now ends.
    exits: FxHashMap<ExitKind, (OpId, BlockId)>,
}

impl ExitCombiner {
    pub(super) fn new(region: RegionId) -> Self {
        Self {
            region,
            exits: FxHashMap::default(),
        }
    }
}

impl Lifting<'_> {
    fn exit_kind(&mut self, op: OpId) -> Result<ExitKind, Stop> {
        let class = if op.index() < self.function.written.ops {
            (self.exits)(op.0)?
        } else if self.function[op].kind == Upstream::Return {
            PLAIN_RETURN
        } else {
            return Err(Stop::NotRepeated(
                "a way out that was made here and is no return",
            ));
        };
        let results = self.function.results(op);
        Ok(ExitKind {
            class,
            operands: self.function[op].operands.len(),
            results: results.map(|result| self.function[result].ty).collect(),
        })
    }

    /// `_ExitCombiner.combine`: have the way out `op` leave by the block of
    /// its kind, which the first of a kind is moved to.
    pub(super) fn combine(&mut self, op: OpId) -> Result<(), Stop> {
        let kind = self.exit_kind(op)?;
        let known = self.combiner.exits.get(&kind).copied();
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
            self.combiner.exits.insert(kind, (op, leave));
            leave
        };
        if self.function[op].block.is_none() {
            return Err(Stop::NotRepeated("a way out that is in no block"));
        }
        let zero = self.switch_value(0)?;
        let handed = self.function[op].operands.clone();
        let branch = make_switch(self.function, zero, &[], (leave, &handed));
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
