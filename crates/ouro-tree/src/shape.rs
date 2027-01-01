//! A function's blocks and branches written as statements: `if`, loops,
//! `switch`, `break`, `continue` and `return`, with no variable that says
//! which way to go on.
//!
//! The blocks are taken along the dominator tree, after Ramsey's "Beyond
//! Relooper" (ICFP 2022), read for its idea: what is reached from one place is
//! written there, and what several ways meet at, after the block all of them
//! come through. Before that, a test that a compiler wrote for each side of an
//! `if` is asked in one place again, and tests that share a way out are joined
//! as `&&` and `||` join them. A short way out of the function is written again
//! wherever a jump goes to it, and so are a few statements that other ways
//! would have to jump past.
//!
//! A jump that leaves more than one loop, or passes what comes next, is a
//! `goto`. Each goes to a statement in a block that the `goto` stands in: none
//! goes into a block. It goes on to one further down, but where a loop is
//! entered in more than one place: such a loop goes round by a `goto` back.

mod copies;
mod graph;
mod layout;
mod shared;

use ouro_ir::OpId;
use ouro_ir::kinds::Kind;
use smallvec::SmallVec;

use crate::raise::{Apart, Raiser, Settled};
use crate::tree::{Arm, BlockId, ExprId, Label, StmtKind, SwitchId};
use crate::ty::Ty;
use graph::{Edge, Graph, Node, Test};
use layout::Falls;

/// How many nodes are written each from within the one before it at most, be
/// it nested in that or what follows it. One that is calls `tree` again, and a
/// program may have 200,000.
const DEEPEST: usize = 20_000;

/// Why a function is not written as statements.
#[derive(Clone, PartialEq, Eq, Debug, thiserror::Error)]
pub enum Unshaped {
    /// There is an operation in it that is not raised.
    #[error("`{0}` is not raised")]
    Operation(String),
    /// More of its blocks follow one another than can be gone through.
    #[error("too many of its blocks lie one in another")]
    Deep,
}

impl Unshaped {
    pub(crate) fn of(kind: &Kind) -> Self {
        Self::Operation(kind.called().into_owned())
    }
}

type Done = Result<(), Unshaped>;

/// All the blocks of a function as statements. Says too whether any of them
/// sets what comes after a test before it.
pub(crate) fn statements<'a>(
    raiser: &mut Raiser<'a>,
    settled: &'a Settled<'a>,
) -> Result<(BlockId, bool), Unshaped> {
    let graph = Graph::of(raiser, settled)?;
    let count = graph.nodes.len();
    let mut starts = vec![None; count];
    for node in &graph.gone_back_to {
        // It is written before the jump to it, so it has its label from now on.
        starts[*node].get_or_insert_with(|| raiser.tree.new_label());
    }
    let mut shaper = Shaper {
        raiser,
        graph: &graph,
        is_placed: vec![false; count],
        is_reached: vec![false; count],
        is_begun: vec![false; count],
        starts,
        turns: vec![None; count],
        depth: 0,
    };
    let made = shaper.collected(|shaper| shaper.tree(0, Where::default()))?;
    Ok((made, graph.nodes.iter().any(|node| node.hands_first)))
}

/// Where control goes from the end of the statements being made, by `break`
/// and by `continue`.
#[derive(Clone, Copy, Default)]
struct Where {
    next: Option<usize>,
    stop: Option<usize>,
    again: Option<usize>,
    /// Whether every way out of the loop hands on the same. That is set after
    /// it then, and a `break` sets nothing.
    is_settled: bool,
}

struct Shaper<'g, 'a> {
    raiser: &'g mut Raiser<'a>,
    graph: &'g Graph<'a>,
    /// Nodes that are written after a loop, so that nothing within writes
    /// them as what its own ways meet at.
    is_placed: Vec<bool>,
    /// Those that control gets to by `break`, or by going on.
    is_reached: Vec<bool>,
    /// The first nodes of the loops that are being written.
    is_begun: Vec<bool>,
    /// The label of where the statements of a node begin, where one is
    /// jumped to.
    starts: Vec<Option<Label>>,
    /// The label of where the next turn begins of the loop a node starts.
    turns: Vec<Option<Label>>,
    /// How many nodes are being written now.
    depth: usize,
}

impl<'g, 'a> Shaper<'g, 'a> {
    /// The block of the statements that `make` writes.
    fn collected(&mut self, make: impl FnOnce(&mut Self) -> Done) -> Result<BlockId, Unshaped> {
        let inner = self.raiser.tree.block();
        let outer = std::mem::replace(&mut self.raiser.block, inner);
        let made = make(self);
        self.raiser.block = outer;
        made.map(|()| inner)
    }

    /// A node and everything only reached through it.
    fn tree(&mut self, node: usize, place: Where) -> Done {
        self.depth += 1;
        if self.depth > DEEPEST {
            return Err(Unshaped::Deep);
        }
        self.labelled(self.starts[node]);
        if self.graph.loops[node].is_empty() {
            self.onto(node, place, None)?;
        } else {
            self.around(node, place)?;
        }
        // A loop's way back to its start asks for no second copy of it.
        self.is_reached[node] = false;
        self.depth -= 1;
        Ok(())
    }

    /// A node's own statements and its ways on, or the one at `side` where
    /// the other is seen to, then what those meet at.
    fn onto(&mut self, at: usize, place: Where, side: Option<usize>) -> Done {
        let node = &self.graph.nodes[at];
        self.work(node.work)?;
        self.raiser.copies(node.hands.iter().copied())?;
        let meets = self.meets(at);
        if node.exits.len() > 1 && node.test.is_none() {
            return self.cases(at, &meets, place);
        }
        let next = meets.first().copied().or(place.next);
        let inner = Where { next, ..place };
        if let (Some(test), None) = (&node.test, side) {
            self.fork(test, &node.exits, inner)?;
        } else if let Some(edge) = node.exits.get(side.unwrap_or(0)) {
            self.follow(edge, inner)?;
        }
        self.chain(&meets, place)
    }

    /// The statements of a block, but for how it goes on.
    fn work(&mut self, ops: &[OpId]) -> Done {
        ops.iter().try_for_each(|op| self.raiser.statement(*op))
    }

    /// The nodes that several ways through a node lead to, in order. A short
    /// way out of the function is one where nothing goes on past the node, as
    /// a loop does from its start, and comes last.
    fn meets(&self, at: usize) -> Vec<usize> {
        let graph = self.graph;
        let is_short = |node: &usize| graph.nodes[*node].is_short;
        let children = graph.children[at].iter().copied();
        let mut found: Vec<_> = children
            .filter(|child| graph.entering[*child] > 1 && !self.is_placed[*child])
            .collect();
        let goes_on = || !graph.loops[at].is_empty() || graph.goes_on_past(at);
        if found.iter().any(is_short) && goes_on() {
            found.retain(|child| !is_short(child));
        }
        found.sort_unstable_by_key(|child| (is_short(child), *child));
        found
    }

    /// Nodes one after another, each going on to the next.
    fn chain(&mut self, nodes: &[usize], place: Where) -> Done {
        for (index, node) in nodes.iter().enumerate() {
            if self.is_reached[*node] {
                let next = nodes.get(index + 1).copied().or(place.next);
                self.tree(*node, Where { next, ..place })?;
            }
        }
        Ok(())
    }

    /// The jump an edge is, or what it leads to where nothing else does.
    fn follow(&mut self, edge: &Edge<'a>, place: Where) -> Done {
        let to = edge.to;
        let (is_next, is_stop) = (place.next == Some(to), place.stop == Some(to));
        let is_shared = self.graph.entering[to] > 1;
        if self.graph.nodes[to].is_short && is_shared && !is_next && !is_stop {
            return self.again(edge);
        }
        if self.graph.nodes[to].is_copy {
            return self.copy(edge, place);
        }
        if !(place.is_settled && is_stop) {
            self.hand_on(edge)?;
        }
        if is_next {
        } else if is_stop {
            self.raiser.emit(StmtKind::Break);
        } else if place.again == Some(to) {
            self.raiser.emit(StmtKind::Continue);
        } else if self.is_begun[to] || self.graph.entering[to] > 1 {
            self.leap(to);
        } else {
            return self.tree(to, place);
        }
        self.is_reached[to] = true;
        Ok(())
    }

    /// A `goto` to where a node is written after this or, given the first
    /// node of a loop that has begun, to the end of that loop's statements,
    /// from where its next turn begins.
    fn leap(&mut self, to: usize) {
        let labels = if self.is_begun[to] {
            &mut self.turns
        } else {
            &mut self.starts
        };
        let label = *labels[to].get_or_insert_with(|| self.raiser.tree.new_label());
        self.raiser.emit(StmtKind::Goto(label));
    }

    /// The label of where the statements before this jump to, if any do.
    fn labelled(&mut self, label: Option<Label>) {
        if let Some(label) = label {
            self.raiser.emit(StmtKind::Label(label));
        }
    }

    fn hand_on(&mut self, edge: &Edge<'a>) -> Done {
        let block = self.graph.nodes[edge.to].block;
        let taking = self.raiser.function[block].args().iter().copied();
        self.raiser.copies(taking.zip(edge.values.iter().copied()))
    }

    /// Have what an edge leads to get variables of its own, but for what was set
    /// for it before.
    fn set_apart(&mut self, edge: &Edge<'a>) -> Apart {
        let block = self.graph.nodes[edge.to].block;
        let taking = self.raiser.function[block].args();
        let is_set = edge.values.len() < taking.len();
        self.raiser
            .set_apart(block, if is_set { &[] } else { taking })
    }

    /// A short way out of the function, written with variables of its own.
    fn again(&mut self, edge: &Edge<'a>) -> Done {
        let node = &self.graph.nodes[edge.to];
        let kept = self.set_apart(edge);
        self.hand_on(edge)?;
        self.work(node.work)?;
        if let [onward] = &node.exits[..] {
            self.again(onward)?;
        }
        self.raiser.put_back(kept);
        Ok(())
    }

    /// A node whose block is written elsewhere as well, with variables of its
    /// own.
    fn copy(&mut self, edge: &Edge<'a>, place: Where) -> Done {
        let kept = self.set_apart(edge);
        self.hand_on(edge)?;
        self.tree(edge.to, place)?;
        self.raiser.put_back(kept);
        Ok(())
    }

    fn fork(&mut self, test: &Test, exits: &[Edge<'a>], place: Where) -> Done {
        let then = self.collected(|shaper| shaper.follow(&exits[0], place))?;
        let other = self.collected(|shaper| shaper.follow(&exits[1], place))?;
        let asked = match test {
            Test::Truth {
                value,
                turned: false,
            } => Some(*value),
            _ => None,
        };
        let test = |raiser: &mut Raiser<'_>, negate| tested(raiser, test, negate);
        self.raiser.either(test, asked, then, other)
    }

    // Loops.

    /// A loop, left to the first of what comes after it by `break`, or by its
    /// test where it begins with one that sets nothing as it leaves.
    fn around(&mut self, head: usize, place: Where) -> Done {
        let graph = self.graph;
        let node = &graph.nodes[head];
        let after = layout::after_loop(graph, head, &self.is_placed, place.next);
        for node in &after {
            self.is_placed[*node] = true;
        }
        let stop = after.first().copied().or(place.next);
        let left = self.way_out(head, &after, stop);
        // Which way goes on with the loop, where its test leaves it.
        let mut side = None;
        if let Some(left) = left
            && node.test.is_some()
            && node.work.is_empty()
            && node.exits.iter().any(|edge| edge.is_like(left))
        {
            side = node.exits.iter().position(|edge| !edge.is_like(left));
            self.is_reached[left.to] = true;
        }
        let inner = Where {
            next: Some(head),
            stop,
            again: Some(head),
            is_settled: left.is_some(),
        };
        let body = self.collected(|shaper| shaper.turn(head, inner, side))?;
        let test = match (&node.test, side) {
            (Some(test), Some(side)) => tested(self.raiser, test, side == 1)?,
            _ => self.raiser.tree.number(1, Ty::INT),
        };
        self.raiser.emit(StmtKind::While(test, body));
        if let Some(left) = left
            && (side.is_some() || self.raiser.tree.is_left(body))
        {
            self.hand_on(left)?;
        }
        self.chain(&after, place)
    }

    /// The way out of a loop to `stop`, where all that lead there hand on the
    /// same and that can be told after the loop. What a copied block works out
    /// is in variables that only the copy has.
    fn way_out(&self, head: usize, after: &[usize], stop: Option<usize>) -> Option<&'g Edge<'a>> {
        let graph = self.graph;
        let inside = graph.held_without(head, after);
        let nodes = inside.iter().map(|node| &graph.nodes[*node]);
        let edges = nodes.flat_map(|node| node.exits.iter().map(move |edge| (node, edge)));
        let mut out = edges.filter(|(_, edge)| Some(edge.to) == stop);
        let (_, first) = out.clone().next()?;
        let is_told = |node: &Node<'a>, edge: &Edge<'a>| {
            let mut values = edge.values.iter();
            !node.is_copy || !values.any(|value| self.raiser.is_of(*value, node.block))
        };
        out.all(|(node, edge)| edge.is_like(first) && is_told(node, edge))
            .then_some(first)
    }

    /// The statements of a loop.
    fn turn(&mut self, head: usize, place: Where, side: Option<usize>) -> Done {
        self.is_begun[head] = true;
        self.onto(head, place, side)?;
        self.labelled(self.turns[head]);
        self.is_begun[head] = false;
        Ok(())
    }

    // A choice of several.

    /// A `switch`, with as much as can be written after it.
    fn cases(&mut self, at: usize, meets: &[usize], place: Where) -> Done {
        let graph = self.graph;
        let node = &graph.nodes[at];
        let known = [place.next, place.again];
        let (after, falls) = layout::after_switch(graph, at, meets, &self.is_placed, known);
        let inner = Where {
            next: None,
            stop: after.first().copied().or(place.next),
            again: place.again,
            is_settled: false,
        };
        for edge in &node.exits {
            if falls.is_entered(edge.to) {
                // The case before it hands it values of its own.
                self.hand_on(edge)?;
            }
        }
        if let Some(last) = self.raiser.function[node.block].last() {
            let by = self.raiser.choice(last)?;
            let ways = self.arms(&falls.in_order(&node.exits), &falls, inner)?;
            self.raiser.emit(StmtKind::Switch(by, ways));
        }
        self.chain(&after, place)
    }

    /// The ways on of a `switch`, the last of which is taken for every number
    /// that the others have not.
    fn arms(
        &mut self,
        ways: &[&Edge<'a>],
        falls: &Falls,
        place: Where,
    ) -> Result<SwitchId, Unshaped> {
        let mut arms = Vec::with_capacity(ways.len());
        for edge in ways {
            let body = self.case(edge, falls, place)?;
            let is_last = arms.len() + 1 == ways.len();
            let goes_on = falls.onto(edge.to).is_some() || self.raiser.tree.goes_away(body, None);
            if !is_last && !goes_on {
                let stop = self.raiser.tree.stmt(StmtKind::Break);
                self.raiser.tree[body].push(stop);
            }
            let numbers = SmallVec::from_slice(&edge.numbers);
            arms.push(Arm { numbers, body });
        }
        let default = arms.pop().map(|arm| arm.body);
        let default = default.unwrap_or_else(|| self.raiser.tree.block());
        Ok(self.raiser.tree.switch(arms, default))
    }

    /// What is done where a `switch` takes an edge. A case that another goes
    /// on into begins where that does, with what it is handed set before.
    fn case(&mut self, edge: &Edge<'a>, falls: &Falls, place: Where) -> Result<BlockId, Unshaped> {
        let next = falls.onto(edge.to).or(place.stop);
        let place = Where { next, ..place };
        self.collected(|shaper| {
            if falls.is_entered(edge.to) {
                shaper.tree(edge.to, place)
            } else {
                shaper.follow(edge, place)
            }
        })
    }
}

/// A test as a truth, the other way round when `negate` is set.
fn tested(raiser: &mut Raiser<'_>, test: &Test, negate: bool) -> Result<ExprId, Unshaped> {
    let (op, parts) = match test {
        Test::Truth { value, turned } => return raiser.condition(*value, *turned != negate),
        Test::Chain(op, parts) if negate => (op.flipped(), parts),
        Test::Chain(op, parts) => (*op, parts),
    };
    let mut made = tested(raiser, &parts[0], negate)?;
    for part in &parts[1..] {
        let part = tested(raiser, part, negate)?;
        made = raiser.tree.binary(op, made, part, Ty::BOOL);
    }
    Ok(made)
}
