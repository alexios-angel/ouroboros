//! Choices between two values of which one changes nothing, written as an `if`
//! that says so.

use super::Branches;
use crate::passes::returns::Returning;
use crate::tree::{BlockId, Expr, ExprId, ExprKind, Operator, StmtId, StmtKind, VarId};
use crate::ty::Ty;
use crate::uses::Above;

/// A statement `x = e;` or `x += e;`.
#[derive(Clone, Copy)]
struct Setting {
    op: Option<Operator>,
    place: ExprId,
    value: ExprId,
    /// The type of what it gives.
    ty: Ty,
}

impl Branches<'_> {
    fn setting(&self, stmt: StmtId) -> Option<Setting> {
        let tree = &*self.edit.tree;
        let Expr { kind, ty } = tree[tree.expr_of(stmt)?];
        match kind {
            ExprKind::Assign(op, place, value) => Some(Setting {
                op,
                place,
                value,
                ty,
            }),
            _ => None,
        }
    }

    /// Whether a place is as it was once it is set by a value: `x = x`, `x +=
    /// 0`.
    fn changes_nothing(&self, set: Setting, value: ExprId) -> bool {
        use Operator::{Add, Div, Left, Mul, Or, Right, Sub, Xor};
        let tree = &*self.edit.tree;
        let same = match set.op {
            None => return tree.reads(value, set.place),
            Some(Add | Sub | Or | Xor | Left | Right) => 0,
            Some(Mul | Div) => 1,
            _ => return false,
        };
        tree.number_of(value) == Some(same) && tree.whole_bits(set.place) > 0
    }

    /// Whether some value that may be chosen changes nothing.
    fn may_stay(&self, set: Setting, value: ExprId) -> bool {
        match self.edit.tree[value].kind {
            ExprKind::Choose(_, one, two) => self.may_stay(set, one) || self.may_stay(set, two),
            _ => self.changes_nothing(set, value),
        }
    }

    /// Write `x = a ? p : x;` as `if (a) { x = p; }`, and `x += a ? b ? 0 : p :
    /// q;` as `if (!a) { x += q; } else if (!b) { x += p; }`.
    pub(super) fn kept_else(&mut self, stmt: StmtId) -> Option<()> {
        let set = self.setting(stmt)?;
        if !self.may_stay(set, set.value) {
            return None;
        }
        let branch = self.parted(stmt)?;
        for side in self.edit.tree.blocks_of(branch) {
            if let Some(last) = self.edit.tree[side].last() {
                self.kept_else(*last);
            }
        }
        self.second(branch);
        Some(())
    }

    /// Write `x = a ? p : q;` as `if (a) { x = p; } else { x = q; }`, and `x = a
    /// ? p : x;` as `if (a) { x = p; }`. Gives the `if`.
    pub(super) fn parted(&mut self, stmt: StmtId) -> Option<StmtId> {
        let set = self.setting(stmt)?;
        let ExprKind::Choose(test, one, two) = self.edit.tree[set.value].kind else {
            return None;
        };
        let sides = [one, two].map(|side| self.one_side(set, side));
        // All of it is written once more, and the old one goes.
        let test = self.edit.tree.copy(test);
        let kind = StmtKind::If(test, sides[0], sides[1]);
        let branch = self.edit.tree.stmt(kind);
        self.edit.insert_by(stmt, 0, &[branch])?;
        self.edit.uses.add_made(self.edit.tree, branch);
        self.edit.take_out(&[stmt]);
        for side in sides {
            if let Some(made) = self.edit.tree[side].first() {
                self.shorten(*made);
            }
        }
        self.edit.tidy_branch(branch);
        Some(branch)
    }

    /// A block with `x = p;` for a side `p` of `x = a ? p : q;`, or with nothing
    /// where `x` stays as it was.
    fn one_side(&mut self, set: Setting, side: ExprId) -> BlockId {
        let block = self.edit.tree.block();
        if self.changes_nothing(set, side) {
            return block;
        }
        let tree = &mut *self.edit.tree;
        let gives = tree[set.value].ty;
        let is_cast = gives != tree[side].ty && gives != tree[set.place].ty;
        let [place, mut value] = [set.place, side].map(|part| tree.copy(part));
        if is_cast {
            value = tree.cast(gives, value);
        }
        let made = tree.expr(ExprKind::Assign(set.op, place, value), set.ty);
        let made = tree.stmt(StmtKind::Expr(made));
        tree[block].push(made);
        block
    }

    /// Write `x = x + 1;` as `x++;`.
    fn shorten(&mut self, stmt: StmtId) {
        if let Some(made) = self.edit.tree.expr_of(stmt) {
            self.edit.compound(made);
            self.edit.step(made);
        }
    }

    /// Write `if (a) { v = p; } else { v = 0; } x += v;` as `if (a) { x += p; }`,
    /// where one way at least leaves `x` as it was, and nothing but `x += v;`
    /// reads `v`.
    pub(super) fn passed_on(&mut self, stmt: StmtId) -> Option<()> {
        let set = self.setting(stmt)?;
        let var = self.carrier(set)?;
        let given = self.given(stmt, set, var)?;
        for each in given {
            self.handed(each, set);
        }
        let declared = self.edit.uses.declared_by(var);
        self.edit.take_out(&[stmt]);
        self.edit.take_out(declared.as_slice());
        Some(())
    }

    /// The local variable `v` of `x += v;` or `x = v;`, for `x` another variable
    /// or what the program names, where one of the values that `v` is set to
    /// leaves `x` as it was, and nothing else reads `v`.
    fn carrier(&self, set: Setting) -> Option<VarId> {
        let (edit, tree) = (&self.edit, &*self.edit.tree);
        let var = edit.own_read(set.value)?;
        if !tree.is_named(set.place) || tree.var_of(set.place) == Some(var) {
            return None;
        }
        edit.uses.declared_by(var)?;
        let (mut reads, mut stays) = (0, false);
        for place in edit.uses.of_var(var) {
            if edit.uses.stmt_of(*place).is_none() {
                continue;
            }
            match edit.set_alone(*place).map(|assign| tree[assign].kind) {
                Some(ExprKind::Assign(_, _, value)) => stays |= self.may_stay(set, value),
                _ => reads += 1,
            }
        }
        (reads == 1 && stays).then_some(var)
    }

    /// The statements that set `v` last on each way to `x += v;`, past those
    /// that only set something else. None where `v` is set anywhere else, or
    /// what sets it does more.
    fn given(&mut self, stmt: StmtId, set: Setting, var: VarId) -> Option<Vec<StmtId>> {
        let count = self.edit.count_uses(var) - 1;
        let ways = Returning {
            edit: &mut self.edit,
            around: None,
            in_loops: false,
        };
        let mut before = ways.edit.before(stmt)?;
        let mut found = ways.settings(before, var);
        while found.is_none() && ways.edit.is_beside(before, set.place) {
            before = ways.edit.before(before)?;
            found = ways.settings(before, var);
        }
        let tree = &*self.edit.tree;
        let is_idle = |stmt: &StmtId| {
            let set = tree.assignment(*stmt);
            set.is_some_and(|(_, value)| tree.is_idle(value))
        };
        found.filter(|found| found.len() == count && found.iter().all(is_idle))
    }

    /// Have a statement `v = e;` do what `x += v` does with `e`.
    fn handed(&mut self, stmt: StmtId, set: Setting) {
        let edit = &mut self.edit;
        let (Some((old, mut value)), Some(made)) =
            (edit.tree.assignment(stmt), edit.tree.expr_of(stmt))
        else {
            return;
        };
        if self.changes_nothing(set, value) {
            self.edit.take_out(&[stmt]);
            return;
        }
        let edit = &mut self.edit;
        let held = edit.tree[set.value].ty;
        if edit.tree[value].ty != held {
            value = edit.tree.cast(held, value);
            edit.hold_parts(value);
        }
        let place = edit.copy(set.place);
        edit.uses.set_above(old, Above::Nothing);
        let kind = ExprKind::Assign(set.op, place, value);
        edit.tree[made] = Expr { kind, ty: set.ty };
        edit.hold_parts(made);
        self.shorten(stmt);
    }
}
