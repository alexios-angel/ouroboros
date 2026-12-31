//! One block standing in front of several.

use std::ops::Range;

use indexmap::IndexMap;
use rustc_hash::FxBuildHasher;

use super::Lifting;
use crate::Stop;
use crate::function::{BlockId, Edge, OpId, ValueId};
use crate::make::{Case, switch};

/// One block standing in front of several, taking every edge that led to
/// them. Its arguments are the arguments of each block it fronts, one after
/// the other, and then a discriminator saying which block the edge was going
/// to, where there are several. Its maker may add more.
pub(super) struct Multiplexer {
    pub block: BlockId,
    /// Which of the multiplexer's arguments are those of each fronted block.
    /// The blocks keep the order they were first met in: a block's place in
    /// it is its discriminator.
    fronted: IndexMap<BlockId, Range<usize>, FxBuildHasher>,
    discriminator: Option<ValueId>,
}

impl Lifting<'_> {
    /// A block in front of `entries`, put after the first of them.
    pub(super) fn multiplexer(&mut self, entries: &[BlockId]) -> Result<Multiplexer, Stop> {
        let first = *entries
            .first()
            .ok_or(Stop::NotRepeated("a block in front of no block"))?;
        let block = self.function.new_block();
        self.function.insert_block_after(block, first)?;
        let mut fronted = IndexMap::default();
        for entry in entries {
            if !fronted.contains_key(entry) {
                let start = self.function[block].args.len();
                self.function.add_arguments_from(block, *entry);
                fronted.insert(*entry, start..self.function[block].args.len());
            }
        }
        let mut discriminator = None;
        if fronted.len() > 1 {
            let zero = self.switch_value(0);
            let ty = self.function[zero].ty;
            discriminator = Some(self.function.add_arg(block, ty));
        }
        Ok(Multiplexer {
            block,
            fronted,
            discriminator,
        })
    }

    /// Point `edge` at the multiplexer, handing on what it handed on before.
    /// For an argument that its maker added, it hands on nothing yet.
    pub(super) fn redirect_to(
        &mut self,
        multiplexer: &Multiplexer,
        edge: Edge,
    ) -> Result<(), Stop> {
        let target = self.function.successor(edge)?;
        let (place, _, own) = multiplexer
            .fronted
            .get_full(&target)
            .ok_or(Stop::NotRepeated(
                "an edge to a block the multiplexer does not front",
            ))?;
        let forwarded = self.function.edge_operands(edge)?;
        if forwarded.len() < own.len() {
            return Err(Stop::NotRepeated(
                "an edge hands on less than its block takes",
            ));
        }
        let arguments = self.function[multiplexer.block].args.clone();
        let end = multiplexer.fronted.last().map_or(0, |(_, last)| last.end);
        let mut handed = self.undefined_for(&arguments[..own.start]);
        handed.extend_from_slice(&forwarded[..own.len()]);
        handed.extend(self.undefined_for(&arguments[own.end..end]));
        if multiplexer.discriminator.is_some() {
            handed.push(self.switch_value(place as u32));
        }
        self.function.redirect(edge, multiplexer.block)?;
        self.function.assign(edge, &handed)
    }

    /// The branch from the multiplexer on to the blocks it fronts, but for
    /// `excluded`. The last of them is the default.
    pub(super) fn switch_from(
        &mut self,
        multiplexer: &Multiplexer,
        excluded: Option<BlockId>,
    ) -> Result<OpId, Stop> {
        let arguments = &self.function[multiplexer.block].args;
        let mut cases: Vec<Case> = Vec::new();
        for (place, (target, own)) in multiplexer.fronted.iter().enumerate() {
            if Some(*target) != excluded {
                let handed = arguments[own.clone()].to_vec();
                cases.push((place as i64, *target, handed));
            }
        }
        let flag = match multiplexer.discriminator {
            Some(flag) if cases.len() != 1 => flag,
            _ => self.switch_value(0),
        };
        let (_, default, handed) = cases
            .pop()
            .ok_or(Stop::NotRepeated("a multiplexer that leads on nowhere"))?;
        Ok(switch(self.function, flag, &cases, (default, &handed)))
    }

    /// One block that every one of `edges` leads to instead, and that leads
    /// on to where each was going.
    pub(super) fn single_entry_block(&mut self, edges: &[Edge]) -> Result<Multiplexer, Stop> {
        let entries = edges
            .iter()
            .map(|edge| self.function.successor(*edge))
            .collect::<Result<Vec<_>, _>>()?;
        let multiplexer = self.multiplexer(&entries)?;
        for edge in edges {
            self.redirect_to(&multiplexer, *edge)?;
        }
        let switch = self.switch_from(&multiplexer, None)?;
        self.function.add_last(multiplexer.block, switch);
        Ok(multiplexer)
    }
}
