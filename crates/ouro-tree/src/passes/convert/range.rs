//! How large a number can be, which tells whether C may work it out in a wider
//! type than its own.

use ouro_core::number::Number;

use super::Convert;
use super::operators::Operation;
use crate::tree::{ExprId, ExprKind, Operator, Tree, VarId};
use crate::ty::Ty;

impl Convert<'_> {
    /// Whether a value is known not to be below zero.
    pub fn is_positive(&self, value: ExprId) -> bool {
        let ty = self.tree.types.number(self.tree[value].ty);
        // The bits of a number below zero are more than those of any other.
        let largest = Number::from(ty.largest());
        let number = self.tree.constant_of(value);
        !ty.is_signed() || number.is_some_and(|number| number <= largest)
    }

    /// Whether a type can hold every number that a value can be.
    pub fn holds(&self, ty: Ty, value: ExprId) -> bool {
        let number = |ty| self.tree.types.number(ty);
        let (own, wanted) = (number(self.tree[value].ty), number(ty));
        let is_narrow = own.bits() <= wanted.bits();
        wanted.keeps_every(own) || own.is_signed() && self.is_positive(value) && is_narrow
    }

    /// Whether a sum, a difference or a product of two numbers that are not
    /// below zero is never one that its type cannot hold, as `32 - n` of an `n`
    /// below 32.
    pub fn stays_within(&self, operation: Operation) -> bool {
        let [left, right] = operation.sides;
        let (one, other) = (self.most(left), self.most(right));
        let most = match operation.op {
            Operator::Add => one.checked_add(other),
            Operator::Mul => one.checked_mul(other),
            _ => {
                let least = self.tree.constant_of(left).map_or(0, |_| one);
                (other <= least).then_some(one)
            }
        };
        most.is_some_and(|most| most <= self.tree.types.number(operation.ty).largest())
    }

    /// The largest number that an expression can give which is never below
    /// zero.
    fn most(&self, value: ExprId) -> u128 {
        let top = self.tree.types.number(self.tree[value].ty).largest();
        let known = match self.tree[value].kind {
            ExprKind::Const(_) | ExprKind::Wide(_) => {
                let number = self.tree.constant_of(value).unwrap_or_default();
                return u128::try_from(number).unwrap_or(u128::MAX);
            }
            ExprKind::Binary(Operator::And, _, mask) => self.above(mask, 0),
            ExprKind::Binary(Operator::Rem, _, by) => self.above(by, 1),
            ExprKind::Read(place) => self.start_of(place).map(|start| self.most(start)),
            _ => None,
        };
        known.map_or(top, |known| known.min(top))
    }

    /// How far a constant is above a number. None where it is below it.
    fn above(&self, constant: ExprId, least: i128) -> Option<u128> {
        let number = self.tree.number_of(constant)?;
        u128::try_from(number - least).ok()
    }

    /// What a variable that is only read was set to where it was declared, if
    /// that is a whole number without a sign.
    fn start_of(&self, place: ExprId) -> Option<ExprId> {
        let ExprKind::Var(var) = self.tree[place].kind else {
            return None;
        };
        let first = self.tree[var].first?;
        let (_, signed) = self.tree.types.bare(self.tree[first].ty).whole()?;
        (!signed && !self.is_changed(var)).then_some(first)
    }

    fn is_changed(&self, var: VarId) -> bool {
        self.changed.get_or_init(|| changed(self.tree))[var.index()]
    }
}

/// Whether anything but a read is made of each variable, by its number.
fn changed(tree: &Tree) -> Vec<bool> {
    let mut found = vec![false; tree.var_count()];
    let is_read = |expr: &ExprId| matches!(tree[*expr].kind, ExprKind::Read(_));
    let others = tree.all_exprs().into_iter().filter(|expr| !is_read(expr));
    for part in others.flat_map(|expr| tree.parts(expr)) {
        if let ExprKind::Var(var) = tree[part].kind {
            found[var.index()] = true;
        }
    }
    found
}
