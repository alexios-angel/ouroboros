//! Tests that a compiler wrote twice, asked in one place again.
//!
//! After `if (a) { s; } if (b) { r; }` a compiler often has each side of the
//! first `if` ask for `b` by itself, which saves a jump. Read back as it is,
//! that gives `if (a) { s; if (b) goto L1; goto L2; } if (!b) goto L2; L1: r;
//! L2:`. Where two blocks end with the same test, and go on to the same from
//! there, both go on to one test instead.

use ouro_ir::ValueId;
use rustc_hash::FxHashMap;
use smallvec::{SmallVec, smallvec};

use super::graph::{Edge, Node, Test};
use crate::raise::Raiser;

/// Have blocks that end with the same test go on to one place that asks it.
/// `postorder` has each node after those that it leads to, but for the ways
/// back of a loop. Says whether anything changed.
pub(super) fn share_tests<'a>(
    raiser: &Raiser<'a>,
    nodes: &mut Vec<Node<'a>>,
    postorder: &[usize],
) -> bool {
    let count = nodes.len();
    let mut shared = Shared {
        raiser,
        nodes,
        rank: vec![0; count],
        entering: vec![0; count],
        asking: FxHashMap::default(),
        is_changed: false,
    };
    shared.count(postorder);
    for node in postorder {
        shared.see(*node);
    }
    shared.is_changed
}

struct Shared<'n, 'a> {
    raiser: &'n Raiser<'a>,
    nodes: &'n mut Vec<Node<'a>>,
    /// The place of each node in that order.
    rank: Vec<usize>,
    /// How many ways lead to each.
    entering: Vec<u32>,
    /// The nodes with a test that were seen, by the two that they lead to.
    asking: FxHashMap<[usize; 2], SmallVec<[usize; 2]>>,
    is_changed: bool,
}

impl<'a> Shared<'_, 'a> {
    fn count(&mut self, postorder: &[usize]) {
        for (rank, node) in postorder.iter().enumerate() {
            self.rank[*node] = rank;
            for edge in &self.nodes[*node].exits {
                self.entering[edge.to] += 1;
            }
        }
    }

    /// Have a node go on to a test that was seen before, if it ends with the
    /// same.
    fn see(&mut self, at: usize) {
        let Some(ways) = self.ways(at) else {
            return;
        };
        let mut known = self.asking.get(&ways).into_iter().flatten().copied();
        let same = known.find(|other| self.is_same(at, *other));
        let Some(same) = same else {
            self.asking.entry(ways).or_default().push(at);
            return;
        };
        let place = self.place_for(at, same);
        for node in [at, same].into_iter().filter(|node| *node != place) {
            self.lead(node, place);
        }
        let known = self.asking.entry(ways).or_default();
        known.retain(|node| *node != same);
        known.push(place);
        self.is_changed = true;
    }

    /// Where a way on leads, past a node that only hands something on.
    fn past(&self, edge: &Edge<'a>) -> (usize, &'a [ValueId]) {
        let next = &self.nodes[edge.to];
        match &next.exits[..] {
            [only] if next.is_bare() => (only.to, only.values),
            _ => (edge.to, edge.values),
        }
    }

    /// The two nodes that one with a test leads to, the lower one first. None
    /// where another test can't lead there too, and where one is gone back to:
    /// a loop is to start where it did.
    fn ways(&self, at: usize) -> Option<[usize; 2]> {
        let node = &self.nodes[at];
        node.test.as_ref()?;
        let mut ways = [0, 1].map(|side| self.past(&node.exits[side]).0);
        let is_met = |to: &usize| self.entering[*to] > 1 && self.rank[*to] < self.rank[at];
        ways.sort_unstable();
        ways.iter().all(is_met).then_some(ways)
    }

    /// Where a test that two nodes end with is asked from now on: in one of
    /// them, if that does nothing else, or in a node of its own.
    fn place_for(&mut self, one: usize, other: usize) -> usize {
        let bare = [other, one]
            .into_iter()
            .find(|at| self.nodes[*at].is_bare());
        bare.unwrap_or_else(|| {
            let made = self.nodes[other].only_test();
            self.nodes.push(made);
            self.rank.push(self.rank[other]);
            self.entering.push(0);
            self.nodes.len() - 1
        })
    }

    /// Have a node go on to the place where its test is asked.
    fn lead(&mut self, node: usize, place: usize) {
        let node = &mut self.nodes[node];
        node.test = None;
        node.exits = smallvec![Edge {
            to: place,
            values: &[],
            numbers: smallvec![],
        }];
        self.entering[place] += 1;
    }

    /// Whether two nodes end with the same test, and lead to the same with the
    /// same values.
    fn is_same(&self, one: usize, other: usize) -> bool {
        let [one, other] = [one, other].map(|at| &self.nodes[at]);
        let is_alike = self.is_turned(one, other).map(|is_turned| {
            let mut sides = [0, 1].into_iter();
            sides.all(|side| {
                self.leads_alike(
                    &one.exits[side],
                    &other.exits[side ^ usize::from(is_turned)],
                )
            })
        });
        is_alike == Some(true)
    }

    /// Whether one node asks just what the other does not. None where they ask
    /// different things.
    fn is_turned(&self, one: &Node<'a>, other: &Node<'a>) -> Option<bool> {
        match (&one.test, &other.test) {
            (
                Some(Test::Truth { value, turned }),
                Some(Test::Truth {
                    value: second,
                    turned: is_second,
                }),
            ) => {
                let is_same = self.raiser.asks_same(*value, *second)?;
                Some(is_same == (turned != is_second))
            }
            _ => None,
        }
    }

    fn leads_alike(&self, one: &Edge<'a>, other: &Edge<'a>) -> bool {
        let [(one, first), (other, second)] = [one, other].map(|edge| self.past(edge));
        let mut values = first.iter().zip(second);
        one == other && values.all(|(one, other)| self.raiser.is_same(*one, *other))
    }
}
