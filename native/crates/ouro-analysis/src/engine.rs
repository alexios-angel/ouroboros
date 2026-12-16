//! The worklist engine: `solve` of `analysis/dataflow/engine.py`, as the
//! value sets use it. States go forward from the entry and meet at joins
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

/// The state on entry to each node, in the graph's order. None for a node
/// the entry does not lead to, or that no edge that can be taken reaches.
pub(crate) fn solve<P: Program>(
    graph: &Graph,
    start: State,
    sets: &mut ValueSets<'_, P>,
) -> Result<Vec<Option<State>>, Stop> {
    let ranks = graph.ranks();
    let mut ranked = vec![graph.entry; graph.nodes.len()];
    for (node, rank) in ranks.iter().enumerate() {
        if let Some(rank) = rank {
            ranked[*rank] = node;
        }
    }
    let mut before: Vec<Option<State>> = graph.nodes.iter().map(|_| None).collect();
    let mut visits = vec![0_u32; graph.nodes.len()];
    // The ranks of the nodes whose state changed. The least is worked first.
    let mut work = BTreeSet::new();
    before[graph.entry] = Some(start);
    work.extend(ranks[graph.entry]);
    while let Some(rank) = work.pop_first() {
        let node = &graph.nodes[ranked[rank]];
        let Some(state) = &before[ranked[rank]] else {
            continue;
        };
        let after = sets.node(node, state)?;
        for &other in &node.successors {
            let Some(rank) = ranks[other] else {
                continue;
            };
            let Some(carried) = along(graph, node, &after, other)? else {
                continue;
            };
            let old = before[other].as_ref();
            let mut new = match old {
                Some(old) => State::join(old, &carried)?,
                None => carried.into_owned(),
            };
            if old.is_some_and(|old| new.same_values(old)) {
                continue;
            }
            visits[other] += 1;
            if let Some(old) = old
                && visits[other] > VISITS
            {
                new = State::widen(old, new);
                if new.same_values(old) {
                    continue;
                }
            }
            before[other] = Some(new);
            work.insert(rank);
        }
    }
    Ok(before)
}

#[cfg(test)]
mod tests {
    use std::rc::Rc;

    use ouro_sleigh::pcode::{PcodeOp, Varnode};

    use super::*;
    use crate::graph::Point;
    use crate::opcode::{CBRANCH, COPY, INT_ADD, INT_LESS};
    use crate::state::Key;
    use crate::testing::{Table, constant, memory, numbers, offsets, op, register, sets, told};
    use crate::value_set::ValueSet;

    const COUNT: u64 = 0x100;
    const FLAG: u64 = 0x200;

    fn solved(told_nodes: Vec<(Point, Vec<PcodeOp>, Vec<Point>)>) -> Vec<Option<State>> {
        let graph = Graph::new(told_nodes, (0x10, 0)).expect("a graph");
        let told = told();
        let mut table = Table::default();
        let mut start = State::default();
        start.set(told.sp, Some(offsets(&[0])));
        solve(&graph, start, &mut sets(&told, &mut table)).expect("no stop")
    }

    /// What the place holds before the node at `at`.
    fn held(before: &[Option<State>], at: usize, varnode: &Varnode) -> Option<Rc<ValueSet>> {
        before[at].as_ref()?.values.get(&Key::of(varnode)).cloned()
    }

    fn set(value: u64) -> PcodeOp {
        op(COPY, Some(register(COUNT, 8)), &[constant(value, 8)])
    }

    #[test]
    fn two_ways_into_a_node_meet_there() {
        let flag = register(FLAG, 1);
        let branch = op(CBRANCH, None, &[memory(0x30, 8), flag]);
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
        let more = op(INT_ADD, Some(count), &[count, constant(1, 8)]);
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
        let less = op(INT_LESS, Some(flag), &[count, constant(4, 8)]);
        // The branch is to its own node, which is no way out of it.
        let branch = op(CBRANCH, None, &[memory(0x20, 8), flag]);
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
        let more = op(INT_ADD, Some(count), &[count, constant(1, 8)]);
        let less = op(INT_LESS, Some(flag), &[count, constant(4, 8)]);
        let again = op(CBRANCH, None, &[memory(0x30, 8), flag]);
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
        let less = op(INT_LESS, Some(flag), &[count, constant(4, 8)]);
        let branch = op(CBRANCH, None, &[memory(0x30, 8), flag]);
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
