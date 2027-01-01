//! The ways through a function: which block leads to which, what is only
//! reached through one, and the loops.

use ouro_ir::kinds::{Cf, Kind};
use ouro_ir::{self as ir, OpId, ValueId};
use smallvec::{SmallVec, smallvec};

use super::Unshaped;
use super::copies::copy_passed;
use super::shared::share_tests;
use crate::raise::{Raiser, Settled};
use crate::tree::Operator;

/// The most statements of a way out of the function that is written again at
/// each jump to it.
const SHORT: usize = 4;

/// The most tests that are joined to one: they come to lie one in another.
const MOST: usize = 1_000;

/// How many loops a node is in at most, all nodes taken together. The nodes of
/// loops that lie one in another grow with the square of how many those are.
const LOOPS: usize = 200;

/// What is asked where control goes one of two ways.
#[derive(Clone, PartialEq, Debug)]
pub(super) enum Test {
    /// Whether a value holds or, where it is `turned`, whether it does not.
    Truth { value: ValueId, turned: bool },
    /// Tests joined by `&&` or `||`, worked out in order until one settles
    /// it.
    Chain(Operator, Vec<Test>),
}

impl Test {
    /// How many tests it is made of.
    fn count(&self) -> usize {
        match self {
            Self::Truth { .. } => 1,
            Self::Chain(_, parts) => parts.iter().map(Self::count).sum(),
        }
    }

    fn opposite(self) -> Self {
        match self {
            Self::Truth { value, turned } => Self::Truth {
                value,
                turned: !turned,
            },
            Self::Chain(op, parts) => {
                let parts = parts.into_iter().map(Self::opposite);
                Self::Chain(op.flipped(), parts.collect())
            }
        }
    }

    fn joined(op: Operator, first: Self, second: Self) -> Self {
        let mut parts = Vec::new();
        for test in [first, second] {
            match test {
                Self::Chain(inner, held) if inner == op => parts.extend(held),
                other => parts.push(other),
            }
        }
        Self::Chain(op, parts)
    }
}

/// A way on: the values it hands to the arguments of the block it goes to,
/// and the numbers a `switch` takes it for.
#[derive(Clone, PartialEq, Debug)]
pub(super) struct Edge<'a> {
    pub to: usize,
    pub values: &'a [ValueId],
    pub numbers: Vec<i128>,
}

impl Edge<'_> {
    /// Whether two go to one place and hand it the same.
    pub(super) fn is_like(&self, other: &Self) -> bool {
        self.to == other.to && self.values == other.values
    }
}

/// A block and its ways on. With a `test` there are two: where it holds, and
/// where it does not. A `switch` has the way for every other number first.
#[derive(Debug)]
pub(super) struct Node<'a> {
    pub block: ir::BlockId,
    /// The operations of its block that are written as statements, but for how
    /// it goes on.
    pub work: &'a [OpId],
    /// How many it is with what it is handed set before it, and, on a short way
    /// out of the function, with what follows.
    size: usize,
    pub exits: SmallVec<[Edge<'a>; 2]>,
    pub test: Option<Test>,
    /// Whether it leaves the function after next to no work, what it is
    /// handed being set before that.
    pub is_short: bool,
    /// Whether its block is written elsewhere as well.
    pub is_copy: bool,
    /// What it hands to nodes further on: what takes it, and the value.
    pub hands: SmallVec<[(ValueId, ValueId); 2]>,
    /// Whether what its ways on take is set before it.
    pub hands_first: bool,
}

impl<'a> Node<'a> {
    /// A node that does this work and leads nowhere.
    fn new(block: ir::BlockId, work: &'a [OpId]) -> Self {
        Self {
            block,
            work,
            size: work.len(),
            exits: smallvec![],
            test: None,
            is_short: false,
            is_copy: false,
            hands: smallvec![],
            hands_first: false,
        }
    }

    /// Find what it is handed and its ways on. `at` says which node a block is,
    /// by the block's number.
    fn read(&mut self, raiser: &Raiser<'a>, at: &[usize]) {
        let function = raiser.function;
        let arguments = function[self.block].args().iter();
        self.size += arguments.filter(|value| function.is_read(**value)).count();
        let Some(last) = function[self.block].last() else {
            return;
        };
        let ways = function.ways(last).map(|(to, values)| Edge {
            to: at[to.index()],
            values,
            numbers: Vec::new(),
        });
        self.exits.extend(ways);
        match function[last].kind() {
            Kind::Cf(Cf::CondBranch { .. }) => {
                self.test = Some(Test::Truth {
                    value: function[last].operands()[0],
                    turned: false,
                });
            }
            Kind::Cf(Cf::Switch { .. }) => self.tell_apart(&raiser.numbers(last)),
            _ => {}
        }
    }

    /// Leave each of the ways on of a `switch` that differ once, with all the
    /// numbers it is taken for.
    fn tell_apart(&mut self, numbers: &[i128]) {
        let mut ways = std::mem::take(&mut self.exits).into_iter();
        self.exits.extend(ways.next());
        for (way, number) in ways.zip(numbers) {
            // ponytail: a look through all of them for each; by a table if
            // ever a `switch` has thousands of ways that differ.
            let known = self.exits.iter().position(|known| known.is_like(&way));
            let at = known.unwrap_or_else(|| {
                self.exits.push(way);
                self.exits.len() - 1
            });
            self.exits[at].numbers.push(*number);
        }
    }

    /// Whether it does nothing but go on.
    pub(super) const fn is_bare(&self) -> bool {
        self.size == 0
    }

    /// The test of this node in one of its own, with its ways on.
    pub(super) fn only_test(&self) -> Self {
        Self {
            exits: self.exits.clone(),
            test: self.test.clone(),
            ..Self::new(self.block, &[])
        }
    }

    /// Have it set these for nodes further on once its own work is done.
    pub(super) fn hand_first(&mut self, handed: SmallVec<[(ValueId, ValueId); 2]>) {
        self.size += handed.len();
        self.hands = handed;
    }

    /// This node once more, for one of the ways to it.
    pub(super) fn copied(&self) -> Self {
        Self {
            work: self.work,
            size: self.size,
            is_copy: true,
            hands: self.hands.clone(),
            hands_first: self.hands_first,
            ..self.only_test()
        }
    }

    /// Join to this node's test that of a block that does nothing else and is
    /// reached from here alone, where both have a way on to one place: `if
    /// (a) { if (b) x; }` is `if (a && b) x;`. A block that is handed
    /// something has that to do first.
    ///
    /// `inner` is what the way on at `side` leads to. Gives back where one
    /// way fewer leads to now.
    fn take_in(&mut self, side: usize, inner: &Self) -> Option<usize> {
        let other = self.exits[1 - side].clone();
        let shared = inner.exits.iter().position(|edge| edge.is_like(&other))?;
        // `&&` goes on where both hold, and `||` where either does.
        let rest = inner.exits[1 - shared].clone();
        let (own, test) = (self.test.as_ref()?, inner.test.clone()?);
        if own.count() + test.count() > MOST {
            return None;
        }
        let onward = if shared == side {
            test.opposite()
        } else {
            test
        };
        let joins = if side == 0 {
            Operator::Both
        } else {
            Operator::Either
        };
        self.test = Some(Test::joined(joins, self.test.take()?, onward));
        let to = other.to;
        self.exits = if side == 0 {
            smallvec![rest, other]
        } else {
            smallvec![other, rest]
        };
        Some(to)
    }
}

/// What can be reached from the first node.
struct Walk {
    /// In the order in which a walk in depth comes to it.
    preorder: Vec<usize>,
    /// In the order in which the walk is done with it.
    postorder: Vec<usize>,
}

fn walked(nodes: &[Node<'_>]) -> Walk {
    let mut preorder = Vec::with_capacity(nodes.len());
    let mut postorder = Vec::with_capacity(nodes.len());
    preorder.push(0);
    let mut is_seen = vec![false; nodes.len()];
    is_seen[0] = true;
    // A node, and how many of its ways on were looked at.
    let mut stack = vec![(0, 0)];
    while let Some((node, taken)) = stack.last_mut() {
        let Some(edge) = nodes[*node].exits.get(*taken) else {
            postorder.push(*node);
            stack.pop();
            continue;
        };
        *taken += 1;
        if !is_seen[edge.to] {
            is_seen[edge.to] = true;
            preorder.push(edge.to);
            stack.push((edge.to, 0));
        }
    }
    Walk {
        preorder,
        postorder,
    }
}

/// The blocks of a function in their order, each as a node.
fn nodes_of<'a>(raiser: &Raiser<'a>, settled: &'a Settled<'a>) -> Vec<Node<'a>> {
    let blocks = settled.blocks();
    let mut nodes: Vec<_> = blocks.map(|(block, work)| Node::new(block, work)).collect();
    let mut at = vec![0; raiser.function.block_count()];
    for (index, node) in nodes.iter().enumerate() {
        at[node.block.index()] = index;
    }
    for node in &mut nodes {
        node.read(raiser, &at);
    }
    nodes
}

/// Join the tests that share a way out, the last ones first. Says whether any
/// do.
fn join_tests(nodes: &mut [Node<'_>], postorder: &[usize]) -> bool {
    let mut entering = vec![0_u32; nodes.len()];
    for edge in postorder.iter().flat_map(|node| &nodes[*node].exits) {
        entering[edge.to] += 1;
    }
    let mut is_joined = false;
    for node in postorder {
        while let Some(shared) = join_test(nodes, *node, &entering) {
            entering[shared] -= 1;
            is_joined = true;
        }
    }
    is_joined
}

/// Join to the test of a node that of one it leads to, where there is one
/// that can be. Gives back where one way fewer leads to now.
fn join_test(nodes: &mut [Node<'_>], at: usize, entering: &[u32]) -> Option<usize> {
    nodes[at].test.as_ref()?;
    (0..2).find_map(|side| {
        let to = nodes[at].exits[side].to;
        let inner = &nodes[to];
        let only_asks = inner.test.is_some() && inner.is_bare();
        if to == at || entering[to] != 1 || !only_asks {
            return None;
        }
        let [node, inner] = nodes.get_disjoint_mut([at, to]).ok()?;
        node.take_in(side, inner)
    })
}

/// The ways through a function, with its loops and what each block alone
/// leads to. A node is known by its number: each comes before those it leads
/// to, but for the ways back of a loop, and the first is where the function
/// begins.
pub(super) struct Graph<'a> {
    pub nodes: Vec<Node<'a>>,
    /// How many ways lead to a node, those back to the start of a loop left
    /// out.
    pub entering: Vec<u32>,
    /// The nodes that are gone back to without being the one place where a
    /// loop starts: it is entered in more than one.
    pub gone_back_to: Vec<usize>,
    /// The nodes that each one is the last gate to.
    pub children: Vec<SmallVec<[usize; 4]>>,
    /// The nodes of the loop that each one starts, none where it starts none.
    pub loops: Vec<Vec<usize>>,
    /// A walk in which a node comes right before all that is only reached
    /// through it: where that begins and ends.
    walk: Vec<usize>,
    enter: Vec<usize>,
    leave: Vec<usize>,
}

impl<'a> Graph<'a> {
    pub(super) fn of(raiser: &Raiser<'a>, settled: &'a Settled<'a>) -> Result<Self, Unshaped> {
        let mut nodes = nodes_of(raiser, settled);
        let mut walk = walked(&nodes);
        // One test alone has none to be joined with.
        if nodes.iter().filter(|node| node.test.is_some()).count() > 1 {
            if share_tests(raiser, &mut nodes, &walk.postorder) {
                walk = walked(&nodes);
            }
            if join_tests(&mut nodes, &walk.postorder) {
                walk = walked(&nodes);
            }
        }
        let mut graph = Self::new(nodes, walk)?;
        graph.find_ends();
        if copy_passed(&mut graph) {
            let walk = walked(&graph.nodes);
            graph = Self::new(graph.nodes, walk)?;
        }
        Ok(graph)
    }

    fn new(mut nodes: Vec<Node<'a>>, walk: Walk) -> Result<Self, Unshaped> {
        let preorder = renumber(&mut nodes, walk);
        let before = before(&nodes);
        let children = gates(&before, &preorder);
        let count = nodes.len();
        let mut graph = Self {
            nodes,
            entering: vec![0; count],
            gone_back_to: Vec::new(),
            children,
            loops: vec![Vec::new(); count],
            walk: Vec::with_capacity(count),
            enter: vec![0; count],
            leave: vec![count; count],
        };
        graph.walk_gates();
        graph.find_loops(&before)?;
        Ok(graph)
    }

    /// Find the short ways out of the function, the last blocks first.
    fn find_ends(&mut self) {
        for at in (0..self.nodes.len()).rev() {
            let after = match &self.nodes[at].exits[..] {
                [] => 0,
                [only] if self.nodes[only.to].is_short => self.nodes[only.to].size,
                _ => continue,
            };
            let node = &mut self.nodes[at];
            node.size += after;
            node.is_short = node.size <= SHORT;
        }
    }

    fn walk_gates(&mut self) {
        let mut stack = vec![(0, false)];
        while let Some((node, is_done)) = stack.pop() {
            if is_done {
                self.leave[node] = self.walk.len();
                continue;
            }
            self.enter[node] = self.walk.len();
            self.walk.push(node);
            stack.push((node, true));
            let children = self.children[node].iter().rev();
            stack.extend(children.map(|child| (*child, false)));
        }
    }

    /// Count the ways to each node, and find what goes round.
    fn find_loops(&mut self, before: &[SmallVec<[usize; 2]>]) -> Result<(), Unshaped> {
        let turns = self.count_ways();
        let mut is_inside = vec![false; self.nodes.len()];
        let mut room = LOOPS * self.nodes.len();
        for (first, ends) in turns.into_iter().enumerate() {
            if !ends.is_empty() {
                let body = body_of(first, ends.into_vec(), before, &mut is_inside);
                room = room.checked_sub(body.len()).ok_or(Unshaped::Deep)?;
                self.loops[first] = body;
            }
        }
        Ok(())
    }

    /// Count the ways to each node but those back to the start of a loop. For
    /// each node, gives those from which one goes back to it: a loop starts
    /// there, and these end its turns.
    fn count_ways(&mut self) -> Vec<SmallVec<[usize; 2]>> {
        let mut turns = vec![SmallVec::new(); self.nodes.len()];
        let nodes = self.nodes.iter().enumerate();
        let ways = nodes.flat_map(|(at, node)| node.exits.iter().map(move |edge| (at, edge.to)));
        for (at, to) in ways {
            if to <= at && self.dominates(to, at) {
                turns[to].push(at);
                continue;
            }
            self.entering[to] += 1;
            if to <= at {
                self.gone_back_to.push(to);
            }
        }
        turns
    }

    /// Whether every way to `other` goes through `node`, which it does to
    /// itself.
    pub(super) fn dominates(&self, node: usize, other: usize) -> bool {
        (self.enter[node]..self.leave[node]).contains(&self.enter[other])
    }

    /// A node and everything only reached through it.
    pub(super) fn held(&self, node: usize) -> &[usize] {
        &self.walk[self.enter[node]..self.leave[node]]
    }

    /// A node and everything only reached through it, but for what is only
    /// reached through one of `others`.
    pub(super) fn held_without(&self, node: usize, others: &[usize]) -> Vec<usize> {
        let mut found = Vec::new();
        let mut at = self.enter[node];
        while at < self.leave[node] {
            let inner = self.walk[at];
            if others.contains(&inner) {
                at = self.leave[inner];
            } else {
                found.push(inner);
                at += 1;
            }
        }
        found
    }

    /// Whether control goes from what is only reached through a node to
    /// anything else, a short way out of the function left aside.
    pub(super) fn goes_on_past(&self, node: usize) -> bool {
        let inner = self.held(node).iter();
        inner
            .flat_map(|inner| &self.nodes[*inner].exits)
            .any(|edge| !self.dominates(node, edge.to) && !self.nodes[edge.to].is_short)
    }

    /// How many choices are made in what is only reached through a node.
    pub(super) fn weight(&self, node: usize) -> usize {
        let inner = self.held(node).iter();
        inner.filter(|at| self.nodes[**at].exits.len() > 1).count()
    }
}

/// Have only the nodes that are reached, in the order their numbers are to
/// have, and give them those. Gives back the order in which a walk in depth
/// comes to them.
fn renumber(nodes: &mut Vec<Node<'_>>, walk: Walk) -> Vec<usize> {
    let mut preorder = walk.preorder;
    let in_order = walk.postorder.iter().rev();
    if in_order.clone().copied().eq(0..nodes.len()) {
        return preorder;
    }
    let mut numbers = vec![usize::MAX; nodes.len()];
    for (number, node) in in_order.enumerate() {
        numbers[*node] = number;
    }
    for edge in nodes.iter_mut().flat_map(|node| &mut node.exits) {
        edge.to = numbers[edge.to];
    }
    for node in &mut preorder {
        *node = numbers[*node];
    }
    let reached = preorder.len();
    let others = numbers.iter_mut().filter(|number| **number == usize::MAX);
    for (number, last) in others.zip(reached..) {
        *number = last;
    }
    move_to(nodes, &mut numbers);
    nodes.truncate(reached);
    preorder
}

/// Have each of some things stand at the place that is given for it. No two
/// have the same.
fn move_to<T>(things: &mut [T], places: &mut [usize]) {
    for at in 0..places.len() {
        while places[at] != at {
            let to = places[at];
            things.swap(at, to);
            places.swap(at, to);
        }
    }
}

/// The nodes that lead to each.
pub(super) fn before(nodes: &[Node<'_>]) -> Vec<SmallVec<[usize; 2]>> {
    let mut before = vec![SmallVec::new(); nodes.len()];
    for (at, node) in nodes.iter().enumerate() {
        for edge in &node.exits {
            before[edge.to].push(at);
        }
    }
    before
}

/// The nodes of a loop: its first, and what lies between that and the ends of
/// its turns, which are `work`. `is_inside` says no for every node, and does
/// again at the end.
fn body_of(
    first: usize,
    mut work: Vec<usize>,
    before: &[SmallVec<[usize; 2]>],
    is_inside: &mut [bool],
) -> Vec<usize> {
    let mut body = vec![first];
    is_inside[first] = true;
    while let Some(node) = work.pop() {
        if !std::mem::replace(&mut is_inside[node], true) {
            body.push(node);
            work.extend_from_slice(&before[node]);
        }
    }
    for node in &body {
        is_inside[*node] = false;
    }
    body
}

/// The last gate that all ways to both of two nodes go through, by the gates
/// known so far.
fn meet(gate: &[usize], mut one: usize, mut other: usize) -> usize {
    while one != other {
        if one > other {
            one = gate[one];
        } else {
            other = gate[other];
        }
    }
    one
}

/// For each node the ones it is the last gate to, on every way to them, in
/// the order in which a walk comes to them. After Cooper, Harvey and Kennedy,
/// "A Simple, Fast Dominance Algorithm".
fn gates(before: &[SmallVec<[usize; 2]>], preorder: &[usize]) -> Vec<SmallVec<[usize; 4]>> {
    let unknown = usize::MAX;
    let mut gate = vec![unknown; before.len()];
    gate[0] = 0;
    let mut changed = true;
    while changed {
        changed = false;
        for node in 1..before.len() {
            let known = before[node].iter().filter(|at| gate[**at] != unknown);
            let new = known.copied().reduce(|one, other| meet(&gate, one, other));
            // One that leads to it always comes before it.
            let new = new.unwrap_or(0);
            changed |= gate[node] != new;
            gate[node] = new;
        }
    }
    let mut children = vec![SmallVec::new(); before.len()];
    for node in &preorder[1..] {
        children[gate[*node]].push(*node);
    }
    children
}
