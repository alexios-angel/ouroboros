//! The value sets of one function, and where its computed jumps can go:
//! `ValueSets` of `analysis/vsa.py`.

use std::rc::Rc;

use ouro_sleigh::pcode::Varnode;
use rustc_hash::FxHashMap;

use crate::graph::{Graph, Point};
use crate::opcode::BRANCHIND;
use crate::state::{FAR, Key, STACK, State};
use crate::step::input;
use crate::value_set::{Plain, Stack, ValueSet};
use crate::{Stop, engine};

/// What a solve asks of the program: `Known` of `analysis/vsa.py`.
pub trait Program {
    /// The number the program's file fixes for the `size` bytes at
    /// `address`, where the program cannot change them.
    ///
    /// # Errors
    ///
    /// When the answer is one the twin does not hold.
    fn fixed(&mut self, address: u64, size: u32) -> Result<Option<u128>, Stop>;

    /// Whether the function at `address` is a library function known to
    /// leave memory as it is.
    ///
    /// # Errors
    ///
    /// When the answer is one the twin does not hold.
    fn leaves_memory(&mut self, address: u64) -> Result<bool, Stop>;
}

/// What a solve is told of the language and its calling convention.
#[derive(Debug)]
pub struct Told {
    /// The space memory is in.
    pub ram: u32,
    /// How many bits an address has.
    pub pointer: u32,
    /// The stack pointer.
    pub sp: Key,
    /// The registers a call may change.
    pub killed: Vec<Key>,
    /// How far a call moves the stack pointer.
    pub extra_pop: i128,
    /// For each space, whether its numbers have their highest byte first.
    pub bigendian: Vec<bool>,
}

/// One function's solve: what it is told, whom it asks, and what it was
/// already answered.
pub struct ValueSets<'a, P> {
    pub(crate) told: &'a Told,
    pub(crate) program: &'a mut P,
    /// What the file fixes at each place asked of.
    pub(crate) fixed: FxHashMap<(u64, u32), Option<Rc<ValueSet>>>,
    /// Whether each function asked of leaves memory as it is.
    pub(crate) leaves: FxHashMap<u64, bool>,
}

/// What a solve found.
#[derive(Debug)]
pub struct Solved {
    /// The state before each node, in the graph's order. None for a node
    /// that the entry does not lead to.
    pub before: Vec<Option<State>>,
    /// For each computed jump whose every target is listed: the address of
    /// the instruction its node is in, and the targets, rising. The Python
    /// goes on to ask which of them are code.
    pub jumps: Vec<(u64, Rc<[u128]>)>,
}

const NO_SPACE: Stop = Stop("a language with a space the twin keeps for the stack");

impl<'a, P: Program> ValueSets<'a, P> {
    /// A solve that has asked nothing yet.
    pub fn new(told: &'a Told, program: &'a mut P) -> Self {
        Self {
            told,
            program,
            fixed: FxHashMap::default(),
            leaves: FxHashMap::default(),
        }
    }

    /// Solve the value sets of `graph`, and find where its computed jumps
    /// can go: `ValueSets(analysis, graph)` and the first half of its
    /// `jump_targets`.
    ///
    /// # Errors
    ///
    /// Wherever the Python would hold a number the twin has no room for,
    /// or would fail. The Python then does the work.
    pub fn solve(mut self, graph: &Graph) -> Result<Solved, Stop> {
        let told = self.told;
        let mut named = told.killed.iter().chain([&told.sp]);
        if told.ram == STACK || named.any(|key| key.space == STACK) {
            return Err(NO_SPACE);
        }
        let mut start = State::default();
        let entered = Rc::new(ValueSet::Stack(Stack::one(0, told.pointer)));
        start.values.insert(told.sp, entered);
        let before = engine::solve(graph, start, &mut self)?;
        let mut jumps = Vec::new();
        for node in &graph.nodes {
            for (index, op) in node.ops.iter().enumerate() {
                if op.opcode != BRANCHIND {
                    continue;
                }
                let target = input(op, 0)?;
                let at = node.label.1.checked_add(index as u64).ok_or(FAR)?;
                let found = self.at(graph, &before, (node.label.0, at), target)?;
                if let Some(ValueSet::Plain(Plain {
                    members: Some(members),
                    ..
                })) = found.as_deref()
                {
                    jumps.push((node.label.0, Rc::clone(members)));
                }
            }
        }
        Ok(Solved { before, jumps })
    }

    /// What `varnode` can hold just before the operation at `point`: `at`.
    fn at(
        &mut self,
        graph: &Graph,
        before: &[Option<State>],
        point: Point,
        varnode: &Varnode,
    ) -> Result<Option<Rc<ValueSet>>, Stop> {
        // The node the operation is in: the last one of its instruction
        // that starts at or before it.
        let within = graph
            .nodes
            .iter()
            .zip(before)
            .filter(|(node, _)| node.label.0 == point.0 && node.label.1 <= point.1)
            .max_by_key(|(node, _)| node.label);
        let Some((node, Some(state))) = within else {
            return Ok(None);
        };
        let mut state = state.clone();
        let done = usize::try_from(point.1 - node.label.1).unwrap_or(usize::MAX);
        self.run(&mut state, &node.ops[..done.min(node.ops.len())])?;
        self.value(&state, varnode)
    }
}

#[cfg(test)]
mod tests {
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::TOO_FEW;
    use crate::opcode::{CBRANCH, COPY, INT_ADD, INT_AND, INT_LESS, INT_MULT, LOAD};
    use crate::testing::{RAM, SP, Table, constant, memory, op, register, told};

    const INDEX: u64 = 0x100;
    const TARGET: u64 = 0x108;
    const FLAG: u64 = 0x200;

    type Nodes = Vec<(Point, Vec<PcodeOp>, Vec<Point>)>;

    fn solved(nodes: Nodes, table: &mut Table) -> Result<Solved, Stop> {
        let graph = Graph::new(nodes, (0x10, 0)).expect("a graph");
        ValueSets::new(&told(), table).solve(&graph)
    }

    fn jump() -> PcodeOp {
        op(BRANCHIND, None, &[register(TARGET, 8)])
    }

    /// A table of four addresses at 0x9000, each of eight bytes.
    fn table() -> Table {
        let mut table = Table::default();
        for (at, target) in [0x400, 0x410, 0x420, 0x430].into_iter().enumerate() {
            table
                .fixed
                .insert((0x9000 + 8 * at as u64, 8), Some(target));
        }
        table
    }

    /// The operations of a jump through the table: the index times eight,
    /// plus the table's address, read, and jumped to.
    fn through_the_table() -> Vec<PcodeOp> {
        let (index, target) = (register(INDEX, 8), register(TARGET, 8));
        vec![
            op(INT_MULT, Some(target), &[index, constant(8, 8)]),
            op(INT_ADD, Some(target), &[target, constant(0x9000, 8)]),
            op(LOAD, Some(target), &[constant(RAM.into(), 8), target]),
            jump(),
        ]
    }

    #[test]
    fn a_jump_through_a_table_goes_where_a_masked_index_can_reach() {
        let index = register(INDEX, 8);
        let mut ops = vec![op(INT_AND, Some(index), &[index, constant(3, 8)])];
        ops.extend(through_the_table());
        let found = solved(vec![((0x10, 0), ops, vec![])], &mut table()).expect("no stop");
        let expected: Rc<[u128]> = Rc::from([0x400, 0x410, 0x420, 0x430]);
        assert_eq!(found.jumps, [(0x10, expected)]);
        assert_eq!(found.before.len(), 1);
    }

    #[test]
    fn a_jump_through_a_table_goes_where_a_tested_index_can_reach() {
        let (index, flag) = (register(INDEX, 8), register(FLAG, 1));
        let test = vec![
            op(INT_LESS, Some(flag), &[index, constant(2, 8)]),
            op(CBRANCH, None, &[memory(0x20, 8), flag]),
        ];
        let nodes = vec![
            ((0x10, 0), test, vec![(0x20, 0), (0x30, 0)]),
            ((0x20, 0), through_the_table(), vec![]),
            ((0x30, 0), vec![], vec![]),
        ];
        let found = solved(nodes, &mut table()).expect("no stop");
        let expected: Rc<[u128]> = Rc::from([0x400, 0x410]);
        assert_eq!(found.jumps, [(0x20, expected)]);
    }

    #[test]
    fn a_jump_nothing_is_known_of_or_that_nothing_leads_to_goes_nowhere_known() {
        let unknown = solved(vec![((0x10, 0), vec![jump()], vec![])], &mut table());
        assert!(unknown.expect("no stop").jumps.is_empty());
        // Past the table's end a place is not fixed, and nothing is known.
        let index = register(INDEX, 8);
        let mut ops = vec![op(INT_AND, Some(index), &[index, constant(7, 8)])];
        ops.extend(through_the_table());
        let past = solved(vec![((0x10, 0), ops, vec![])], &mut table());
        assert!(past.expect("no stop").jumps.is_empty());
        let nodes = vec![
            ((0x10, 0), vec![], vec![]),
            ((0x20, 0), vec![set_target(0x400), jump()], vec![]),
        ];
        let found = solved(nodes, &mut table()).expect("no stop");
        assert!(found.jumps.is_empty());
        assert!(found.before[1].is_none());
        // A jump to somewhere in the stack frame is no listed target.
        let frame = op(COPY, Some(register(TARGET, 8)), &[register(SP, 8)]);
        let found = solved(vec![((0x10, 0), vec![frame, jump()], vec![])], &mut table());
        assert!(found.expect("no stop").jumps.is_empty());
    }

    fn set_target(to: u64) -> PcodeOp {
        op(COPY, Some(register(TARGET, 8)), &[constant(to, 8)])
    }

    #[test]
    fn a_jump_is_looked_at_with_the_operations_before_it_in_its_node_only() {
        // The target is set before the jump and again after it.
        let ops = vec![set_target(0x400), jump(), set_target(0x500), jump()];
        let found = solved(vec![((0x10, 0), ops, vec![])], &mut table()).expect("no stop");
        let (first, second): (Rc<[u128]>, Rc<[u128]>) = (Rc::from([0x400]), Rc::from([0x500]));
        assert_eq!(found.jumps, [(0x10, first), (0x10, second)]);
    }

    #[test]
    fn a_jump_is_looked_at_from_the_last_node_of_its_instruction_before_it() {
        // Three nodes of one instruction; the jump is the third operation
        // of the middle one, which starts at the second operation.
        let middle = vec![set_target(0x500), set_target(0x600), jump()];
        let nodes = vec![
            ((0x10, 0), vec![set_target(0x400)], vec![(0x10, 1)]),
            ((0x10, 1), middle, vec![(0x10, 9)]),
            ((0x10, 9), vec![set_target(0x700)], vec![]),
            ((0x11, 0), vec![set_target(0x800)], vec![]),
        ];
        let found = solved(nodes, &mut table()).expect("no stop");
        let expected: Rc<[u128]> = Rc::from([0x600]);
        assert_eq!(found.jumps, [(0x10, expected)]);
        // That node need not be the one the jump is in: here another
        // starts between the jump's own node and the jump.
        let nodes = vec![
            (
                (0x10, 0),
                vec![set_target(0x400), set_target(0x500), jump()],
                vec![(0x10, 1)],
            ),
            (
                (0x10, 1),
                vec![set_target(0x700), set_target(0x800)],
                vec![],
            ),
        ];
        let found = solved(nodes, &mut table()).expect("no stop");
        let expected: Rc<[u128]> = Rc::from([0x700]);
        assert_eq!(found.jumps, [(0x10, expected)]);
    }

    #[test]
    fn a_solve_starts_with_the_stack_pointer_at_nought_and_nothing_else() {
        let found = solved(vec![((0x10, 0), vec![], vec![])], &mut table()).expect("no stop");
        let state = found.before[0].as_ref().expect("the entry is reached");
        let entered = Rc::new(ValueSet::Stack(Stack::one(0, 64)));
        assert_eq!(state.values.get(&told().sp), Some(&entered));
        assert_eq!(state.values.len(), 1);
        assert!(state.versions.is_empty() && state.same.is_empty() && state.tests.is_empty());
    }

    #[test]
    fn the_twin_stops_at_a_jump_to_nowhere_and_at_a_language_it_cannot_hold() {
        let no_target = op(BRANCHIND, None, &[]);
        let stopped = solved(vec![((0x10, 0), vec![no_target], vec![])], &mut table());
        assert_eq!(stopped.err(), Some(TOO_FEW));
        let graph = Graph::new(vec![((0x10, 0), vec![], vec![])], (0x10, 0)).expect("a graph");
        let mut table = table();
        let mut odd = told();
        odd.ram = STACK;
        assert_eq!(
            ValueSets::new(&odd, &mut table).solve(&graph).err(),
            Some(NO_SPACE)
        );
        let mut odd = told();
        odd.sp.space = STACK;
        assert_eq!(
            ValueSets::new(&odd, &mut table).solve(&graph).err(),
            Some(NO_SPACE)
        );
        let mut odd = told();
        odd.killed[0].space = STACK;
        assert_eq!(
            ValueSets::new(&odd, &mut table).solve(&graph).err(),
            Some(NO_SPACE)
        );
    }
}
