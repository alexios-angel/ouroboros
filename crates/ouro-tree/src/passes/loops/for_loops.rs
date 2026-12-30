//! Loops that start, test and step a counter, as `for`.

use super::Loops;
use crate::tree::{BlockId, ExprId, ExprKind, StmtId, StmtKind, VarId};
use crate::uses::Above;

impl Loops<'_> {
    /// The variable that a statement `x = k;` sets to a number of its own type,
    /// and that number.
    pub(super) fn started(&self, stmt: StmtId) -> Option<(VarId, i128)> {
        let tree = &*self.edit.tree;
        let (place, value) = tree.assignment(stmt)?;
        let is_own = tree[value].ty == tree[place].ty;
        let var = self.edit.own(place).filter(|_| is_own)?;
        Some((var, tree.number_of(value)?))
    }

    /// The statement `x = a;` that starts a loop's counter, for a `for` to take
    /// in: the one just before the loop, or an earlier `x = k;`, `k` a number,
    /// where the statements between do not use `x`.
    pub(super) fn start_of(&self, stmt: StmtId, var: VarId) -> Option<StmtId> {
        let tree = &*self.edit.tree;
        let (block, at) = self.edit.place_of(stmt)?;
        let before = &tree[block][..at];
        let mut each = before.iter();
        let found = each.rposition(|each| !tree.leaves_alone(*each, var))?;
        let start = before[found];
        let is_near = found + 1 == at || self.started(start).is_some();
        (tree.sets(start, var) && is_near).then_some(start)
    }

    /// Write `x = a; while (t) { ...; x++; }` as `for (x = a; t; x++) { ... }`,
    /// where the test reads `x` and no `continue` would leave out the step.
    pub(super) fn counted(&mut self, stmt: StmtId) {
        let StmtKind::While(test, body) = self.edit.tree[stmt].kind else {
            return;
        };
        let step = self.last_step(body);
        let Some((step, var)) = step.filter(|(_, var)| self.edit.tree.reads_var(test, *var)) else {
            return;
        };
        let start = self.start_of(stmt, var).filter(|_| !self.goes_on(body));
        if let Some(first) = start {
            self.edit.detach(first);
            self.edit.uses.set_above(step, Above::Stmt(stmt));
            self.edit.tree[body].pop();
            self.edit.tree[stmt].kind = StmtKind::For {
                first: Some(first),
                test: Some(test),
                step: Some(step),
                body,
            };
        }
    }

    /// What the last statement of a loop does, and the variable that it steps by
    /// that.
    fn last_step(&self, body: BlockId) -> Option<(ExprId, VarId)> {
        let tree = &*self.edit.tree;
        let step = tree.expr_of(*tree[body].last()?)?;
        let place = match tree[step].kind {
            ExprKind::Step { place, .. } => place,
            ExprKind::Assign(Some(op), place, _) if op.steps() => place,
            _ => return None,
        };
        Some((step, tree.var_of(place)?))
    }
}
