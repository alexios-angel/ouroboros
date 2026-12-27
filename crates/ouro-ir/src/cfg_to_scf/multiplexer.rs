//! One block standing in front of several: `_switch`, `_Multiplexer` and
//! `_single_entry_block` of `passes/graph/cfg_to_scf.py`.

use indexmap::IndexMap;
use rustc_hash::FxBuildHasher;

use super::{Lifting, add_arguments_from};
use crate::Stop;
use crate::function::{BlockId, Edge, Function, NewOp, OpId, Switch, TypeId, ValueId};
use crate::kinds::SWITCH;

/// One case of a switch: its number, where it leads and what it hands on.
pub(super) type Case = (i64, BlockId, Vec<ValueId>);

/// `_switch`: every branch the lifting makes is a `cf.switch`, with any
/// number of cases. It reads the flag, then what the default is handed, then
/// what each case is; it leads to the default and then to each case.
pub(super) fn make_switch(
    function: &mut Function,
    flag: ValueId,
    cases: &[Case],
    default: (BlockId, &[ValueId]),
) -> OpId {
    let mut operands = vec![flag];
    operands.extend_from_slice(default.1);
    let mut successors = vec![default.0];
    let mut held = Switch::default();
    held.handed.push(default.1.len() as u32);
    for (number, block, handed) in cases {
        operands.extend_from_slice(handed);
        successors.push(*block);
        held.cases.push(*number);
        held.handed.push(handed.len() as u32);
    }
    let made = function.create(NewOp::reading(SWITCH, &operands).leading_to(&successors));
    function.switches.insert(made, held);
    made
}

/// One block standing in front of several, taking every edge that led to
/// them. Its arguments are the arguments of each block it fronts, one after
/// the other, then a discriminator saying which block the edge was going to,
/// and then whatever more its maker asked for.
pub(super) struct Multiplexer {
    pub block: BlockId,
    /// Where each fronted block's arguments start among the multiplexer's.
    /// The blocks keep the order they were first met in: a block's place in
    /// it is its discriminator.
    offsets: IndexMap<BlockId, usize, FxBuildHasher>,
    discriminator: Option<ValueId>,
}

impl Lifting<'_> {
    /// `_Multiplexer.create`: a block in front of `entries`, put after the
    /// first of them, with arguments of the types `extra` after its own.
    pub(super) fn multiplexer(
        &mut self,
        entries: &[BlockId],
        extra: &[TypeId],
    ) -> Result<Multiplexer, Stop> {
        let first = *entries
            .first()
            .ok_or(Stop::NotRepeated("a block in front of no block"))?;
        let block = self.function.new_block();
        self.function.insert_block_after(block, first)?;
        let mut offsets = IndexMap::default();
        for entry in entries {
            if !offsets.contains_key(entry) {
                offsets.insert(*entry, self.function[block].args.len());
                add_arguments_from(self.function, block, *entry);
            }
        }
        let mut discriminator = None;
        if offsets.len() > 1 {
            let zero = self.switch_value(0)?;
            let ty = self.function[zero].ty;
            discriminator = Some(self.function.add_arg(block, ty));
        }
        for ty in extra {
            self.function.add_arg(block, *ty);
        }
        Ok(Multiplexer {
            block,
            offsets,
            discriminator,
        })
    }

    /// `_Multiplexer.redirect`: point `edge` at the multiplexer, handing on
    /// what it handed on before, and `extra` for the arguments its maker
    /// asked for.
    pub(super) fn redirect_to(
        &mut self,
        multiplexer: &Multiplexer,
        edge: Edge,
        extra: &[ValueId],
    ) -> Result<(), Stop> {
        let target = self.function.successor(edge)?;
        let (place, _, offset) = multiplexer
            .offsets
            .get_full(&target)
            .ok_or(Stop::NotRepeated(
                "an edge to a block the multiplexer does not front",
            ))?;
        let offset = *offset;
        let forwarded = self.function.edge_operands(edge)?;
        let arguments = self.function[multiplexer.block].args.clone();
        let taken = self.function[target].args.len();
        let extra_begin = arguments.len().checked_sub(extra.len());
        let discriminator_at = match multiplexer.discriminator {
            Some(_) => extra_begin.and_then(|begin| begin.checked_sub(1)),
            None => None,
        };
        let mut operands = Vec::with_capacity(arguments.len());
        for (index, argument) in arguments.iter().enumerate() {
            let value = if (offset..offset + taken).contains(&index) {
                *forwarded.get(index - offset).ok_or(Stop::NotRepeated(
                    "an edge hands on less than its block takes",
                ))?
            } else if Some(index) == discriminator_at {
                self.switch_value(place as u32)?
            } else if let Some(more) = extra_begin.and_then(|begin| index.checked_sub(begin)) {
                extra[more]
            } else {
                let ty = self.function[*argument].ty;
                self.undef_value(ty)?
            };
            operands.push(value);
        }
        self.function.redirect(edge, multiplexer.block)?;
        self.function.assign(edge, &operands)
    }

    /// `_Multiplexer.switch`: the branch from the multiplexer on to the blocks
    /// it fronts, but for `excluded`. The last of them is the default.
    pub(super) fn switch_from(
        &mut self,
        multiplexer: &Multiplexer,
        excluded: Option<BlockId>,
    ) -> Result<OpId, Stop> {
        let arguments = &self.function[multiplexer.block].args;
        let mut cases: Vec<Case> = Vec::new();
        for (place, (target, offset)) in multiplexer.offsets.iter().enumerate() {
            if Some(*target) != excluded {
                // A slice of a Python list ends where the list does.
                let end = (offset + self.function[*target].args.len()).min(arguments.len());
                let handed = arguments[(*offset).min(end)..end].to_vec();
                cases.push((place as i64, *target, handed));
            }
        }
        let flag = match multiplexer.discriminator {
            Some(flag) if cases.len() != 1 => flag,
            _ => self.switch_value(0)?,
        };
        let (_, default, handed) = cases
            .pop()
            .ok_or(Stop::NotRepeated("a multiplexer that leads on nowhere"))?;
        Ok(make_switch(self.function, flag, &cases, (default, &handed)))
    }

    /// `_single_entry_block`: one block that every one of `edges` leads to
    /// instead, and that leads on to where each was going.
    pub(super) fn single_entry_block(&mut self, edges: &[Edge]) -> Result<Multiplexer, Stop> {
        let entries = edges
            .iter()
            .map(|edge| self.function.successor(*edge))
            .collect::<Result<Vec<_>, _>>()?;
        let multiplexer = self.multiplexer(&entries, &[])?;
        for edge in edges {
            self.redirect_to(&multiplexer, *edge, &[])?;
        }
        let switch = self.switch_from(&multiplexer, None)?;
        self.function.add_last(multiplexer.block, switch);
        Ok(multiplexer)
    }
}
