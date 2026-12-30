//! Writes the operators that C has where they say more than what stands there.
//!
//! | There                     | Written              |
//! |---------------------------|----------------------|
//! | `x = x + y`, `x = x + 1`  | `x += y`, `x++`      |
//! | `p++ + 1`                 | `++p`                |
//! | `t ? u : 0`, `t ? 1 : u`  | `t && u`, `t \|\| u` |
//! | `(t ? x : 0) != 0`        | `t && x != 0`        |
//! | `(int)(a < b) != 0`       | `a < b`              |
//! | `!(a < b)`                | `a >= b`             |
//! | `1 < x`                   | `x > 1`              |
//! | `(int)(long)x`            | `(int)x`             |
//! | `*(p + i)`                | `p[i]`               |
//!
//! After rev.ng's Clift transforms, read for their ideas. None of their code
//! is here.

use crate::editor::Editor;
use crate::tree::{ExprId, ExprKind, Operator, Prefix, Tree};
use crate::ty::Ty;

/// Write the expressions of a function by the operators that say more.
pub fn operators(tree: &mut Tree) {
    let mut edit = Editor::new(tree);
    // Each comes after its parts, so what was made of those counts for it. Only
    // assignments are asked where they stand, and by then none was moved.
    for expr in edit.tree.all_exprs() {
        match edit.tree[expr].kind {
            ExprKind::Assign(..) => {
                edit.compound(expr);
                edit.step(expr);
            }
            ExprKind::Choose(test, then, other) => {
                edit.tree.join_choice(expr, test, [then, other]);
            }
            ExprKind::Unary(Prefix::IsFalse, truth) => edit.tree.turn_over(expr, truth),
            ExprKind::Binary(..) => {
                edit.tree.turn_around(expr);
                edit.tree.step_first(expr);
                edit.tree.ask_truth(expr);
            }
            ExprKind::Cast(inner) | ExprKind::Implied(inner) => edit.tree.cast_once(expr, inner),
            ExprKind::Deref(address) => edit.tree.index(expr, address),
            _ => {}
        }
    }
}

/// Truths.
impl Tree {
    /// The truth that a value is, by itself or made a whole number.
    fn truth_in(&self, value: ExprId) -> Option<ExprId> {
        let inner = self.before_cast(value);
        let truth = inner.filter(|_| self.whole_bits(value) > 1);
        Some(truth.unwrap_or(value)).filter(|truth| self.is_truth(*truth))
    }

    /// Write a choice between a truth `u` and 0 or 1 as `&&` or `||`, which
    /// work `u` out exactly when the choice would. It is made a number again
    /// where `u` was one.
    fn join_choice(&mut self, choice: ExprId, test: ExprId, arms: [ExprId; 2]) {
        let is_first = self.number_of(arms[0]).is_some();
        let [constant, given] = if is_first { arms } else { [arms[1], arms[0]] };
        let op = match self.number_of(constant) {
            Some(0) => Operator::Both,
            Some(1) => Operator::Either,
            _ => return,
        };
        let Some(truth) = self.truth_in(given) else {
            return;
        };
        // `t ? 0 : u` and `t ? u : 1` work `u` out where `t` does not hold.
        let left = if is_first == (op == Operator::Both) {
            self.negated(test)
        } else {
            test
        };
        let joined = self.binary(op, left, truth, Ty::BOOL);
        if given == truth {
            self.put(choice, joined);
        } else {
            self[choice].kind = ExprKind::Cast(joined);
        }
    }

    /// Take a `!` into the operator that it turns over, where that makes no
    /// other: `!(a < b || !c)` is `a >= b && c`.
    fn turn_over(&mut self, expr: ExprId, truth: ExprId) {
        if matches!(self[truth].kind, ExprKind::Binary(..)) && self.turns_freely(truth) {
            let turned = self.negated(truth);
            self.put(expr, turned);
        }
    }

    /// Whether [`Self::negated`] makes no `!` of a truth.
    fn turns_freely(&self, truth: ExprId) -> bool {
        match self[truth].kind {
            ExprKind::Unary(op, _) => op == Prefix::IsFalse,
            ExprKind::Binary(op, left, right) if op.joins() => {
                self.turns_freely(left) && self.turns_freely(right)
            }
            ExprKind::Binary(op, left, _) => op.compares() && !self.is_real(left),
            _ => false,
        }
    }

    /// Write a truth that is compared with 0 as the truth, and a choice with 0
    /// that is as `&&` or `||`.
    fn ask_truth(&mut self, expr: ExprId) {
        let ExprKind::Binary(op, left, zero) = self[expr].kind else {
            return;
        };
        let is_equality = matches!(op, Operator::Equal | Operator::NotEqual);
        if !is_equality || self.number_of(zero) != Some(0) {
            return;
        }
        if let Some(truth) = self.truth_in(left) {
            let asked = if op == Operator::Equal {
                self.negated(truth)
            } else {
                truth
            };
            self.put(expr, asked);
        } else if let ExprKind::Choose(test, then, other) = self[left].kind {
            self.ask_choice(expr, test, [then, other]);
        }
    }

    /// Write `(t ? x : 0) != 0` as `t && x != 0` and `(t ? x : 0) == 0` as
    /// `!t || x == 0`, and the same with the arms the other way round: each
    /// works `x` out exactly when the choice would.
    fn ask_choice(&mut self, expr: ExprId, test: ExprId, arms: [ExprId; 2]) {
        let ExprKind::Binary(op, _, zero) = self[expr].kind else {
            return;
        };
        let [is_first, is_last] = arms.map(|arm| self.number_of(arm) == Some(0));
        if !is_first && !is_last {
            return;
        }
        let joins = if op == Operator::NotEqual {
            Operator::Both
        } else {
            Operator::Either
        };
        let left = if is_last == (joins == Operator::Both) {
            test
        } else {
            self.negated(test)
        };
        let right = self.binary(op, arms[usize::from(!is_last)], zero, Ty::BOOL);
        self[expr].kind = ExprKind::Binary(joins, left, right);
    }
}

/// Other operators.
impl Tree {
    /// Write `1 < x` as `x > 1`: a reader looks for the number on the right.
    fn turn_around(&mut self, expr: ExprId) {
        let ExprKind::Binary(op, left, right) = self[expr].kind else {
            return;
        };
        let is_number = |side| self.constant_of(side).is_some() && !self.is_real(side);
        if let Some(op) = op.turned_around()
            && is_number(left)
            && !is_number(right)
        {
            self[expr].kind = ExprKind::Binary(op, right, left);
        }
    }

    /// Write `p++ + 1` as `++p`, and `p-- - 1` as `--p`.
    fn step_first(&mut self, sum: ExprId) {
        let ExprKind::Binary(op, step, one) = self[sum].kind else {
            return;
        };
        let ExprKind::Step {
            place,
            down,
            after: true,
        } = self[step].kind
        else {
            return;
        };
        let steps_so = op == if down { Operator::Sub } else { Operator::Add };
        if steps_so && self.number_of(one) == Some(1) && self[sum].ty == self[step].ty {
            let after = false;
            self[sum].kind = ExprKind::Step { place, down, after };
        }
    }

    /// Write a cast of a cast as one where converting straight gives the same,
    /// and as none where the value is of that type already.
    fn cast_once(&mut self, cast: ExprId, middle: ExprId) {
        let Some(value) = self.before_cast(middle) else {
            return;
        };
        let (own, ty) = (self.types.bare(self[value].ty), self[cast].ty);
        if !own.goes_straight(self[middle].ty, ty) {
            return;
        }
        if own == ty {
            self.put(cast, value);
        } else if let ExprKind::Cast(inner) | ExprKind::Implied(inner) = &mut self[cast].kind {
            *inner = value;
        }
    }

    /// Write `*(p + i)` as `p[i]`, for a whole number `i`: what that is added
    /// to is the address.
    fn index(&mut self, place: ExprId, address: ExprId) {
        if let ExprKind::Binary(Operator::Add, base, index) = self[address].kind
            && self[index].ty.whole().is_some()
        {
            self[place].kind = ExprKind::Element(base, index);
        }
    }
}
