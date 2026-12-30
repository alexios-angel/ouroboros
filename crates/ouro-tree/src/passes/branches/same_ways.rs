//! What two ways have in common, written once.

use super::Branches;
use crate::tree::{BlockId, ExprId, ExprKind, Operator, StmtId, StmtKind, VarId};

/// `if (x == 7) { a; } else { b; }`, with its sides in this order, or with `!=`
/// and the other way round.
struct Asked {
    x: VarId,
    number: i128,
    equal: BlockId,
    other: BlockId,
}

impl Branches<'_> {
    /// Write `if (t) { a; s; } else { b; s; }` as `if (t) { a; } else { b; } s;`.
    pub(super) fn ended_alike(&mut self, branch: StmtId) -> Option<()> {
        let tree = &*self.edit.tree;
        let (_, then, other) = tree.branch(branch)?;
        let (last, again) = (*tree[then].last()?, *tree[other].last()?);
        if !tree.is_twice(last, again) || !self.edit.nests(branch) {
            return None;
        }
        self.put_once(branch, [last, again], 1)
    }

    /// Write `if (t) { s; a; } else { s; b; }` as `s; if (t) { a; } else { b;
    /// }`, where `t` does nothing but ask, and nothing that `s` changes.
    pub(super) fn began_alike(&mut self, branch: StmtId) -> Option<()> {
        let tree = &*self.edit.tree;
        let (test, then, other) = tree.branch(branch)?;
        let (first, again) = (*tree[then].first()?, *tree[other].first()?);
        if !tree.is_twice(first, again)
            || !self.edit.nests(branch)
            || !self.edit.may_wait(test, first)
        {
            return None;
        }
        self.put_once(branch, [first, again], 0)
    }

    /// Have the first of two statements, one on each side of an `if`, stand
    /// before that or `after` it, and take the second out.
    fn put_once(&mut self, branch: StmtId, both: [StmtId; 2], after: usize) -> Option<()> {
        let [once, again] = both;
        self.edit.detach(once);
        self.edit.insert_by(branch, after, &[once])?;
        self.edit.take_out(&[again]);
        self.edit.tidy_branch(branch);
        Some(())
    }

    /// Write `if (x != 7) { a; v = x - 1; } else { v = 6; }` as `if (x != 7) {
    /// a; } v = x - 1;`: a compiler puts the number in where it knows `x`.
    pub(super) fn one_value(&mut self, branch: StmtId) -> Option<()> {
        let asked = self.equal_side(branch)?;
        let tree = &*self.edit.tree;
        let (given, worked) = (*tree[asked.equal].last()?, *tree[asked.other].last()?);
        let (place, number) = tree.assignment(given)?;
        let (same, value) = tree.assignment(worked)?;
        let made = tree.kept_as(self.worked_out(value, &asked)?, tree[place].ty)?;
        let is_same = tree.kept_as(tree.number_of(number)?, tree[place].ty) == Some(made)
            && tree.var_of(place).is_some()
            && tree.var_of(place) == tree.var_of(same);
        if !is_same || !self.edit.nests(branch) || !self.is_steady(&asked) {
            return None;
        }
        self.put_once(branch, [worked, given], 1)
    }

    /// What an `if` asks and does, where that is an [`Asked`].
    fn equal_side(&self, branch: StmtId) -> Option<Asked> {
        let tree = &*self.edit.tree;
        let (test, then, other) = tree.branch(branch)?;
        let ExprKind::Binary(op, left, right) = tree[test].kind else {
            return None;
        };
        let (equal, other) = match op {
            Operator::Equal => (then, other),
            Operator::NotEqual => (other, then),
            _ => return None,
        };
        Some(Asked {
            x: self.edit.own_read(left)?,
            number: tree.number_of(right)?,
            equal,
            other,
        })
    }

    /// Whether `x` is the number all along the side where it was asked to be: no
    /// statement sets it. A jump to a label comes from where it may be anything.
    fn is_steady(&self, asked: &Asked) -> bool {
        let tree = &*self.edit.tree;
        let sets = |part| {
            let set = tree.set_by(part);
            set.is_some_and(|place| tree.var_of(place) == Some(asked.x))
        };
        let mut stmts = tree.stmts_under(asked.equal).into_iter();
        stmts.all(|stmt| {
            let exprs = tree.exprs_of(stmt);
            let is_label = matches!(tree[stmt].kind, StmtKind::Label(_));
            !is_label && !exprs.iter().any(|expr| tree.any_under(*expr, &sets))
        })
    }

    /// What a value comes to where `x` is the number. None where it is made of
    /// anything else.
    fn worked_out(&self, value: ExprId, asked: &Asked) -> Option<i128> {
        let tree = &*self.edit.tree;
        let found = match tree[value].kind {
            ExprKind::Const(_) => tree.number_of(value)?,
            ExprKind::Read(_) if tree.read_var_of(value) == Some(asked.x) => asked.number,
            ExprKind::Cast(inner) | ExprKind::Implied(inner) => self.worked_out(inner, asked)?,
            ExprKind::Binary(op, left, right) => {
                let [left, right] = [left, right].map(|side| self.worked_out(side, asked));
                op.worked_out(left?, right?)?
            }
            _ => return None,
        };
        tree.kept_as(found, tree[value].ty)
    }

    /// Write `if (a) { s; } else if (b) { s; } else { r; }` as `if (a || b) { s;
    /// } else { r; }`, also where it is the last side that is `s`, and `if (a) {
    /// s; return; } if (b) { s; return; }` as `if (a || b) { s; return; }`.
    pub(super) fn either(&mut self, branch: StmtId) -> Option<()> {
        let next = self.same_way(branch)?;
        let (test, ..) = self.edit.tree.branch(branch)?;
        let (asked, _, rest) = self.edit.tree.branch(next)?;
        let rest = std::mem::take(&mut self.edit.tree[rest]);
        self.edit.insert_by(next, 0, &rest)?;
        self.edit.take_out(&[next]);
        let both = self.both(Operator::Either, test, asked);
        self.ask(branch, both);
        Some(())
    }

    /// The `if` that comes to where an `if` does not take its first side, where
    /// it has the same first side. It is turned round for that if need be.
    fn same_way(&mut self, branch: StmtId) -> Option<StmtId> {
        let tree = &*self.edit.tree;
        let (_, then, other) = tree.branch(branch)?;
        let is_after = tree[other].is_empty() && tree.goes_away(then, Some(self.around));
        let next = if is_after {
            self.edit.after(branch)
        } else {
            self.edit.only(other)
        };
        let next = next.filter(|_| !tree[then].is_empty())?;
        let (_, first, last) = tree.branch(next)?;
        if !is_after && tree.are_twice(then, last) {
            self.edit.turn(next);
        } else if !tree.are_twice(then, first) {
            return None;
        }
        Some(next)
    }
}
