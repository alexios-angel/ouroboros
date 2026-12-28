//! The p-code of one function as a graph: `Graph` of
//! `analysis/dataflow/graph.py`, as far as the value sets ask it.
//!
//! The Python builds the graph from the project file, and hands it over
//! node by node. A node is a straight run of operations inside one
//! instruction; its label is the instruction's address and the index of its
//! first operation.

use ouro_sleigh::pcode::{PcodeOp, Varnode};
use rustc_hash::FxHashMap;

use crate::Stop;
use crate::state::STACK;

/// A node's label: an instruction's address and an operation's index in it.
pub type Point = (u64, u64);

const TWICE: Stop = Stop("two nodes of one label");
const NO_NODE: Stop = Stop("an entry or a successor that is no node");
const NO_BYTES: Stop = Stop("a place of no bytes");
const NO_SPACE: Stop = Stop("a place in a space the twin keeps for the stack");

/// A straight run of operations.
#[derive(Debug)]
pub struct Node {
    /// Where the run starts.
    pub label: Point,
    /// Its operations.
    pub ops: Vec<PcodeOp>,
    /// Where control can go next: places in [`Graph::nodes`], in the order
    /// the Python has them.
    pub successors: Vec<usize>,
}

/// One function's nodes.
#[derive(Debug)]
pub struct Graph {
    /// The nodes, in the order the Python's dictionary has them.
    pub nodes: Vec<Node>,
    /// The place in `nodes` of the node the function is entered at.
    pub entry: usize,
}

/// Whether the twin can hold this place. The Python fails on arithmetic
/// with a place of no bytes; where it would not get that far, stopping is
/// still right.
fn held(varnode: &Varnode) -> Result<(), Stop> {
    if varnode.size == 0 {
        return Err(NO_BYTES);
    }
    if varnode.space == STACK {
        return Err(NO_SPACE);
    }
    Ok(())
}

impl Graph {
    /// The graph of these nodes, each given as its label, its operations
    /// and the labels of its successors.
    ///
    /// # Errors
    ///
    /// When two nodes have one label, the entry or a successor is no node
    /// (the Python fails when it orders such a graph), or an operation
    /// names a place the twin does not hold.
    pub fn new(told: Vec<(Point, Vec<PcodeOp>, Vec<Point>)>, entry: Point) -> Result<Self, Stop> {
        let mut places = FxHashMap::default();
        for (place, (label, ops, _)) in told.iter().enumerate() {
            if places.insert(*label, place).is_some() {
                return Err(TWICE);
            }
            for op in ops {
                op.output.iter().chain(&op.inputs).try_for_each(held)?;
            }
        }
        let place_of = |label: &Point| places.get(label).copied().ok_or(NO_NODE);
        let entry = place_of(&entry)?;
        let nodes = told
            .into_iter()
            .map(|(label, ops, successors)| {
                let successors = successors.iter().map(place_of).collect::<Result<_, _>>()?;
                Ok(Node {
                    label,
                    ops,
                    successors,
                })
            })
            .collect::<Result<_, Stop>>()?;
        Ok(Self { nodes, entry })
    }

    /// Each node's place in reverse post-order from the entry, or none for
    /// a node the entry does not lead to: `order`, turned round.
    #[must_use]
    pub fn ranks(&self) -> Vec<Option<usize>> {
        let mut seen = vec![false; self.nodes.len()];
        let mut done = Vec::new();
        // Each node on the way down, with how many of its successors were looked at.
        let mut way = vec![(self.entry, 0)];
        seen[self.entry] = true;
        while let Some(top) = way.last_mut() {
            let (node, looked) = *top;
            if let Some(&next) = self.nodes[node].successors.get(looked) {
                top.1 += 1;
                if !seen[next] {
                    seen[next] = true;
                    way.push((next, 0));
                }
            } else {
                done.push(node);
                way.pop();
            }
        }
        let mut ranks = vec![None; self.nodes.len()];
        for (rank, node) in done.into_iter().rev().enumerate() {
            ranks[node] = Some(rank);
        }
        ranks
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use ouro_sleigh::pcode::Inputs;

    use super::*;
    use ouro_core::Opcode::Copy;

    /// A node of no operations.
    pub(crate) fn bare(label: Point, successors: &[Point]) -> (Point, Vec<PcodeOp>, Vec<Point>) {
        (label, Vec::new(), successors.to_vec())
    }

    fn copy(output: Varnode, input: Varnode) -> PcodeOp {
        PcodeOp {
            opcode: Copy,
            output: Some(output),
            inputs: Inputs::from_slice(&[input]),
        }
    }

    fn register(offset: u64, size: u32) -> Varnode {
        Varnode {
            space: 4,
            size,
            offset,
        }
    }

    #[test]
    fn nodes_are_ranked_in_reverse_post_order() {
        // A diamond with a way back, written out of order as a dictionary may be.
        let (a, b, c, d) = ((0, 0), (1, 0), (2, 0), (3, 0));
        let told = vec![
            bare(d, &[a]),
            bare(b, &[d]),
            bare(a, &[b, c]),
            bare(c, &[d]),
        ];
        let graph = Graph::new(told, a).expect("a graph");
        assert_eq!(graph.entry, 2);
        assert_eq!(graph.nodes[2].successors, [1, 3]);
        // Post-order is b's way first: d, b, then c, then a.
        assert_eq!(graph.ranks(), [Some(3), Some(2), Some(0), Some(1)]);
    }

    #[test]
    fn a_node_the_entry_does_not_lead_to_has_no_rank() {
        let told = vec![bare((0, 0), &[]), bare((1, 0), &[(0, 0)])];
        let graph = Graph::new(told, (0, 0)).expect("a graph");
        assert_eq!(graph.ranks(), [Some(0), None]);
    }

    #[test]
    fn a_successor_met_twice_is_ranked_once() {
        let told = vec![
            bare((0, 0), &[(1, 0), (1, 0), (0, 0)]),
            bare((1, 0), &[(1, 0)]),
        ];
        let graph = Graph::new(told, (0, 0)).expect("a graph");
        assert_eq!(graph.ranks(), [Some(0), Some(1)]);
    }

    #[test]
    fn a_graph_the_python_fails_on_is_not_held() {
        let twice = vec![bare((0, 0), &[]), bare((0, 0), &[])];
        assert_eq!(Graph::new(twice, (0, 0)).err(), Some(TWICE));
        let nowhere = vec![bare((0, 0), &[(9, 0)])];
        assert_eq!(Graph::new(nowhere, (0, 0)).err(), Some(NO_NODE));
        let no_entry = vec![bare((0, 0), &[])];
        assert_eq!(Graph::new(no_entry, (0, 1)).err(), Some(NO_NODE));
    }

    #[test]
    fn a_place_the_twin_does_not_hold_stops_it() {
        let node = |op| vec![((0, 0), vec![op], Vec::new())];
        let fine = node(copy(register(0, 8), register(8, 8)));
        assert!(Graph::new(fine, (0, 0)).is_ok());
        let no_bytes_in = node(copy(register(0, 8), register(8, 0)));
        assert_eq!(Graph::new(no_bytes_in, (0, 0)).err(), Some(NO_BYTES));
        let no_bytes_out = node(copy(register(0, 0), register(8, 8)));
        assert_eq!(Graph::new(no_bytes_out, (0, 0)).err(), Some(NO_BYTES));
        let mut stack = register(0, 8);
        stack.space = STACK;
        let reads_it = node(copy(register(0, 8), stack));
        assert_eq!(Graph::new(reads_it, (0, 0)).err(), Some(NO_SPACE));
        let writes_it = node(copy(stack, register(0, 8)));
        assert_eq!(Graph::new(writes_it, (0, 0)).err(), Some(NO_SPACE));
    }
}
