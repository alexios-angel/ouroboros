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

/// The least number that is written so: the numbers that Linux has for errors
/// go down to here.
const LEAST: i128 = -4095;

/// Write the small numbers below zero of a function with their sign.
///
/// This comes right before [`c_convert`](super::c_convert), which writes a cast
/// where C would make something else of what is left.
pub fn c_negatives(tree: &mut Tree) {
    let edit = Editor::new(tree);
    for stmt in edit.uses.stmts() {
        edit.tree.sign_given(*stmt);
    }
    for expr in edit.uses.exprs() {
        edit.tree.sign_beside(*expr);
    }
}

impl Tree {
    /// Give the number that a statement gives back its sign, or the one that it
    /// starts a variable as.
    fn sign_given(&mut self, stmt: StmtId) {
        let given = match self[stmt].kind {
            StmtKind::Return(value) => value.map(|value| (value, self.gives)),
            StmtKind::Local(var) => self[var].first.map(|first| (first, self[var].ty)),
            _ => None,
        };
        if let Some((value, ty)) = given {
            self.sign(value, ty);
        }
    }

    /// Give a number its sign that a place is set to, or that something is
    /// compared with.
    fn sign_beside(&mut self, expr: ExprId) {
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

    /// Take away the casts that keep the bits of a number which is asked
    /// whether it is the same as another. One that is narrower than an `int`
    /// counts as one, so there the sign makes a difference.
    fn uncast_compared(&mut self, side: ExprId) {
        while let Some(inner) = self.before_cast(side)
            && self.whole_bits(side) >= 32
            && self.whole_bits(side) == self.whole_bits(inner)
        {
            self.put(side, inner);
        }
    }

    /// Give a constant a sign, where that makes it a small number below zero,
    /// and it goes where a number just as wide does.
    fn sign(&mut self, value: ExprId, ty: Ty) {
        let bits = self.whole_bits(value);
        let is_as_wide = self.types.bare(ty).whole().map(|(bits, _)| bits) == Some(bits);
        if !is_as_wide || !matches!(bits, 32 | 64) {
            return;
        }
        let below = self.number_of(value).map(|number| number - (1 << bits));
        if below.is_some_and(|below| (LEAST..0).contains(&below)) {
            self[value].ty = Ty::int(bits, true);
        }
    }
}
