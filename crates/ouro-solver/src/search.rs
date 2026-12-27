//! The last layer: the conditions blasted into clauses and searched, and the
//! values found read back.
//!
//! The Python blasts every condition anew for each question. Questions come
//! in runs that begin alike: a path's conditions, then the same and one more.
//! The clauses of a condition depend only on the conditions before it, so
//! those of the conditions a question shares with the one before, from the
//! first on, are kept, and only the rest is built. What is searched is clause
//! for clause what a blaster that began anew would have built.

use crate::blast::{Blaster, Mark, Node};
use crate::layout::Layout;
use crate::sat::Found;
use crate::store::Store;
use crate::words::bytes_for;
use crate::{Bits, Refused};

/// A condition whose clauses the blaster holds.
struct Kept {
    /// Its place in the store.
    root: usize,
    /// The blaster once the condition was built and said to hold.
    after: Mark,
}

/// The blaster with its search, and what it keeps from one question to the next.
#[derive(Default)]
pub(crate) struct Search {
    blaster: Blaster,
    /// By node: the bits it was last built into.
    bits: Vec<Bits>,
    /// The conditions the blaster holds, in the order they were built.
    kept: Vec<Kept>,
}

impl Search {
    /// Clauses looked at by the last search.
    pub(crate) fn steps(&self) -> u64 {
        self.blaster.sat.steps()
    }

    /// Blast the conditions and search, looking at `budget` clauses at most.
    /// With values found, `model` gets those of the named unknowns, laid out
    /// as `Cheap::fits` reads them.
    pub(crate) fn run(
        &mut self,
        store: &Store,
        layout: &Layout,
        budget: u64,
        model: &mut [u8],
    ) -> Result<Found, Refused> {
        self.blast(store, layout)?;
        let found = self.blaster.sat.solve(budget);
        if found == Found::Model {
            self.read_values(store, layout, model)?;
        }
        Ok(found)
    }

    /// Build every node under the conditions, and say that each condition
    /// holds. The conditions the blaster holds already are not built again.
    fn blast(&mut self, store: &Store, layout: &Layout) -> Result<(), Refused> {
        if self.bits.len() < store.len() {
            self.bits.resize(store.len(), Bits::new());
        }
        let shared = self.keep_what_is_shared(layout);
        for (root, nodes) in layout.conditions().skip(shared) {
            for &at in nodes {
                let node = at as usize;
                let read = Node {
                    op: store.ops[node],
                    width: store.width(node),
                    args: &store.args[node],
                    value: store.values[node],
                };
                self.bits[node] = self.blaster.build(&read, &self.bits, &store.consts)?;
            }
            // A condition is one bit wide, and that bit is to be true.
            let holds = *self.bits[root].first().ok_or(Refused)?;
            self.blaster.sat.add(&[holds]);
            // Only a condition built whole is kept: one the blaster refused
            // half way is cut off before the next question.
            let after = self.blaster.mark();
            self.kept.push(Kept { root, after });
        }
        Ok(())
    }

    /// Take the blaster back to the last condition that this question and the
    /// one before have in common, counting from the first. Gives how many
    /// they share.
    ///
    /// The nodes first met under a condition are settled by the conditions
    /// before it, so equal conditions in equal places were built from equal
    /// nodes, and their bits in `bits` still stand.
    fn keep_what_is_shared(&mut self, layout: &Layout) -> usize {
        let shared = layout
            .conditions()
            .zip(&self.kept)
            .take_while(|((root, _), kept)| *root == kept.root)
            .count();
        match shared.checked_sub(1) {
            Some(last) => self.blaster.rewind(&self.kept[last].after),
            None => self.blaster.reset(),
        }
        self.kept.truncate(shared);
        shared
    }

    /// Write the value the search found for each named unknown.
    fn read_values(&self, store: &Store, layout: &Layout, model: &mut [u8]) -> Result<(), Refused> {
        let mut rest = model;
        for &named in layout.named() {
            let node = named as usize;
            let (bytes, after) = rest
                .split_at_mut_checked(bytes_for(store.width(node)))
                .ok_or(Refused)?;
            bytes.fill(0);
            // An unknown under no condition was not built, and is zero as in the Python.
            if layout.reaches(node) {
                for (place, &bit) in self.bits[node].iter().enumerate() {
                    if self.blaster.sat.is_true(bit) {
                        bytes[place / 8] |= 1 << (place % 8);
                    }
                }
            }
            rest = after;
        }
        if rest.is_empty() {
            Ok(())
        } else {
            Err(Refused)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Search;
    use crate::Refused;
    use crate::layout::Layout;
    use crate::ops::Op;
    use crate::sat::Found;
    use crate::store::Store;
    use crate::testing::{Dice, Nodes};

    const VALUES: [Op; 9] = [
        Op::Add,
        Op::Sub,
        Op::Mul,
        Op::And,
        Op::Or,
        Op::Xor,
        Op::Lshr,
        Op::Udiv,
        Op::Urem,
    ];
    const TESTS: [Op; 3] = [Op::Eq, Op::Ult, Op::Slt];

    /// Thirty conditions over two unknowns of six bits. They are built of a
    /// few values that they share, so that one condition has gates and
    /// divisions in common with another.
    fn conditions(dice: &mut Dice) -> (Store, Vec<u32>, [u32; 2]) {
        let mut nodes = Nodes::default();
        let unknowns = [nodes.var(6), nodes.var(6)];
        let mut values = unknowns.to_vec();
        values.extend([1, 5, 40].map(|number| nodes.constant(6, number)));
        let two_of = |dice: &mut Dice, values: &[u32]| {
            [
                values[dice.roll(values.len())],
                values[dice.roll(values.len())],
            ]
        };
        for _ in 0..14 {
            let pair = two_of(dice, &values);
            values.push(nodes.op(VALUES[dice.roll(VALUES.len())], 6, &pair));
        }
        let roots = (0..30)
            .map(|_| {
                let pair = two_of(dice, &values);
                nodes.op(TESTS[dice.roll(TESTS.len())], 1, &pair)
            })
            .collect();
        (nodes.store(), roots, unknowns)
    }

    /// The question after `last`: often the same and more, or its beginning
    /// with another end, as the questions of one path are.
    fn next_question(dice: &mut Dice, last: &[u32], roots: &[u32]) -> Vec<u32> {
        let mut next = match dice.roll(5) {
            0 => Vec::new(),
            1 => last.to_vec(),
            _ => last[..dice.roll(last.len() + 1)].to_vec(),
        };
        let more = dice.roll(4);
        next.extend((0..more).map(|_| roots[dice.roll(roots.len())]));
        if next.is_empty() {
            next.push(roots[dice.roll(roots.len())]);
        }
        next
    }

    /// A search that keeps what it built for the question before is held, at
    /// every question, to one that began anew: the same clauses and
    /// variables, and so the same answer, the same values and the same steps.
    #[test]
    fn a_question_is_searched_over_the_clauses_a_search_that_began_anew_builds() {
        let mut dice = Dice::new(29);
        let (store, roots, unknowns) = conditions(&mut dice);
        let mut layout = Layout::default();
        let mut kept = Search::default();
        let mut last: Vec<u32> = Vec::new();
        // Questions that share all, some and none of their conditions with
        // the one before, and those that drop some of its conditions.
        let (mut all, mut some, mut none, mut dropping) = (0, 0, 0, 0);
        let (mut with_values, mut without, mut spent) = (0, 0, 0);
        for case in 0..600 {
            let asked = next_question(&mut dice, &last, &roots);
            let shared = asked
                .iter()
                .zip(&last)
                .take_while(|(one, other)| one == other)
                .count();
            match shared {
                0 => none += 1,
                count if count == asked.len() => all += 1,
                _ => some += 1,
            }
            dropping += usize::from(0 < shared && shared < last.len());
            // Now and then too small a budget: a search that gave up is followed too.
            let budget = [u64::MAX, u64::MAX, u64::MAX, 30][dice.roll(4)];

            layout
                .lay_out(&store, &asked, &unknowns)
                .expect("the question is well formed");
            let mut anew = Search::default();
            let (mut ours, mut theirs) = ([0xff; 2], [0xff; 2]);
            let found = kept
                .run(&store, &layout, budget, &mut ours)
                .expect("the search takes the question");
            assert_eq!(
                anew.run(&store, &layout, budget, &mut theirs),
                Ok(found),
                "case {case}: the answer"
            );
            assert_eq!(
                kept.blaster.sat.added(),
                anew.blaster.sat.added(),
                "case {case}: the clauses"
            );
            assert_eq!(kept.steps(), anew.steps(), "case {case}: the steps");
            assert_eq!(ours, theirs, "case {case}: the values");
            assert_eq!(kept.kept.len(), asked.len(), "case {case}: what is kept");
            match found {
                Found::Model => with_values += 1,
                Found::Nothing => without += 1,
                Found::Spent => spent += 1,
            }
            last = asked;
        }
        assert!(
            all > 20 && some > 150 && none > 50 && dropping > 100,
            "{all} share all, {some} some, {none} none, {dropping} drop some: one kind is hardly tried"
        );
        assert!(
            with_values > 50 && without > 50 && spent > 20,
            "{with_values} with values, {without} without, {spent} spent: one kind is hardly tried"
        );
    }

    #[test]
    fn a_condition_refused_half_way_is_cut_off_before_the_next_question() {
        let mut nodes = Nodes::default();
        let (x, y, narrow) = (nodes.var(8), nodes.var(8), nodes.var(4));
        let seven = nodes.constant(8, 7);
        let fine = nodes.eq(x, seven);
        // Four bits and eight have no sum: the blaster refuses it, after it
        // has made the variables of both.
        let sum = nodes.op(Op::Add, 8, &[narrow, y]);
        let refused = nodes.eq(sum, seven);
        let other = nodes.eq(y, seven);
        let store = nodes.store();
        let mut layout = Layout::default();
        let mut kept = Search::default();

        layout
            .lay_out(&store, &[fine, refused], &[x, y, narrow])
            .unwrap();
        assert_eq!(
            kept.run(&store, &layout, u64::MAX, &mut [0xff; 3]),
            Err(Refused)
        );
        assert_eq!(kept.steps(), 0, "a question that is refused takes no steps");
        assert_eq!(
            kept.kept.len(),
            1,
            "the condition before it was built whole"
        );

        layout.lay_out(&store, &[fine, other], &[x, y]).unwrap();
        let mut anew = Search::default();
        let (mut ours, mut theirs) = ([0xff; 2], [0xff; 2]);
        assert_eq!(
            kept.run(&store, &layout, u64::MAX, &mut ours),
            Ok(Found::Model)
        );
        assert_eq!(
            anew.run(&store, &layout, u64::MAX, &mut theirs),
            Ok(Found::Model)
        );
        assert_eq!(ours, [7, 7]);
        assert_eq!(
            kept.blaster.sat.added(),
            anew.blaster.sat.added(),
            "what was built of the refused condition is still there"
        );
        assert_eq!(kept.steps(), anew.steps());
    }
}
