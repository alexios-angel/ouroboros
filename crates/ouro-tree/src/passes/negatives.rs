//! Writes a small number below zero as one, where nothing but its bits counts.
//!
//! What a machine compares, stores or gives back has no sign, so the tree has
//! `0xffffffff` for what a program calls `-1`. Beside a number without a sign
//! C takes `-1` for just these bits, so it can be written.
//!
//! | There                              | Written          |
//! |------------------------------------|------------------|
//! | `(uint32_t)close(f) == 0xffffffff` | `close(f) == -1` |
//! | `x = 0xffffffff`                   | `x = -1`         |
//! | `return 0xfffffffe`                | `return -2`      |

use crate::editor::Editor;
use crate::tree::{ExprId, ExprKind, Operator, StmtId, StmtKind, Tree};
use crate::ty::Ty;
use crate::uses::Found;

/// The least number that is written so: the numbers that Linux has for errors
/// go down to here.
const LEAST: i128 = -4095;

/// Write the small numbers below zero of a function with their sign.
///
/// This comes right before [`c_convert`](super::c_convert), which writes a cast
/// where C would make something else of what is left.
pub fn c_negatives(tree: &mut Tree) {
    let stmts = (0..tree.stmt_count()).map(StmtId::new);
    let given = stmts.filter_map(|stmt| tree.given(stmt));
    let given = given.filter(|(value, ty)| tree.signed_for(*value, *ty).is_some());
    let given: Vec<_> = given.collect();
    let exprs = (0..tree.expr_count()).map(ExprId::new);
    let mut exprs: Vec<_> = exprs.filter(|expr| tree.may_sign_in(*expr)).collect();
    if given.is_empty() && exprs.is_empty() {
        return;
    }
    // Some of these are no part of the function any more. They are so few that
    // each can be asked.
    let edit = Editor::knowing(tree, Found::Places);
    exprs.retain(|expr| edit.stands(*expr));
    for (value, ty) in given {
        if edit.stands(value) {
            edit.tree.sign(value, ty);
        }
    }
    for expr in exprs {
        edit.tree.sign_in(expr);
    }
}

/// What may get a sign.
impl Tree {
    fn may_sign_in(&self, expr: ExprId) -> bool {
        let may_sign = |value, beside: ExprId| self.signed_for(value, self[beside].ty).is_some();
        match self[expr].kind {
            ExprKind::Assign(None, place, value) => may_sign(value, place),
            ExprKind::Binary(Operator::Equal | Operator::NotEqual, left, right) => {
                let mut sides = [left, right].into_iter();
                let is_cast = sides.any(|side| self.same_bits(side).is_some());
                is_cast || may_sign(left, right) || may_sign(right, left)
            }
            _ => false,
        }
    }

    /// What a statement gives back or starts a variable as, and the type of
    /// what that goes to.
    fn given(&self, stmt: StmtId) -> Option<(ExprId, Ty)> {
        match self[stmt].kind {
            StmtKind::Return(value) => Some((value?, self.gives)),
            StmtKind::Local(var) => Some((self[var].first?, self[var].ty)),
            _ => None,
        }
    }

    /// What is cast to a number of the same bits. One that is narrower than an
    /// `int` counts as one, so there the sign makes a difference.
    fn same_bits(&self, side: ExprId) -> Option<ExprId> {
        let inner = self.before_cast(side)?;
        let (bits, held) = (self.whole_bits(side), self.whole_bits(inner));
        (bits >= 32 && bits == held).then_some(inner)
    }

    /// The type with a sign of a constant, where that makes it a small number
    /// below zero, and it goes where a number just as wide does.
    fn signed_for(&self, value: ExprId, ty: Ty) -> Option<Ty> {
        let number = self.number_of(value)?;
        let bits = self.whole_bits(value);
        let is_as_wide = self.types.bare(ty).whole().map(|(bits, _)| bits) == Some(bits);
        if !is_as_wide || !matches!(bits, 32 | 64) {
            return None;
        }
        let is_below = (LEAST..0).contains(&(number - (1 << bits)));
        is_below.then(|| Ty::int(bits, true))
    }
}

impl Tree {
    /// Give a number its sign that a place is set to, or that something is
    /// compared with.
    fn sign_in(&mut self, expr: ExprId) {
        match self[expr].kind {
            ExprKind::Assign(None, place, value) => self.sign(value, self[place].ty),
            ExprKind::Binary(Operator::Equal | Operator::NotEqual, left, right) => {
                self.uncast_compared(left);
                self.uncast_compared(right);
                self.sign(left, self[right].ty);
                self.sign(right, self[left].ty);
            }
            _ => {}
        }
    }

    /// Take away the casts of a number which is asked whether it is the same as
    /// another, where that says the same without them.
    fn uncast_compared(&mut self, side: ExprId) {
        while let Some(inner) = self.same_bits(side) {
            self.put(side, inner);
        }
    }

    /// Give a constant a sign that goes where something of a type does.
    fn sign(&mut self, value: ExprId, ty: Ty) {
        if let Some(signed) = self.signed_for(value, ty) {
            self[value].ty = signed;
        }
    }
}
