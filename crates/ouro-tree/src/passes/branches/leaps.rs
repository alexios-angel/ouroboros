//! Jumps past tests that would fail anyway, taken away.
//!
//! After `if (x == 1) { ... }` a compiler knows how `if (x == 2)` turns out for
//! whoever comes from inside the first, and has it jump past that. Written back,
//! `if (x == 1) { if (t) goto L; s; } if (x == 2) { r; } L:` is
//! `if (x == 1) { if (!t) { s; } } if (x == 2) { r; }`.

use super::Branches;
use crate::tree::{ExprId, ExprKind, Label, Operator, StmtId, StmtKind};

/// A value, and the number that it is known to be.
type Known = (ExprId, i128);

impl Branches<'_> {
    /// Write `if (x == 1) { if (t) goto L; s; } if (x == 2) { r; } L:` without
    /// the jump.
    pub(super) fn leapt(&mut self, inner: StmtId) -> Option<()> {
        let [leap, landing] = self.needless(inner)?;
        let (block, at) = self.edit.place_of(inner)?;
        let rest = self.edit.tree[block].split_off(at + 1);
        self.edit.insert_by(leap, 0, &rest)?;
        self.edit.detach(leap);
        let turned = self.turned(self.edit.tree.branch(inner)?.0);
        self.ask(inner, turned);
        let whole = self.edit.tree.body?;
        if !self.edit.tree.has(whole, self.edit.tree[leap].kind) {
            self.edit.take_out(&[landing]);
        }
        Some(())
    }

    /// The jump that is all an `if` does, and the label it goes to, where what
    /// it goes past does nothing then but for the rest of the block.
    fn needless(&self, inner: StmtId) -> Option<[StmtId; 2]> {
        let tree = &*self.edit.tree;
        let (_, leaving) = tree.lone_branch(inner)?;
        let leap = self.edit.only(leaving)?;
        let StmtKind::Goto(label) = tree[leap].kind else {
            return None;
        };
        let (block, at) = self.edit.place_of(inner)?;
        let rest = &tree[block][at + 1..];
        // What follows stands one deeper then, which is worth it for plain
        // statements alone.
        if rest.is_empty() || !rest.iter().all(|stmt| tree.expr_of(*stmt).is_some()) {
            return None;
        }
        let branch = self.edit.uses.holder_of(block)?;
        let known = self.holding_still(branch, inner)?;
        Some([leap, self.lands(label, branch, &known)?])
    }

    /// The label that a jump out of an `if` goes to, where all that it jumps
    /// past does nothing.
    fn lands(&self, label: Label, mut branch: StmtId, known: &[Known]) -> Option<StmtId> {
        let tree = &*self.edit.tree;
        let does_nothing = |stmt: &&StmtId| match tree[**stmt].kind {
            StmtKind::Label(other) => other != label,
            _ => self.fails(**stmt, known),
        };
        loop {
            let (block, at) = self.edit.place_of(branch)?;
            let mut after = tree[block][at + 1..].iter().skip_while(does_nothing);
            if let Some(next) = after.next() {
                let is_landing = tree[*next].kind == StmtKind::Label(label);
                return is_landing.then_some(*next);
            }
            branch = self.edit.uses.holder_of(block)?;
            tree.branch(branch)?;
        }
    }

    /// Whether a statement is an `if` with no `else` that does nothing where
    /// these values are those numbers, as the first it asks is whether one of
    /// them is another.
    fn fails(&self, stmt: StmtId, known: &[Known]) -> bool {
        let tree = &*self.edit.tree;
        let test = tree.lone_branch(stmt).map(|(test, _)| test);
        let first = test.and_then(|test| self.compared(*self.asked(test).first()?));
        first.is_some_and(|(value, number)| {
            let mut known = known.iter();
            known.any(|(held, is_now)| tree.same(*held, value) && *is_now != number)
        })
    }

    /// What is known of values where `inner`, a statement on the first side of
    /// an `if`, has asked its test: what the test of the `if` says, but for what
    /// may be set in between. None where `inner` stands elsewhere.
    fn holding_still(&self, branch: StmtId, inner: StmtId) -> Option<Vec<Known>> {
        let tree = &*self.edit.tree;
        let (test, then, _) = tree.branch(branch)?;
        let at = tree[then].iter().position(|stmt| *stmt == inner)?;
        let changed = tree[then][..at].iter().map(|stmt| {
            let (place, value) = tree.assignment(*stmt)?;
            self.edit.own(place).filter(|_| tree.is_idle(value))
        });
        let changed: Option<Vec<_>> = changed.collect();
        let is_idle = tree.is_idle(test) && tree.is_idle(tree.branch(inner)?.0);
        let Some(changed) = changed.filter(|_| is_idle) else {
            return Some(Vec::new());
        };
        let stays = |(value, _): &Known| !changed.iter().any(|var| tree.reads_var(*value, *var));
        let known = self.asked(test).into_iter();
        let known = known.filter_map(|each| self.compared(each));
        Some(known.filter(stays).collect())
    }

    /// The tests that all have to hold for one to, in the order they are made.
    fn asked(&self, test: ExprId) -> Vec<ExprId> {
        match self.edit.tree[test].kind {
            ExprKind::Binary(Operator::Both, left, right) => {
                [self.asked(left), self.asked(right)].concat()
            }
            _ => vec![test],
        }
    }

    /// The whole number that a test asks whether it is a constant one, and that.
    fn compared(&self, test: ExprId) -> Option<Known> {
        let tree = &*self.edit.tree;
        let ExprKind::Binary(Operator::Equal, left, right) = tree[test].kind else {
            return None;
        };
        let number = tree.kept_as(tree.number_of(right)?, tree[left].ty)?;
        Some((left, number))
    }
}
