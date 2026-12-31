//! The p-code of one function as a graph.
//!
//! A node is a straight run of operations inside one instruction; its label
//! is the instruction's address and the index of its first operation. So a
//! branch inside an instruction is an edge like any other.

use ouro_sleigh::pcode::{PcodeOp, Varnode};
use rustc_hash::FxHashMap;

use ouro_core::Opcode::{
    BoolAnd, BoolOr, BranchInd, CBranch, Call, CallOther, IntAdd, IntEqual, IntLess, IntLessEqual,
    IntNotEqual, IntSLess, IntSLessEqual, IntSub, Load, Store,
};

use crate::Stop;
use crate::state::STACK;

/// A node's label: an instruction's address and an operation's index in it.
pub type Point = (u64, u64);

const TWICE: Stop = Stop::Malformed("two nodes have one label");
const NO_NODE: Stop = Stop::Malformed("its entry or a successor is no node");
const NO_BYTES: Stop = Stop::Malformed("a place has no bytes");
const NO_SPACE: Stop = Stop::Malformed("a place is in the space kept for the stack");
const TOO_FEW: Stop = Stop::Malformed("an operation has too few inputs");

/// A straight run of operations.
#[derive(Debug)]
pub struct Node {
    /// Where the run starts.
    pub label: Point,
    /// Its operations.
    pub ops: Vec<PcodeOp>,
    /// Where control can go next: places in [`Graph::nodes`].
    pub successors: Vec<usize>,
}

/// One function's nodes.
#[derive(Debug)]
pub struct Graph {
    /// The nodes, in the order they were given.
    pub nodes: Vec<Node>,
    /// The place in `nodes` of the node the function is entered at.
    pub entry: usize,
}

/// How many inputs of an operation a solve looks at without asking whether
/// they are there.
fn needed(op: &PcodeOp) -> usize {
    match op.opcode {
        Store => 3,
        CBranch => 2,
        Call | BranchInd => 1,
        // Nothing asks what such an operation reads.
        CallOther => 0,
        _ if op.output.is_none() => 0,
        Load | IntAdd | IntSub | BoolAnd | BoolOr | IntEqual | IntNotEqual | IntLess
        | IntLessEqual | IntSLess | IntSLessEqual => 2,
        _ => 1,
    }
}

/// Whether a solve can hold what an operation names.
fn well_formed(op: &PcodeOp) -> Result<(), Stop> {
    if op.inputs.len() < needed(op) {
        return Err(TOO_FEW);
    }
    op.output.iter().chain(&op.inputs).try_for_each(held)
}

/// Whether a solve can hold this place.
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
    /// When two nodes have one label, the entry or a successor is no node,
    /// or an operation has too few inputs or names a place there cannot be.
    pub fn new(told: Vec<(Point, Vec<PcodeOp>, Vec<Point>)>, entry: Point) -> Result<Self, Stop> {
        let mut places = FxHashMap::default();
        for (place, (label, ops, _)) in told.iter().enumerate() {
            if places.insert(*label, place).is_some() {
                return Err(TWICE);
            }
            ops.iter().try_for_each(well_formed)?;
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

    /// Every computed jump: where it is, and what holds its target.
    pub(crate) fn computed_jumps(&self) -> impl Iterator<Item = (Point, &Varnode)> {
        self.nodes.iter().flat_map(|node| {
            let (address, first) = node.label;
            let ops = node.ops.iter().enumerate();
            let jumps = ops.filter(|(_, op)| op.opcode == BranchInd);
            jumps.map(move |(index, op)| {
                let index = first.saturating_add(index as u64);
                ((address, index), &op.inputs[0])
            })
        })
    }

    /// The node that the operation at a point is in, and the operations of it
    /// that come before: the last node of the instruction that starts there or
    /// earlier.
    pub(crate) fn up_to(&self, (address, index): Point) -> Option<(usize, &[PcodeOp])> {
        let nodes = self.nodes.iter().enumerate();
        let starts = nodes.filter(|(_, node)| node.label.0 == address && node.label.1 <= index);
        let (place, node) = starts.max_by_key(|(_, node)| node.label)?;
        let before = usize::try_from(index - node.label.1).unwrap_or(usize::MAX);
        Some((place, &node.ops[..before.min(node.ops.len())]))
    }

    /// Each node's place in reverse post-order from the entry, or none for
    /// a node the entry does not lead to.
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
    fn what_is_no_graph_is_malformed() {
        let twice = vec![bare((0, 0), &[]), bare((0, 0), &[])];
        assert_eq!(Graph::new(twice, (0, 0)).err(), Some(TWICE));
        let nowhere = vec![bare((0, 0), &[(9, 0)])];
        assert_eq!(Graph::new(nowhere, (0, 0)).err(), Some(NO_NODE));
        let no_entry = vec![bare((0, 0), &[])];
        assert_eq!(Graph::new(no_entry, (0, 1)).err(), Some(NO_NODE));
    }

    #[test]
    fn a_place_there_cannot_be_is_malformed() {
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

    #[test]
    fn an_operation_has_the_inputs_a_solve_reads() {
        let with = |opcode, output, count: u64| {
            let inputs: Vec<Varnode> = (0..count).map(|at| register(8 * at, 8)).collect();
            let inputs = Inputs::from_slice(&inputs);
            let op = PcodeOp {
                opcode,
                output,
                inputs,
            };
            Graph::new(vec![((0, 0), vec![op], Vec::new())], (0, 0)).err()
        };
        let out = Some(register(0x100, 8));
        let least = [
            (Store, None, 3),
            (CBranch, None, 2),
            (BranchInd, None, 1),
            (Call, None, 1),
            (Load, out, 2),
            (IntAdd, out, 2),
            (IntSub, out, 2),
            (BoolAnd, out, 2),
            (BoolOr, out, 2),
            (IntEqual, out, 2),
            (IntSLess, out, 2),
            (Copy, out, 1),
        ];
        for (opcode, output, count) in least {
            assert_eq!(with(opcode, output, count), None, "{opcode:?}");
            let fewer = with(opcode, output, count - 1);
            assert_eq!(fewer, Some(TOO_FEW), "{opcode:?}");
        }
        // Without a result nothing asks what the operation read.
        assert_eq!(with(CallOther, out, 0), None);
        assert_eq!(with(IntAdd, None, 0), None);
    }
}
