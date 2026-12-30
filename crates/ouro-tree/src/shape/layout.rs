//! What is written after a loop or a `switch`, and which case goes on into
//! which: what leaves the fewest jumps to elsewhere.

use std::cmp::Reverse;

use rustc_hash::FxHashMap;

use super::graph::{Edge, Graph};

/// Where a jump goes: to where a part begins, or to a node that is in none.
#[derive(Clone, Copy)]
enum Goal {
    Part(usize),
    Elsewhere(usize),
}

impl Goal {
    const fn part(&self) -> Option<usize> {
        match self {
            Self::Part(part) => Some(*part),
            Self::Elsewhere(_) => None,
        }
    }
}

/// A loop or a `switch`, and the parts of the function around it: each is a
/// node with all that is only reached through it.
struct Parts<'g, 'a> {
    graph: &'g Graph<'a>,
    /// The node each part begins with.
    firsts: Vec<usize>,
    /// The jumps that leave the loop or the `switch`. A short way out of the
    /// function is left aside.
    from_middle: Vec<Goal>,
    /// The jumps that leave each part, but for those back to the middle.
    from_part: Vec<Vec<Goal>>,
}

impl<'g, 'a> Parts<'g, 'a> {
    /// `middle` are the nodes the parts lie around.
    fn new(graph: &'g Graph<'a>, middle: &[usize], firsts: Vec<usize>) -> Self {
        let part_of: FxHashMap<_, _> = firsts.iter().copied().zip(0..).collect();
        let mut is_middle = vec![false; graph.nodes.len()];
        for node in middle {
            is_middle[*node] = true;
        }
        let leaving = |nodes: &[usize], first: Option<usize>| {
            let edges = nodes.iter().flat_map(|node| &graph.nodes[*node].exits);
            edges
                .map(|edge| edge.to)
                .filter(|to| !is_middle[*to] && !graph.nodes[*to].is_short)
                .filter(|to| first.is_none_or(|first| !graph.dominates(first, *to)))
                .map(|to| {
                    part_of
                        .get(&to)
                        .map_or(Goal::Elsewhere(to), |at| Goal::Part(*at))
                })
                .collect()
        };
        let from_middle = leaving(middle, None);
        let from_part = firsts
            .iter()
            .map(|first| leaving(graph.held(*first), Some(*first)))
            .collect();
        Self {
            graph,
            firsts,
            from_middle,
            from_part,
        }
    }

    fn is_short(&self, part: usize) -> bool {
        self.graph.nodes[self.firsts[part]].is_short
    }

    /// The first of some parts, which are in order, and those that control
    /// comes to from it.
    fn onward(&self, parts: impl Iterator<Item = usize>) -> Vec<usize> {
        let mut found = Vec::new();
        let mut is_reached = vec![false; self.firsts.len()];
        for part in parts {
            if !found.is_empty() && !is_reached[part] && !self.is_short(part) {
                continue;
            }
            found.push(part);
            for to in self.from_part[part].iter().filter_map(Goal::part) {
                is_reached[to] = true;
            }
        }
        found
    }

    /// For each part, that part and those after it that control comes to from
    /// it.
    fn lines(&self) -> Vec<Vec<usize>> {
        let count = self.firsts.len();
        let line = |first: usize| {
            let later = (first + 1..count).filter(|part| !self.is_short(*part));
            self.onward(std::iter::once(first).chain(later))
        };
        (0..count).map(line).collect()
    }

    /// The least for the part that is best written after the loop starting
    /// with `head`, where several leave as few jumps: where ways meet, then
    /// where the most follows, then where the loop's first test leads.
    fn rank(&self, part: usize, head: usize) -> (bool, Reverse<usize>, bool) {
        let node = self.firsts[part];
        let is_alone = self.graph.entering[node] < 2 || self.is_short(part);
        let mut exits = self.graph.nodes[head].exits.iter();
        let is_own = exits.any(|edge| edge.to == node);
        (is_alone, Reverse(self.graph.weight(node)), !is_own)
    }

    /// How many jumps go from what is not written after the middle to
    /// anything else but `known`. None where what is written after it leads
    /// back to what is not: no jump goes into a block.
    fn leaps(&self, after: &[usize], known: [Option<usize>; 2]) -> Option<usize> {
        let mut is_after = vec![false; self.firsts.len()];
        for part in after {
            is_after[*part] = true;
        }
        let onward = after.iter().flat_map(|part| &self.from_part[*part]);
        if onward.filter_map(Goal::part).any(|to| !is_after[to]) {
            return None;
        }
        let parts = self.from_part.iter().zip(&is_after);
        let within = parts.filter(|(_, is_after)| !**is_after);
        let jumps = within.flat_map(|(goals, _)| goals).chain(&self.from_middle);
        let is_leap = |goal: &&Goal| match goal {
            Goal::Part(part) => is_after[*part] && !known.contains(&Some(self.firsts[*part])),
            Goal::Elsewhere(node) => !known.contains(&Some(*node)),
        };
        Some(jumps.filter(is_leap).count())
    }

    fn nodes(&self, parts: &[usize]) -> Vec<usize> {
        parts.iter().map(|part| self.firsts[*part]).collect()
    }
}

/// What is written after the loop that starts with `head`, of what only it
/// leads to: what leaves the fewest jumps to elsewhere, which is where its
/// ways out meet, or else the way out with the most to follow. What that
/// leads to of the others follows it. Every other way out is written where it
/// leaves. `next` is what comes after all of it.
pub(super) fn after_loop(
    graph: &Graph<'_>,
    head: usize,
    is_placed: &[bool],
    next: Option<usize>,
) -> Vec<usize> {
    let body = &graph.loops[head];
    let children = body.iter().flat_map(|node| &graph.children[*node]);
    let mut left: Vec<_> = children.copied().filter(|node| !is_placed[*node]).collect();
    left.retain(|node| !body.contains(node));
    left.sort_unstable();
    if left.is_empty() {
        return left;
    }
    let parts = Parts::new(graph, body, left);
    let mut found = parts.lines();
    found.sort_by_key(|after| parts.rank(after[0], head));
    found.push(Vec::new());
    let counted = found.iter().filter_map(|after| {
        let known = after.first().map(|part| parts.firsts[*part]).or(next);
        Some((parts.leaps(after, [known, None])?, after))
    });
    let best = counted.min_by_key(|(leaps, _)| *leaps);
    best.map_or_else(Vec::new, |(_, after)| parts.nodes(after))
}

/// Which case of a `switch` goes on into which, by where each begins.
#[derive(Default)]
pub(super) struct Falls(Vec<(usize, usize)>);

impl Falls {
    /// The case that the one at `from` goes on into.
    pub(super) fn onto(&self, from: usize) -> Option<usize> {
        let found = self.0.iter().find(|(case, _)| *case == from);
        found.map(|(_, to)| *to)
    }

    /// Whether another case goes on into the one at `to`.
    pub(super) fn is_entered(&self, to: usize) -> bool {
        self.0.iter().any(|(_, case)| *case == to)
    }

    /// The ways on of a `switch`, each that goes on into another right before
    /// that one, and the way for every other number last.
    pub(super) fn in_order<'e, 'a>(&self, ways: &'e [Edge<'a>]) -> Vec<&'e Edge<'a>> {
        let Some((default, cases)) = ways.split_first() else {
            return Vec::new();
        };
        let begins = |edge: &&Edge<'_>| !self.is_entered(edge.to);
        let (mut found, mut last) = (Vec::with_capacity(ways.len()), Vec::new());
        for first in cases.iter().chain([default]).filter(begins) {
            let mut line = vec![first];
            let mut at = first.to;
            while let Some(to) = self.onto(at) {
                line.extend(ways.iter().rfind(|edge| edge.to == to));
                at = to;
            }
            let is_default = line.last().is_some_and(|edge| std::ptr::eq(*edge, default));
            if is_default { &mut last } else { &mut found }.extend(line);
        }
        found.extend(last);
        found
    }
}

/// What is written after the `switch` at a node, and which case goes on into
/// which. All that several cases lead to, which is `meets`, can always be
/// written after it. `known` is where control gets to from its end and by
/// `continue`.
pub(super) fn after_switch(
    graph: &Graph<'_>,
    node: usize,
    meets: &[usize],
    is_placed: &[bool],
    known: [Option<usize>; 2],
) -> (Vec<usize>, Falls) {
    let children = graph.children[node].iter().copied();
    let own = children.filter(|child| !is_placed[*child]).collect();
    let parts = Parts::new(graph, &[node], own);
    let part_of = |node: &usize| parts.firsts.iter().position(|first| first == node);
    let meets: Vec<_> = meets.iter().filter_map(part_of).collect();
    let leaps = |after: &[usize]| {
        let next = after.first().map(|part| parts.firsts[*part]).or(known[0]);
        parts.leaps(after, [next, known[1]])
    };
    let tried = (0..=meets.len()).filter_map(|start| {
        let after = parts.onward(meets[start..].iter().copied());
        let falls = falls(&parts, &graph.nodes[node].exits, &after)?;
        Some((leaps(&after)?, after, falls))
    });
    match tried.min_by_key(|tried| tried.0) {
        Some((count, after, falls)) if leaps(&meets).is_none_or(|most| count <= most) => {
            (parts.nodes(&after), falls)
        }
        _ => (parts.nodes(&meets), Falls::default()),
    }
}

/// Which case goes on into which, with all but `after` written in the
/// `switch`. None where a jump from one to another needs more than that, as
/// one back to an earlier case does.
fn falls(parts: &Parts<'_, '_>, ways: &[Edge<'_>], after: &[usize]) -> Option<Falls> {
    let mut is_within = vec![true; parts.firsts.len()];
    for part in after {
        is_within[*part] = false;
    }
    let mut is_start = vec![false; parts.firsts.len()];
    let mut starts = Vec::new();
    for edge in ways {
        let part = parts.firsts.iter().position(|first| *first == edge.to);
        let Some(part) = part.filter(|part| is_within[*part] && !parts.is_short(*part)) else {
            continue;
        };
        if std::mem::replace(&mut is_start[part], true) {
            return None;
        }
        starts.push(part);
    }
    let default = ways.first()?.to;
    let mut found = Falls::default();
    for part in starts {
        let onward = parts.from_part[part].iter().filter_map(Goal::part);
        let mut onward: Vec<_> = onward.filter(|to| is_within[*to]).collect();
        onward.sort_unstable();
        onward.dedup();
        let (from, to) = match onward[..] {
            [] => continue,
            [to] if is_start[to] && parts.firsts[to] > parts.firsts[part] => {
                (parts.firsts[part], parts.firsts[to])
            }
            _ => return None,
        };
        if from == default || found.is_entered(to) {
            return None;
        }
        found.0.push((from, to));
    }
    Some(found)
}
