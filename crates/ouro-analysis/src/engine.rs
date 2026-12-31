//! The worklist engine. States go forward from the entry and meet at joins
//! until nothing changes; a node visited too often is widened.

use std::collections::BTreeSet;

use crate::Stop;
use crate::branches::along;
use crate::graph::Graph;
use crate::state::State;
use crate::vsa::{Program, ValueSets};

/// How often one node may be visited before its state is given up to
/// [`State::widen`].
pub(crate) const VISITS: u32 = 40;

impl<P: Program> ValueSets<'_, P> {
    /// The state on entry to each node, in the graph's order. None for a node
    /// the entry does not lead to, or that no edge that can be taken reaches.
    pub(crate) fn before_each(
        &mut self,
        graph: &Graph,
        start: State,
    ) -> Result<Vec<Option<State>>, Stop> {
        let mut work = Work::new(graph, start);
        while let Some(node) = work.next() {
            let Some(state) = &work.before[node] else {
                continue;
            };
            let after = self.node(&graph.nodes[node], state)?;
            for &other in &graph.nodes[node].successors {
                work.carry((node, other), &after);
            }
        }
        Ok(work.before)
    }
}

/// What a solve has found so far, and what it still has to visit.
struct Work<'a> {
    graph: &'a Graph,
    /// The place of each node in the order they are visited in.
    ranks: Vec<Option<usize>>,
    /// The node at each of these places.
    ranked: Vec<usize>,
    before: Vec<Option<State>>,
    visits: Vec<u32>,
    /// The ranks of the nodes whose state changed. The least is worked first.
    changed: BTreeSet<usize>,
}

impl<'a> Work<'a> {
    fn new(graph: &'a Graph, start: State) -> Self {
        let ranks = graph.ranks();
        let mut ranked = vec![graph.entry; graph.nodes.len()];
        for (node, rank) in ranks.iter().enumerate() {
            if let Some(rank) = rank {
                ranked[*rank] = node;
            }
        }
        let mut before: Vec<Option<State>> = graph.nodes.iter().map(|_| None).collect();
        before[graph.entry] = Some(start);
        Self {
            graph,
            changed: ranks[graph.entry].into_iter().collect(),
            visits: vec![0; ranks.len()],
            ranks,
            ranked,
            before,
        }
    }

    fn next(&mut self) -> Option<usize> {
        Some(self.ranked[self.changed.pop_first()?])
    }

    /// Bring the state past one node to the next, along the edge between them.
    fn carry(&mut self, (from, to): (usize, usize), after: &State) {
        let nodes = &self.graph.nodes;
        let Some(rank) = self.ranks[to] else {
            return;
        };
        let Some(carried) = along((&nodes[from], &nodes[to]), after) else {
            return;
        };
        let new = match &self.before[to] {
            None => carried.into_owned(),
            Some(old) => {
                let new = State::join(old, &carried);
                if new.same_values(old) {
                    return;
                }
                let is_wide = self.visits[to] >= VISITS;
                let new = if is_wide { State::widen(old, new) } else { new };
                if is_wide && new.same_values(old) {
                    self.visits[to] += 1;
                    return;
                }
                new
            }
        };
        self.visits[to] += 1;
        self.before[to] = Some(new);
        self.changed.insert(rank);
    }
}

#[cfg(test)]
mod tests {
    use std::rc::Rc;

    use ouro_sleigh::pcode::{PcodeOp, Varnode};

    use super::*;
    use crate::graph::Point;
    use crate::state::Key;
    use crate::testing::{Table, constant, memory, numbers, offsets, op, register, sets, told};
    use crate::value_set::ValueSet;
    use ouro_core::Opcode::{CBranch, Copy, IntAdd, IntLess};

    const COUNT: u64 = 0x100;
    const FLAG: u64 = 0x200;

    fn solved(told_nodes: Vec<(Point, Vec<PcodeOp>, Vec<Point>)>) -> Vec<Option<State>> {
        let graph = Graph::new(told_nodes, (0x10, 0)).expect("a graph");
        let told = told();
        let mut table = Table::default();
        let mut start = State::default();
        start.set(told.sp, Some(offsets(&[0])));
        let mut sets = sets(&told, &mut table);
        sets.before_each(&graph, start).expect("no stop")
    }

    /// What the place holds before the node at `at`.
    fn held(before: &[Option<State>], at: usize, varnode: &Varnode) -> Option<Rc<ValueSet>> {
        before[at].as_ref()?.values.get(&Key::of(varnode)).cloned()
    }

    fn set(value: u64) -> PcodeOp {
        op(Copy, Some(register(COUNT, 8)), &[constant(value, 8)])
    }

    #[test]
    fn two_ways_into_a_node_meet_there() {
        let flag = register(FLAG, 1);
        let branch = op(CBranch, None, &[memory(0x30, 8), flag]);
        let before = solved(vec![
            ((0x10, 0), vec![branch], vec![(0x30, 0), (0x20, 0)]),
            ((0x20, 0), vec![set(1)], vec![(0x40, 0)]),
            ((0x30, 0), vec![set(2)], vec![(0x40, 0)]),
            ((0x40, 0), vec![], vec![]),
            ((0x50, 0), vec![], vec![(0x40, 0)]),
        ]);
        let count = register(COUNT, 8);
        assert_eq!(held(&before, 0, &count), None);
        assert_eq!(held(&before, 3, &count), Some(numbers(&[1, 2], 64)));
        // Nothing leads to the last node, so nothing is known before it.
        assert!(before[4].is_none());
        assert!(before[1].is_some() && before[2].is_some());
    }

    #[test]
    fn a_count_that_grows_round_a_loop_is_given_up() {
        let count = register(COUNT, 8);
        let more = op(IntAdd, Some(count), &[count, constant(1, 8)]);
        let before = solved(vec![
            ((0x10, 0), vec![set(0)], vec![(0x20, 0)]),
            ((0x20, 0), vec![more], vec![(0x20, 0), (0x30, 0)]),
            ((0x30, 0), vec![], vec![]),
        ]);
        // The head was visited once from the entry and forty times round:
        // the count from nought to forty was still changing, and is given up.
        assert_eq!(held(&before, 1, &count), None);
        assert_eq!(held(&before, 2, &count), None);
        assert_eq!(
            held(&before, 1, &register(crate::testing::SP, 8)),
            Some(offsets(&[0]))
        );
    }

    #[test]
    fn a_branch_to_neither_way_out_is_not_taken_either_way() {
        let (count, flag) = (register(COUNT, 8), register(FLAG, 1));
        let less = op(IntLess, Some(flag), &[count, constant(4, 8)]);
        // The branch is to its own node, which is no way out of it.
        let branch = op(CBranch, None, &[memory(0x20, 8), flag]);
        let ways = |first| {
            let tested = vec![less.clone(), branch.clone()];
            solved(vec![
                ((0x10, 0), vec![set(first)], vec![(0x20, 0)]),
                ((0x20, 0), tested, vec![(0x30, 0), (0x40, 0)]),
                ((0x30, 0), vec![], vec![]),
                ((0x40, 0), vec![], vec![]),
            ])
        };
        // Below four the test holds, so neither way out can be gone.
        let before = ways(0);
        assert!(before[2].is_none() && before[3].is_none());
        // From four up it does not hold, and both can.
        let before = ways(9);
        assert_eq!(held(&before, 2, &count), Some(numbers(&[9], 64)));
        assert_eq!(held(&before, 3, &count), Some(numbers(&[9], 64)));
    }

    #[test]
    fn a_branch_narrows_what_goes_round_a_loop() {
        let (count, flag) = (register(COUNT, 8), register(FLAG, 1));
        let more = op(IntAdd, Some(count), &[count, constant(1, 8)]);
        let less = op(IntLess, Some(flag), &[count, constant(4, 8)]);
        let again = op(CBranch, None, &[memory(0x30, 8), flag]);
        let before = solved(vec![
            ((0x10, 0), vec![set(0)], vec![(0x20, 0)]),
            ((0x20, 0), vec![less, again], vec![(0x30, 0), (0x40, 0)]),
            ((0x30, 0), vec![more], vec![(0x20, 0)]),
            ((0x40, 0), vec![], vec![]),
        ]);
        // Round the loop the count is below four; past it, it is four.
        assert_eq!(
            held(&before, 1, &count),
            Some(numbers(&[0, 1, 2, 3, 4], 64))
        );
        assert_eq!(held(&before, 2, &count), Some(numbers(&[0, 1, 2, 3], 64)));
        assert_eq!(held(&before, 3, &count), Some(numbers(&[4], 64)));
    }

    #[test]
    fn an_edge_that_cannot_be_taken_leads_nowhere() {
        let (count, flag) = (register(COUNT, 8), register(FLAG, 1));
        let less = op(IntLess, Some(flag), &[count, constant(4, 8)]);
        let branch = op(CBranch, None, &[memory(0x30, 8), flag]);
        let before = solved(vec![
            (
                (0x10, 0),
                vec![set(9), less, branch],
                vec![(0x30, 0), (0x20, 0)],
            ),
            ((0x20, 0), vec![], vec![]),
            ((0x30, 0), vec![], vec![]),
        ]);
        assert!(before[1].is_some());
        assert!(before[2].is_none());
    }
}
