//! A value returned where it is set, when a variable only carries it to a
//! `return`.

use crate::editor::Editor;
use crate::tree::{BlockId, ExprId, ExprKind, StmtId, StmtKind, SwitchId, VarId};
use crate::uses::Above;

/// A function while its ways to a `return` are made to end in one of their
/// own.
pub(super) struct Returning<'e, 't>(pub(super) &'e mut Editor<'t>);

impl Returning<'_, '_> {
    /// Write `if (t) { x = a; } else { x = b; } return x;` as `if (t) { return
    /// a; } else { return b; }`, and `while (1) { ...; x = a; break; } return
    /// x;` as `while (1) { ...; return a; }`, for each `return` among some
    /// statements.
    ///
    /// Nothing runs between where a way sets `x` last and the `return`, so no
    /// other read of `x` can tell.
    pub(super) fn each(&mut self, stmts: &[StmtId]) {
        let tree = &*self.0.tree;
        let is_return = |stmt: &&StmtId| matches!(tree[**stmt].kind, StmtKind::Return(_));
        // Those that are made on the way have a value of their own already.
        let returns: Vec<_> = stmts.iter().filter(is_return).copied().collect();
        for each in returns {
            self.returned(each);
        }
    }

    fn returned(&mut self, stmt: StmtId) {
        let tree = &*self.0.tree;
        let StmtKind::Return(Some(value)) = tree[stmt].kind else {
            return;
        };
        let var = tree.read_var_of(value);
        let Some(var) = var.filter(|var| self.can_give(*var)) else {
            return;
        };
        self.set_in_arm(stmt, var);
        let before = self.0.before(stmt);
        let Some(found) = before.and_then(|before| self.settings(before, var)) else {
            return;
        };
        if found.is_empty() {
            return;
        }
        for each in found {
            self.give(each);
        }
        self.0.take_out(&[stmt]);
        if self.0.count_uses(var) == 0 {
            let declared = self.0.uses.declared_by(var);
            self.0.take_out(declared.as_slice());
        }
    }

    /// Whether the function can give what a variable is set to: it is of the
    /// type that the function gives, or both are whole numbers.
    fn can_give(&self, var: VarId) -> bool {
        let (held, gives) = (self.0.tree[var].ty, self.0.tree.gives);
        held == gives || held.whole().is_some() && gives.whole().is_some()
    }

    /// Write `x = 7; if (t) { a; x = b; } return x;` as `if (t) { a; x = b; }
    /// else { x = 7; } return x;`, where nothing in `t` or `a`, or that a jump
    /// goes to from there, can tell what `x` holds: each way then sets what it
    /// returns.
    fn set_in_arm(&mut self, stmt: StmtId, var: VarId) {
        let (edit, tree) = (&*self.0, &*self.0.tree);
        let Some(branch) = edit.before(stmt) else {
            return;
        };
        let StmtKind::If(test, then, other) = tree[branch].kind else {
            return;
        };
        let is_first = tree[then].is_empty();
        let (empty, full) = if is_first {
            (then, other)
        } else {
            (other, then)
        };
        let usual = edit.before(branch);
        if let Some(usual) = usual.filter(|usual| self.sets_number(*usual, var))
            && tree[empty].is_empty()
            && !tree.uses_var(test, var)
            && self.is_set_in(full, var)
            && self.is_only_set(var, branch)
            && !self.jumps_out(full)
        {
            self.0.detach(usual);
            self.0.insert(empty, 0, &[usual]);
        }
    }

    /// Whether a statement sets a variable to a number.
    fn sets_number(&self, stmt: StmtId, var: VarId) -> bool {
        let tree = &*self.0.tree;
        let set = tree.assignment(stmt);
        let set = set.filter(|(place, _)| tree.var_of(*place) == Some(var));
        set.is_some_and(|(_, value)| tree.constant_of(value).is_some())
    }

    /// Whether some way through a block sets a variable last, and each does or
    /// goes elsewhere.
    fn is_set_in(&self, block: BlockId, var: VarId) -> bool {
        let last = self.closing(block);
        let found = last.and_then(|last| self.settings(last, var));
        found.is_some_and(|found| !found.is_empty())
    }

    /// Whether a jump goes out of a block to another statement, which may read
    /// what a variable held before.
    fn jumps_out(&self, block: BlockId) -> bool {
        let tree = &*self.0.tree;
        let is_out = |stmt: StmtId| match tree[stmt].kind {
            StmtKind::Goto(label) => !tree.has_label(block, label),
            StmtKind::Jump(_) => true,
            _ => false,
        };
        let mut kinds = [StmtKind::Break, StmtKind::Continue].into_iter();
        kinds.any(|kind| !tree.jumps(block, kind).is_empty())
            || tree.stmts_under(block).into_iter().any(is_out)
    }

    /// Whether a statement only ever sets a variable: it does not ask for it,
    /// and nothing it calls can, as nobody has the address.
    fn is_only_set(&self, var: VarId, stmt: StmtId) -> bool {
        let edit = &*self.0;
        let is_set = |place: ExprId| {
            let Above::Expr(user) = edit.uses.above(place) else {
                return false;
            };
            matches!(edit.tree[user].kind, ExprKind::Assign(None, set, _) if set == place)
        };
        !edit.uses.has_address(var) && edit.uses_in(var, stmt).into_iter().all(is_set)
    }

    /// The statements that set a variable last on each way through one to its
    /// end. None where a way gets there without; one that goes elsewhere needs
    /// none.
    fn settings(&self, stmt: StmtId, var: VarId) -> Option<Vec<StmtId>> {
        let tree = &*self.0.tree;
        if tree.sets(stmt, var) {
            return Some(vec![stmt]);
        }
        match tree[stmt].kind {
            StmtKind::If(..) => {}
            StmtKind::Switch(_, ways) if self.is_closed(ways) => {}
            StmtKind::While(..) => return self.before_breaks(tree.endless(stmt)?, var),
            _ => return tree.leaves(stmt).then(Vec::new),
        }
        let arms = tree.blocks_of(stmt).into_iter();
        let each = arms.map(|arm| self.settings(self.closing(arm)?, var));
        Some(each.collect::<Option<Vec<_>>>()?.concat())
    }

    /// The statements that set a variable right before each `break` of a loop.
    /// None where there is another one.
    fn before_breaks(&self, body: BlockId, var: VarId) -> Option<Vec<StmtId>> {
        let ways = self.0.tree.jumps(body, StmtKind::Break).into_iter();
        let last = ways.map(|way| self.0.before(way));
        let set = last.map(|last| last.filter(|last| self.0.tree.sets(*last, var)));
        set.collect()
    }

    /// The last statement of a block, or in an arm of a `switch` the one before
    /// its `break`.
    fn closing(&self, block: BlockId) -> Option<StmtId> {
        let (edit, tree) = (&*self.0, &*self.0.tree);
        let last = *tree[block].last()?;
        let holder = edit.uses.holder_of(block).map(|holder| tree[holder].kind);
        let is_arm = matches!(holder, Some(StmtKind::Switch(..)));
        if is_arm && tree[last].kind == StmtKind::Break {
            return edit.before(last);
        }
        Some(last)
    }

    /// Whether no arm of a `switch` goes on into the next, and each `break` that
    /// leaves it ends one.
    fn is_closed(&self, ways: SwitchId) -> bool {
        let tree = &*self.0.tree;
        let ways = &tree[ways];
        let ends = |block: BlockId| {
            let jumps = tree.jumps(block, StmtKind::Break);
            jumps.iter().all(|jump| tree[block].last() == Some(jump))
        };
        let mut arms = ways.arms.iter().map(|arm| arm.body);
        arms.all(|arm| tree.goes_away(arm) && ends(arm)) && ends(ways.default)
    }

    /// Write `x = e;` as `return e;`, and without the `break` after it.
    fn give(&mut self, stmt: StmtId) {
        let edit = &mut *self.0;
        let Some((place, mut value)) = edit.tree.assignment(stmt) else {
            return;
        };
        let held = edit.tree[place].ty;
        if held != edit.tree.gives {
            // `x` held the value as its own type, which the `return` then
            // converts.
            let cast = edit.tree.cast(held, value);
            edit.uses.set_above(value, Above::Expr(cast));
            value = cast;
        }
        edit.uses.set_above(place, Above::Nothing);
        edit.uses.set_above(value, Above::Stmt(stmt));
        edit.tree[stmt].kind = StmtKind::Return(Some(value));
        if let Some(next) = edit.after(stmt)
            && edit.tree[next].kind == StmtKind::Break
        {
            edit.take_out(&[next]);
        }
    }
}
