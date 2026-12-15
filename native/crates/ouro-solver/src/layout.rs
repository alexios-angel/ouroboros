//! A question laid out: the nodes its conditions stand on, in the order they
//! are to be worked out.
//!
//! The order is that of `post_order` in `expr.py`, which every layer of the
//! Python follows: a node after its operands, the last operand first, and a
//! node met under an earlier condition not again under a later one.

use crate::Refused;
use crate::ops::Op;
use crate::store::Store;
use crate::words::WORD;

/// The question now asked about.
#[derive(Default)]
pub(crate) struct Layout {
    /// Whether the rest describes `roots` and `named`. The layers of one
    /// question each ask for the same two, and it is laid out once.
    laid: bool,
    /// The conditions, by their places in the store.
    roots: Vec<u32>,
    /// The unknowns under the conditions, in the order Python names them.
    /// Their values come and go in this order.
    named: Vec<u32>,
    /// Every node under the conditions, each after its operands.
    order: Vec<u32>,
    /// For each condition, where in `order` the nodes under it end.
    ends: Vec<u32>,
    /// Some node is wider than the words the cheap layers work on.
    wide: bool,

    /// Which laying out this is. A node holds the number of the one that last
    /// met it, so nothing has to be cleared between questions.
    round: u32,
    /// By node: the round that last met it under a condition.
    met: Vec<u32>,
    /// By node: the round that last named it, and its place among the names.
    asked: Vec<u32>,
    place: Vec<u32>,
    /// The walk's own stack: a node, and whether its operands are done.
    stack: Vec<(u32, bool)>,
}

impl Layout {
    /// Lay out the question whose conditions are at `roots` and whose unknowns
    /// are at `named`.
    pub(crate) fn lay_out(
        &mut self,
        store: &Store,
        roots: &[u32],
        named: &[u32],
    ) -> Result<(), Refused> {
        if self.laid && self.roots == roots && self.named == named {
            return Ok(());
        }
        self.laid = false;
        let count = store.len();
        let in_store = |at: &u32| (*at as usize) < count;
        if !roots.iter().all(in_store)
            || !named
                .iter()
                .all(|at| in_store(at) && store.ops[*at as usize] == Op::Var)
        {
            return Err(Refused);
        }
        self.next_round(count);
        for (place, &at) in named.iter().enumerate() {
            self.asked[at as usize] = self.round;
            self.place[at as usize] = place as u32;
        }
        self.order.clear();
        self.ends.clear();
        self.wide = false;
        for &root in roots {
            self.walk(store, root)?;
            self.ends.push(self.order.len() as u32);
        }
        self.roots.clear();
        self.roots.extend_from_slice(roots);
        self.named.clear();
        self.named.extend_from_slice(named);
        self.laid = true;
        Ok(())
    }

    /// Begin a round over a store of `count` nodes.
    fn next_round(&mut self, count: usize) {
        if self.met.len() < count {
            self.met.resize(count, 0);
            self.asked.resize(count, 0);
            self.place.resize(count, 0);
        }
        if self.round == u32::MAX {
            // The numbers have run out: forget every round and count again.
            self.met.fill(0);
            self.asked.fill(0);
            self.round = 0;
        }
        self.round += 1;
    }

    /// Add to `order` every node under `root` that this round has not met.
    fn walk(&mut self, store: &Store, root: u32) -> Result<(), Refused> {
        self.stack.clear();
        self.stack.push((root, false));
        while let Some((at, operands_done)) = self.stack.pop() {
            let node = at as usize;
            if operands_done {
                // An unknown the Python did not name has a twin of the same name: its question.
                if store.ops[node] == Op::Var && self.asked[node] != self.round {
                    return Err(Refused);
                }
                self.wide |= store.width(node) > WORD;
                self.order.push(at);
            } else if self.met[node] != self.round {
                self.met[node] = self.round;
                self.stack.push((at, true));
                // Pushed first, popped last: the last operand is walked first.
                let operands = store.args[node]
                    .iter()
                    .filter_map(|&arg| u32::try_from(arg).ok());
                self.stack.extend(operands.map(|arg| (arg, false)));
            }
        }
        Ok(())
    }

    /// Each condition's place, with the nodes first met under it, in the order
    /// they are to be worked out. A condition is whole once its nodes are done.
    pub(crate) fn conditions(&self) -> impl Iterator<Item = (usize, &[u32])> {
        let order = &self.order;
        let mut from = 0;
        self.roots.iter().zip(&self.ends).map(move |(&root, &end)| {
            let nodes = &order[from..end as usize];
            from = end as usize;
            (root as usize, nodes)
        })
    }

    /// The unknowns, in the order their values come and go.
    pub(crate) fn named(&self) -> &[u32] {
        &self.named
    }

    /// Where the unknown at `node` is among the names.
    pub(crate) fn place(&self, node: usize) -> usize {
        self.place[node] as usize
    }

    /// Whether `node` lies under some condition of this question.
    pub(crate) fn reaches(&self, node: usize) -> bool {
        self.met[node] == self.round
    }

    /// Whether some node is wider than the cheap layers' words.
    pub(crate) fn wide(&self) -> bool {
        self.wide
    }
}

#[cfg(test)]
mod tests {
    use super::Layout;
    use crate::Refused;
    use crate::ops::Op;
    use crate::store::Store;
    use crate::testing::Nodes;

    /// Places 0 to 5: x, y, x + y, seven, (x + y) == seven, y == seven.
    fn store() -> Store {
        let mut nodes = Nodes::default();
        let (x, y) = (nodes.var(8), nodes.var(8));
        let sum = nodes.op(Op::Add, 8, &[x, y]);
        let seven = nodes.constant(8, 7);
        nodes.eq(sum, seven);
        nodes.eq(y, seven);
        nodes.store()
    }

    fn conditions(layout: &Layout) -> Vec<(usize, Vec<u32>)> {
        layout
            .conditions()
            .map(|(root, nodes)| (root, nodes.to_vec()))
            .collect()
    }

    #[test]
    fn a_node_comes_after_its_operands_the_last_operand_first() {
        let mut layout = Layout::default();
        assert_eq!(layout.lay_out(&store(), &[4], &[0, 1]), Ok(()));
        assert_eq!(conditions(&layout), [(4, vec![3, 1, 0, 2, 4])]);
    }

    #[test]
    fn a_node_met_under_one_condition_is_not_met_again_under_the_next() {
        let mut layout = Layout::default();
        assert_eq!(layout.lay_out(&store(), &[5, 4], &[0, 1]), Ok(()));
        assert_eq!(
            conditions(&layout),
            [(5, vec![3, 1, 5]), (4, vec![0, 2, 4])]
        );
    }

    #[test]
    fn an_unknown_knows_its_place_among_the_names_and_whether_it_is_reached() {
        let mut layout = Layout::default();
        layout.lay_out(&store(), &[5], &[1, 0]).unwrap();
        assert_eq!((layout.place(1), layout.place(0)), (0, 1));
        assert!(layout.reaches(1));
        assert!(!layout.reaches(0), "x is named, and under no condition");
        assert_eq!(layout.named(), [1, 0]);
    }

    #[test]
    fn a_question_is_refused_when_it_is_not_what_the_layers_expect() {
        let store = store();
        let mut layout = Layout::default();
        let mut asked = |roots: &[u32], named: &[u32]| layout.lay_out(&store, roots, named);
        assert_eq!(
            asked(&[6], &[0, 1]),
            Err(Refused),
            "a condition that is not kept"
        );
        assert_eq!(
            asked(&[4], &[0, 6]),
            Err(Refused),
            "a name that is not kept"
        );
        assert_eq!(
            asked(&[4], &[0, 2]),
            Err(Refused),
            "a name that is no unknown"
        );
        assert_eq!(
            asked(&[4], &[0]),
            Err(Refused),
            "an unknown that is not named"
        );
        assert_eq!(
            asked(&[4], &[0, 1]),
            Ok(()),
            "a refusal spoiled the next question"
        );
    }

    #[test]
    fn the_next_question_starts_afresh() {
        let store = store();
        let mut layout = Layout::default();
        layout.lay_out(&store, &[4], &[0, 1]).unwrap();
        layout.lay_out(&store, &[5], &[1]).unwrap();
        assert_eq!(conditions(&layout), [(5, vec![3, 1, 5])]);
        assert!(!layout.reaches(0));
    }

    #[test]
    fn a_value_wider_than_a_word_is_noticed() {
        let mut nodes = Nodes::default();
        let wide = nodes.var(129);
        let flipped = nodes.op(Op::Not, 129, &[wide]);
        let mut layout = Layout::default();
        layout.lay_out(&nodes.store(), &[flipped], &[wide]).unwrap();
        assert!(layout.wide());
        layout.lay_out(&store(), &[4], &[0, 1]).unwrap();
        assert!(!layout.wide());
    }
}
