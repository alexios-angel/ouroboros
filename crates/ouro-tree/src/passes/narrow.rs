//! Gives a variable the narrower type that what reads it asks for.
//!
//! After rev.ng's analysis of data layouts, read for its ideas. None of its
//! code is here.

use crate::editor::Editor;
use crate::tree::{Expr, ExprId, ExprKind, Tree, VarId};
use crate::ty::Ty;
use crate::uses::Above;

/// Make a variable whose every read is cast at once to one whole number that
/// number, where it is no wider than the variable.
///
/// `x = f(); g((uint32_t)x);` then reads `x = f(); g(x);` with an `x` of 32
/// bits: what is set to it is cut as each read was. A variable that is set to
/// nothing but truths, 0 and 1 is made a `bool`, the flag it is.
pub fn narrow(tree: &mut Tree) {
    let mut pass = Narrow(Editor::new(tree));
    for at in 0..pass.0.uses.declared().len() {
        let var = pass.0.uses.declared()[at];
        if let Some(ty) = pass.asked_for(var) {
            pass.make_narrow(var, ty);
        } else if pass.is_flag(var) {
            pass.make_flag(var);
        }
    }
}

struct Narrow<'t>(Editor<'t>);

impl Narrow<'_> {
    /// The one whole number, no wider than a variable, that every read of it
    /// is cast to at once, where it is otherwise only set, by statements of
    /// their own.
    fn asked_for(&self, var: VarId) -> Option<Ty> {
        let (tree, held) = (&self.0.tree, self.0.tree[var].ty);
        if tree[var].first.is_some() {
            return None;
        }
        let mut asked = None;
        for place in self.0.uses.of_var(var) {
            let Some(read) = self.0.read_of(*place) else {
                self.0.set_alone(*place)?;
                continue;
            };
            let ty = self.0.cast_of(read).map_or(held, |cast| tree[cast].ty);
            if *asked.get_or_insert(ty) != ty {
                return None;
            }
        }
        let asked = asked.filter(|ty| *ty != Ty::BOOL && *ty != held)?;
        let ((bits, _), (most, _)) = (asked.whole()?, held.whole()?);
        (bits <= most).then_some(asked)
    }

    /// Make a variable the whole number its reads cast it to.
    fn make_narrow(&mut self, var: VarId, ty: Ty) {
        self.0.tree[var].ty = ty;
        for at in 0..self.0.uses.of_var(var).len() {
            let place = self.0.uses.of_var(var)[at];
            self.0.tree[place].ty = ty;
            if let Some(assign) = self.0.set_alone(place) {
                self.set_as(assign, ty);
            } else if let Some(read) = self.0.read_of(place) {
                self.read_as(read, ty);
            }
        }
        // What cut the variable to that number copies it to itself by now.
        self.0.drop_own_copies(var);
    }

    /// Have what a variable of type `ty` holds stand where its cast stood.
    fn read_as(&mut self, read: ExprId, ty: Ty) {
        let (Some(cast), ExprKind::Read(place)) = (self.0.cast_of(read), self.0.tree[read].kind)
        else {
            return;
        };
        self.0.tree[read].ty = ty;
        self.0.tree.put(cast, read);
        self.0.uses.set_above(place, Above::Expr(cast));
    }

    /// Set a variable of type `ty`: to a value of that type, or to 0, as it
    /// is; to one that was cast from that type, as it was before; and to
    /// anything else by a cast.
    fn set_as(&mut self, assign: ExprId, ty: Ty) {
        let tree = &mut *self.0.tree;
        let ExprKind::Assign(op, place, value) = tree[assign].kind else {
            return;
        };
        let inner = tree.before_cast(value);
        let value = if tree[value].ty == ty || tree.number_of(value) == Some(0) {
            value
        } else if let Some(inner) = inner.filter(|inner| tree[*inner].ty == ty) {
            inner
        } else {
            tree.cast(ty, value)
        };
        let kind = ExprKind::Assign(op, place, value);
        tree[assign] = Expr { kind, ty };
    }

    /// Whether a variable of a whole number is set to truths alone, by
    /// statements of their own, and is otherwise only read: a `bool` holds all
    /// it holds. One that is only ever set to 0 is taken for a number that
    /// stays 0.
    fn is_flag(&self, var: VarId) -> bool {
        let tree = &self.0.tree;
        let is_whole = tree.types.bare(tree[var].ty).whole().is_some();
        if tree.params.contains(&var) || tree[var].first.is_some() || !is_whole {
            return false;
        }
        let places = self.0.uses.of_var(var).iter();
        let mut others = places.filter(|place| self.0.read_of(**place).is_none());
        let mut is_ever_set = false;
        others.all(|place| {
            let value = self.0.set_alone(*place).and_then(|set| self.truth_set(set));
            is_ever_set |= value == Some(true);
            value.is_some()
        }) && is_ever_set
    }

    /// Whether what an assignment sets is more than a plain 0. None where it
    /// may be another number than 0 and 1.
    fn truth_set(&self, assign: ExprId) -> Option<bool> {
        let ExprKind::Assign(_, _, value) = self.0.tree[assign].kind else {
            return None;
        };
        let number = self.0.tree.number_of(value);
        let is_truth = self.0.tree.is_truth(value) || matches!(number, Some(0 | 1));
        is_truth.then_some(number != Some(0))
    }

    /// Make a variable a `bool`, and what reads it and what is set to it
    /// truths.
    fn make_flag(&mut self, var: VarId) {
        let Editor { tree, uses } = &mut self.0;
        tree[var].ty = Ty::BOOL;
        for place in uses.of_var(var) {
            tree[*place].ty = Ty::BOOL;
            let Above::Expr(user) = uses.above(*place) else {
                continue;
            };
            match tree[user].kind {
                ExprKind::Read(_) => tree[user].ty = Ty::BOOL,
                ExprKind::Assign(_, _, value) => tree[value].ty = Ty::BOOL,
                _ => {}
            }
        }
    }
}
