//! The values that a branch hands on to the blocks it leads to.

use smallvec::SmallVec;

use super::{BlockId, Function, OpId, Operands, Use, ValueId};
use crate::kinds::{Cf, Kind};
use crate::stop::Stop;

/// One successor of a block's last operation: `Edge` of `passes/graph/edges.py`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) struct Edge {
    pub source: BlockId,
    pub index: usize,
}

impl Function {
    /// The edges into a block, newest first: `predecessors`.
    pub(crate) fn predecessors(&self, block: BlockId) -> Result<Vec<Edge>, Stop> {
        self.edges_into(block).collect()
    }

    fn edges_into(&self, block: BlockId) -> impl Iterator<Item = Result<Edge, Stop>> {
        self.branches_to(block).map(|branch| {
            let source = self[branch.op].block.ok_or(Stop::NotRepeated(
                "an operation in no block leads to a block",
            ))?;
            Ok(Edge {
                source,
                index: branch.index as usize,
            })
        })
    }

    /// The values that branches hand a block for one of its arguments.
    pub(crate) fn arriving(&self, block: BlockId, index: u32) -> Result<Vec<ValueId>, Stop> {
        self.edges_into(block)
            .map(|edge| {
                let (op, first, count) = self.span(edge?)?;
                let handed = &self[op].operands[first..first + count];
                let value = handed.get(index as usize).copied();
                value.ok_or(Stop::Malformed(
                    "a branch that hands on less than its block takes",
                ))
            })
            .collect()
    }

    /// The argument of a block that a branch hands one of its operands on as.
    /// None for what a branch goes by, and for what others read.
    pub(crate) fn handed_on_as(&self, reader: Use) -> Option<ValueId> {
        let spans = self.each_span(reader.op)?;
        let mut ways = spans.zip(&self[reader.op].successors);
        // A block takes as many as it is handed: what comes after those goes
        // another way.
        let taken = ways.find_map(|((first, _), block)| {
            let at = (reader.index as usize).checked_sub(first)?;
            self[*block].args.get(at)
        });
        taken.copied()
    }

    /// Whether an operation hands values to its successors' arguments:
    /// `_is_branch` of `passes/graph/simplify_regions.py`.
    pub(crate) fn is_branch(&self, op: Option<OpId>) -> bool {
        op.is_some_and(|op| matches!(self[op].kind, Kind::Cf(Cf::Branch | Cf::CondBranch { .. })))
    }

    /// Where among its operands a branch keeps what it hands each successor,
    /// as (first, how many). None for what is no branch of `cf`.
    pub(crate) fn each_span(
        &self,
        op: OpId,
    ) -> Option<impl Iterator<Item = (usize, usize)> + Clone> {
        let held = &self[op];
        // A branch that leads one way hands on all that it reads. The first operand of any
        // other is what it goes by.
        let (all, handed) = match &held.kind {
            Kind::Cf(Cf::Branch) => (Some(held.operands.len()), &[][..]),
            Kind::Cf(Cf::CondBranch { handed }) => (None, &handed[..]),
            Kind::Cf(Cf::Switch { handed, .. }) => (None, &handed[..]),
            _ => return None,
        };
        let handed = handed.iter().map(|count| *count as usize);
        let counts = all.into_iter().chain(handed);
        Some(counts.scan(usize::from(all.is_none()), |next, count| {
            let first = *next;
            *next += count;
            Some((first, count))
        }))
    }

    /// Where an operation leads, and what it hands on there. That is None for what is no branch
    /// of `cf`, of which nobody knows.
    pub(crate) fn ways_out(&self, op: OpId) -> impl Iterator<Item = (BlockId, Option<&[ValueId]>)> {
        let held = &self[op];
        let mut spans = self.each_span(op);
        held.successors.iter().map(move |block| {
            let span = spans.as_mut().map(|spans| spans.next().unwrap_or_default());
            let handed = span.map(|(first, count)| held.operands.get(first..first + count));
            (*block, handed.map(Option::unwrap_or_default))
        })
    }

    /// The same in a list.
    pub(crate) fn spans(&self, op: OpId) -> Option<SmallVec<[(usize, usize); 2]>> {
        self.each_span(op).map(Iterator::collect)
    }

    /// The same, where the clean-ups follow what is handed on:
    /// `successor_operands` of `passes/graph/simplify_regions.py`, which
    /// knows the branches one way and two ways and takes a switch for an
    /// operation that reads all its operands itself.
    pub(crate) fn handed(&self, op: OpId) -> Option<SmallVec<[(usize, usize); 2]>> {
        self.is_branch(Some(op)).then(|| self.spans(op))?
    }

    /// Whether a branch hands each block it leads to as many values as the
    /// block takes. What is no such branch hands on nothing that could be amiss.
    pub(crate) fn hands_what_is_taken(&self, op: OpId) -> bool {
        let held = &self[op];
        let Some(spans) = self.each_span(op) else {
            return true;
        };
        let taken = held.successors.iter().map(|block| self[*block].args.len());
        let reads = spans.clone().last().map_or(0, |span| span.0 + span.1);
        spans.map(|span| span.1).eq(taken) && reads == held.operands.len()
    }

    /// The operation an edge belongs to and where it keeps the edge's values:
    /// `Edge._span`, which only knows the branches of the `cf` dialect.
    fn span(&self, edge: Edge) -> Result<(OpId, usize, usize), Stop> {
        let stop = Stop::NotRepeated("an edge of an operation that is no branch of `cf`");
        let missing = Stop::NotRepeated("an edge its branch does not have");
        let op = self[edge.source].last_op.ok_or(stop.clone())?;
        let mut spans = self.each_span(op).ok_or(stop)?;
        let (first, count) = spans.nth(edge.index).ok_or(missing)?;
        if first + count > self[op].operands.len() {
            return Err(Stop::NotRepeated(
                "a branch that says it hands more than it reads",
            ));
        }
        Ok((op, first, count))
    }

    /// The edges out of a block, in the order of where they lead:
    /// `successor_edges`.
    pub(crate) fn successor_edges(
        &self,
        block: BlockId,
    ) -> impl DoubleEndedIterator<Item = Edge> + use<> {
        (0..self.successors(block).len()).map(move |index| Edge {
            source: block,
            index,
        })
    }

    /// Have an edge lead to `block` instead: `Edge.set_successor`.
    pub(crate) fn redirect(&mut self, edge: Edge, block: BlockId) -> Result<(), Stop> {
        let op = self[edge.source]
            .last_op
            .filter(|op| edge.index < self[*op].successors.len())
            .ok_or(Stop::NotRepeated("an edge its branch does not have"))?;
        self.set_successor(op, edge.index, block);
        Ok(())
    }

    /// Have an edge hand on `values` after what it hands on: `Edge.append`.
    /// With no values the branch still gets all its operands anew.
    pub(crate) fn append(&mut self, edge: Edge, values: &[ValueId]) -> Result<(), Stop> {
        let mut handed = self.edge_operands(edge)?;
        handed.extend_from_slice(values);
        self.assign(edge, &handed)
    }

    /// The block an edge leads to: `Edge.successor`.
    pub(crate) fn successor(&self, edge: Edge) -> Result<BlockId, Stop> {
        let op = self[edge.source]
            .last_op
            .ok_or(Stop::NotRepeated("an edge out of an empty block"))?;
        self[op]
            .successors
            .get(edge.index)
            .copied()
            .ok_or(Stop::NotRepeated("an edge its branch does not have"))
    }

    /// The values an edge hands on: `Edge.operands`.
    pub(crate) fn edge_operands(&self, edge: Edge) -> Result<Operands, Stop> {
        let (op, first, count) = self.span(edge)?;
        Ok(SmallVec::from_slice(
            &self[op].operands[first..first + count],
        ))
    }

    /// Have an edge hand on `values` instead: `Edge.assign`. The branch gets
    /// all its operands anew, so each becomes the newest reader of its value.
    pub(crate) fn assign(&mut self, edge: Edge, values: &[ValueId]) -> Result<(), Stop> {
        let (op, first, count) = self.span(edge)?;
        let mut operands = self[op].operands.clone();
        let tail: Operands = operands.drain(first + count..).collect();
        operands.truncate(first);
        operands.extend_from_slice(values);
        operands.extend(tail);
        self.set_operands(op, &operands);
        let count = values.len() as u32;
        match &mut self[op].kind {
            Kind::Cf(Cf::CondBranch { handed }) => handed[edge.index] = count,
            Kind::Cf(Cf::Switch { handed, .. }) => handed[edge.index] = count,
            _ => {}
        }
        Ok(())
    }

    /// Have a branch read these operands, of which each way gets so many after what
    /// the branch goes by. Each becomes the newest reader of its value.
    pub(crate) fn hand_on(&mut self, branch: OpId, operands: &[ValueId], counts: &[usize]) {
        self.set_operands(branch, operands);
        let handed = match &mut self[branch].kind {
            Kind::Cf(Cf::CondBranch { handed }) => &mut handed[..],
            Kind::Cf(Cf::Switch { handed, .. }) => &mut handed[..],
            _ => return,
        };
        for (handed, count) in handed.iter_mut().zip(counts) {
            *handed = *count as u32;
        }
    }
}

#[cfg(test)]
mod tests {
    use crate::function::{BlockId, Function, ValueId};
    use crate::testing::{back, x86_function};

    /// What the operand at `index` of a block's last operation is handed on as.
    fn handed(function: &Function, block: BlockId, index: u32) -> Option<ValueId> {
        let op = function[block].last_op.unwrap();
        let mut readers = function.readers(function[op].operands[index as usize]);
        let reader = readers.find(|one| (one.op, one.index) == (op, index));
        function.handed_on_as(reader.unwrap())
    }

    #[test]
    fn a_branch_hands_a_value_on_as_the_argument_in_its_place() {
        let body = "%t = \"pcode.bool\"(%rdi) : (i64) -> i1\n\
                    cf.cond_br %t, ^one(%rdi, %rsi : i64, i64), ^two(%rdi : i64)\n\
                    ^one(%a: i64, %b: i64):\ncf.br ^two(%b : i64)\n^two(%c: i64):\n";
        let function = x86_function(&[body, &back(&["c"])].concat());
        let blocks: Vec<_> = function.blocks_in_order().collect();
        let [a, b] = function[blocks[1]].args[..] else {
            panic!("two arguments")
        };
        let c = Some(function[blocks[2]].args[0]);
        // The first operand is what the branch goes by.
        let ways = [0, 1, 2, 3].map(|index| handed(&function, blocks[0], index));
        assert_eq!(ways, [None, Some(a), Some(b), c]);
        assert_eq!(handed(&function, blocks[1], 0), c);
        // A return hands nothing to a block.
        assert_eq!(handed(&function, blocks[2], 0), None);
    }
}
