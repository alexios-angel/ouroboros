//! A few statements that some ways go past and others don't, written on each
//! way that they are on.
//!
//! In `if (a) { s; if (!b) goto L; } else if (!c) goto L; r; L:` a compiler
//! wrote `r` once and jumps past it. With `r` on both ways nothing jumps any
//! more: `if (a) { s; if (b) { r; } } else if (c) { r; }`.

use super::graph::{Graph, before};

/// The most statements that copies may add for one that was there: about what
/// goes with the label and the jumps.
const MOST: usize = 3;

/// Give each way to a node that is short and gone past a copy of it. Says
/// whether there was one.
pub(super) fn copy_passed(graph: &mut Graph<'_>) -> bool {
    let is_passed = passed(graph);
    if !is_passed.contains(&true) {
        return false;
    }
    let count = graph.nodes.len();
    for at in 0..count {
        let mut exits = std::mem::take(&mut graph.nodes[at].exits);
        for edge in exits.iter_mut().filter(|edge| is_passed[edge.to]) {
            let copy = graph.nodes[edge.to].copied();
            edge.to = graph.nodes.len();
            graph.nodes.push(copy);
        }
        graph.nodes[at].exits = exits;
    }
    true
}

/// Which nodes are short and gone past, by a way that stays in their loop.
fn passed(graph: &Graph<'_>) -> Vec<bool> {
    let count = graph.nodes.len();
    let ways: Vec<_> = (0..count).map(|at| graph.short_way(at)).collect();
    if ways.iter().all(Option::is_none) {
        return vec![false; count];
    }
    let before = before(&graph.nodes);
    let (gate, around) = (gates(graph), loops_around(graph));
    let is_passed = |(at, to): (usize, &Option<usize>)| {
        to.is_some_and(|to| {
            let has_both = |first: usize| graph.loops[first].contains(&to);
            let goes_past = |other: &usize| *other != at && graph.dominates(gate[at], *other);
            before[to].iter().any(goes_past) && around[at].is_none_or(has_both)
        })
    };
    ways.iter().enumerate().map(is_passed).collect()
}

/// The last gate on every way to each node.
fn gates(graph: &Graph<'_>) -> Vec<usize> {
    let mut gate = vec![0; graph.nodes.len()];
    for (at, children) in graph.children.iter().enumerate() {
        for child in children {
            gate[*child] = at;
        }
    }
    gate
}

/// The start of the innermost loop around each node.
fn loops_around(graph: &Graph<'_>) -> Vec<Option<usize>> {
    let mut around = vec![None; graph.nodes.len()];
    // An inner one comes after those around it.
    for (first, body) in graph.loops.iter().enumerate() {
        for node in body {
            around[*node] = Some(first);
        }
    }
    around
}

impl Graph<'_> {
    /// Where a node leads that several ways come to, that does little, and that
    /// nothing goes back to or from.
    fn short_way(&self, at: usize) -> Option<usize> {
        let node = &self.nodes[at];
        let [only] = &node.exits[..] else {
            return None;
        };
        let more = (self.entering[at] as usize).checked_sub(1)?;
        let added = more * (node.work.len() + node.hands.len() + only.values.len()).max(1);
        let is_plain = only.to > at
            && self.loops[at].is_empty()
            && self.children[at].is_empty()
            && !self.gone_back_to.contains(&at)
            && !self.nodes[only.to].is_short;
        (is_plain && (1..=MOST).contains(&added)).then_some(only.to)
    }
}
