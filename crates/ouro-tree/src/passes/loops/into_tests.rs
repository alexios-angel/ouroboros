//! Assignments taken into the test right after them: `x = f(); if (x < 0)` as
//! `if ((x = f()) < 0)`.
//!
//! A variable that does no more than carry a value to the test goes. Nothing
//! the test does before it comes to the value, or beside it, may have an effect
//! or read what this changes.

use super::Loops;
use crate::editor::Editor;
use crate::tree::{ExprId, ExprKind, Operator, StmtId, Tree, VarId};
use crate::uses::Above;

/// `v = e;` and `x = v;`, or `v = x;` and `x = v - 1;`, before a test that
/// alone reads `v` besides.
struct Carried {
    /// The statement that sets `v`, and to what.
    keeping: (StmtId, ExprId),
    v: VarId,
    /// The statement that sets `x`, and to what.
    setting: (StmtId, ExprId),
    x: ExprId,
    /// Where the test reads `v`.
    read: ExprId,
}

impl Loops<'_> {
    /// Take the one or two statements right before a test into it, where they
    /// set what it asks for.
    pub(super) fn set_inside(&mut self, before: &[StmtId], test: ExprId) {
        match *before {
            [only] => self.kept(only, test),
            [keeping, setting] => {
                if let Some(carried) = self.carried(keeping, setting, test) {
                    self.carry(&carried);
                }
            }
            _ => {}
        }
    }

    /// What a statement `x = e;` or `x++;` does, and where the test after it
    /// reads the `x` that it can set.
    pub(super) fn taken_in(&self, setting: StmtId, test: ExprId) -> Option<(ExprId, ExprId)> {
        let made = self.edit.tree.expr_of(setting)?;
        let place = self.edit.tree.set_by(made)?;
        let read = self.settable(place, place, made, test)?;
        Some((made, read))
    }

    /// Take `x = e;` or `x++;` into the test after it, as `x = e` or `++x`
    /// where that reads `x`.
    fn kept(&mut self, setting: StmtId, test: ExprId) {
        if let Some((made, read)) = self.taken_in(setting, test) {
            if let ExprKind::Step { after, .. } = &mut self.edit.tree[made].kind {
                *after = false;
            }
            self.set_at(setting, made, read);
        }
    }

    /// Have what a statement sets set where an expression has `read`, for the
    /// value it gives. Gives where it is set then.
    pub(super) fn set_at(&mut self, setting: StmtId, made: ExprId, read: ExprId) -> ExprId {
        self.edit.take_out(&[setting]);
        self.edit.write_at(made, read)
    }

    /// Take `x = e;` into the test after it as `e`, where nothing but that
    /// reads `x`.
    pub(super) fn asked_itself(&mut self, setting: StmtId, test: ExprId) {
        if let Some((_, read)) = self.taken_in(setting, test)
            && let Some((place, value)) = self.edit.tree.assignment(setting)
            && let Some(var) = self.edit.tree.var_of(place)
            && self.edit.uses.declared_by(var).is_some()
            && self.edit.count_uses(var) == 2
        {
            self.set_at(setting, value, read);
        }
    }

    /// Two statements before a test as [`Carried`], where the test alone reads
    /// `v` besides and `x` can be set there.
    fn carried(&self, keeping: StmtId, setting: StmtId, test: ExprId) -> Option<Carried> {
        let tree = &*self.edit.tree;
        let (place, kept) = tree.assignment(keeping)?;
        let (x, value) = tree.assignment(setting)?;
        let ExprKind::Var(v) = tree[place].kind else {
            return None;
        };
        self.edit.uses.declared_by(v)?;
        let read = self.settable(x, place, tree.expr_of(keeping)?, test)?;
        (self.edit.count_uses(v) == 3).then_some(Carried {
            keeping: (keeping, kept),
            v,
            setting: (setting, value),
            x,
            read,
        })
    }

    /// Take `v = e; x = v;` or `v = x; x = v - 1;` into the test after it as `x
    /// = e`, or as `x--` or `--x`, in the place of `v`.
    fn carry(&mut self, carried: &Carried) {
        let Carried { setting, read, .. } = *carried;
        let Some(made) = self.edit.tree.expr_of(setting.0) else {
            return;
        };
        if !self.carry_value(carried) && !self.carry_step(carried, made) {
            return;
        }
        let made = self.set_at(setting.0, made, read);
        let declared = self.edit.uses.declared_by(carried.v);
        self.edit.take_out(declared.as_slice());
        self.edit.compound(made);
        self.edit.step(made);
    }

    /// Make `v = e; x = v;` be `x = e;`.
    fn carry_value(&mut self, carried: &Carried) -> bool {
        let (keeping, value) = carried.keeping;
        let (_, read) = carried.setting;
        let edit = &self.edit;
        let is_copy = matches!(edit.tree[read].kind, ExprKind::Read(place)
            if edit.tree.var_of(place) == Some(carried.v));
        let can_hold = self.holds(carried.x, carried.read);
        if !is_copy || !can_hold || !edit.may_move(value, read) {
            return false;
        }
        self.edit.take_out(&[keeping]);
        self.edit.write_at(value, read);
        true
    }

    /// Make `v = x; x = v - 1;` be `x--;`, or `--x;` where the test asks as
    /// well for what `x` holds after it.
    fn carry_step(&mut self, carried: &Carried, made: ExprId) -> bool {
        let (keeping, value) = carried.keeping;
        let tree = &*self.edit.tree;
        let ExprKind::Binary(op @ (Operator::Add | Operator::Sub), left, one) =
            tree[carried.setting.1].kind
        else {
            return false;
        };
        let is_step = matches!(tree[left].kind, ExprKind::Read(_))
            && tree.var_of(left) == Some(carried.v)
            && tree.number_of(one) == Some(1)
            && tree.reads(value, carried.x);
        if !is_step || !self.holds(carried.read, carried.x) {
            return false;
        }
        self.edit.take_out(&[keeping]);
        self.edit.uses.set_above(left, Above::Nothing);
        let down = op == Operator::Sub;
        self.edit.tree[made].kind = ExprKind::Step {
            place: carried.x,
            down,
            after: !(down && self.asks_after(carried.read)),
        };
        true
    }

    /// Have a test that asks `v == 1` of a value about to become one less, or
    /// `v != 1`, ask `v == 0` of the new value instead. Gives whether it does.
    fn asks_after(&mut self, read: ExprId) -> bool {
        let Above::Expr(test) = self.edit.uses.above(read) else {
            return false;
        };
        let ExprKind::Binary(Operator::Equal | Operator::NotEqual, _, one) =
            self.edit.tree[test].kind
        else {
            return false;
        };
        let asks = self.edit.tree.number_of(one) == Some(1);
        if asks {
            self.edit.tree[one].kind = ExprKind::Const(0);
        }
        asks
    }

    /// The read of `v` in a test in the place of which `x` can be set as `made`
    /// does: the test always comes to it, and what it does before that or
    /// beside it has no effect and reads nothing this may change.
    pub(super) fn settable(
        &self,
        x: ExprId,
        v: ExprId,
        made: ExprId,
        test: ExprId,
    ) -> Option<ExprId> {
        let tree = &*self.edit.tree;
        let mut found = None;
        tree.each_under(test, &mut |part| {
            if found.is_none() && tree.reads(part, v) && self.is_settable(x, made, part) {
                found = Some(part);
            }
        });
        found
    }

    /// Whether `x` can be set as `made` does where an expression has `read`.
    fn is_settable(&self, x: ExprId, made: ExprId, read: ExprId) -> bool {
        let tree = &*self.edit.tree;
        let acts = !tree.parts(made).iter().all(|part| tree.is_idle(*part));
        let meets = |part: ExprId| self.edit.meets(part, x, acts);
        // What is read where `x` points waits for what `x` is set to. C leaves
        // it open for a global that points at itself, which compilers set first
        // all the same.
        let is_named = matches!(tree[x].kind, ExprKind::Global(_) | ExprKind::Outside(_));
        let is_known = is_named || self.edit.own(x).is_some();
        // Whether what comes now is only come to once all of `read` is done.
        let mut waits = false;
        let mut inner = read;
        while let Above::Expr(outer) = self.edit.uses.above(inner) {
            if !tree.comes_first(inner, outer, &|part| tree.acts(part) || meets(part)) {
                return false;
            }
            waits |= tree.decides(outer) || matches!(tree[outer].kind, ExprKind::Call(_));
            if !waits && (tree.acts(outer) || !is_known && meets(outer)) {
                return false;
            }
            inner = outer;
        }
        true
    }

    /// Whether a place can hold whatever another does: it is of the same type,
    /// or both hold whole numbers and it is as wide.
    fn holds(&self, place: ExprId, other: ExprId) -> bool {
        let tree = &*self.edit.tree;
        let bare = |expr: ExprId| tree.types.bare(tree[expr].ty);
        let (bits, most) = (tree.whole_bits(other), tree.whole_bits(place));
        bare(place) == bare(other) || 0 < bits && bits <= most
    }
}

impl Tree {
    /// Whether an expression always comes to one of its parts, and nothing it
    /// may do before that `clashes`: C leaves open which part is done first.
    fn comes_first(&self, part: ExprId, whole: ExprId, clashes: &impl Fn(ExprId) -> bool) -> bool {
        let parts = self.parts(whole);
        if self.decides(whole) {
            return parts[0] == part;
        }
        let mut beside = parts.iter().filter(|other| **other != part);
        !beside.any(|other| self.any_under(*other, clashes))
    }
}

impl Editor<'_> {
    /// Have a value stand where an expression reads the variable that it was
    /// set to. Gives where it stands then.
    pub(crate) fn write_at(&mut self, value: ExprId, read: ExprId) -> ExprId {
        if let ExprKind::Read(place) = self.tree[read].kind {
            self.uses.set_above(place, Above::Nothing);
        }
        if self.tree[value].ty == self.tree[read].ty || self.is_cut(value, read) {
            self.put(read, value);
            return read;
        }
        // The assignment changed the value's type; written in place, a cast
        // does.
        self.tree[read].kind = ExprKind::Cast(value);
        self.uses.set_above(value, Above::Expr(read));
        value
    }

    /// Whether what a variable is read for is to set a place that takes no more
    /// bits than the variable has, and so takes the same ones of the whole
    /// number that it was set to.
    fn is_cut(&self, value: ExprId, read: ExprId) -> bool {
        let Above::Expr(user) = self.uses.above(read) else {
            return false;
        };
        let ExprKind::Assign(None, place, _) = self.tree[user].kind else {
            return false;
        };
        let bits = self.tree.whole_bits(place);
        self.tree.whole_bits(value) > 0 && 1 < bits && bits <= self.tree.whole_bits(read)
    }
}
