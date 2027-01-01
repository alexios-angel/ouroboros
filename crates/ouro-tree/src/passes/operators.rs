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
use crate::uses::{Above, Found};

/// Write the expressions of a function by the operators that say more.
pub fn operators(tree: &mut Tree) {
    let edit = Editor::knowing(tree, Found::Places);
    let done = vec![false; edit.tree.expr_count()];
    let mut pass = Operators {
        edit,
        turn: 0,
        done,
    };
    let mut assigns = Vec::new();
    for at in 0..pass.done.len() {
        let expr = ExprId::new(at);
        pass.turn = at;
        pass.go_over(expr);
        if matches!(pass.edit.tree[expr].kind, ExprKind::Assign(..)) {
            assigns.push(expr);
        }
    }
    // These compare what they set with all that is in a value, so they come last.
    let mut edit = pass.edit;
    for assign in assigns {
        if edit.stands(assign) {
            edit.compound(assign);
            edit.step(assign);
        }
    }
    edit.keep();
}

/// A function while its expressions are gone over, each after its parts: from
/// the first that was made to the last, as nearly all were made in that order.
struct Operators<'t> {
    edit: Editor<'t>,
    /// The number of the expression whose turn it is.
    turn: usize,
    /// Which were gone over, as something before them waits for them.
    done: Vec<bool>,
}

impl Operators<'_> {
    fn go_over(&mut self, expr: ExprId) {
        if std::mem::replace(&mut self.done[expr.index()], true) {
            return;
        }
        match self.edit.tree[expr].kind {
            ExprKind::Choose(test, then, other) => {
                self.wait_for([test, then, other]);
                self.edit.join_choice(expr, test, [then, other]);
            }
            ExprKind::Unary(Prefix::IsFalse, truth) => {
                self.wait_for([truth]);
                self.edit.turn_over(expr, truth);
            }
            ExprKind::Binary(_, left, right) => {
                self.wait_for([left, right]);
                self.edit.tree.turn_around(expr);
                self.edit.step_first(expr);
                self.edit.ask_truth(expr);
            }
            ExprKind::Cast(inner) | ExprKind::Implied(inner) => {
                self.wait_for([inner]);
                self.edit.cast_once(expr, inner);
            }
            ExprKind::Deref(address) => {
                self.wait_for([address]);
                self.edit.index(expr, address);
            }
            _ => {}
        }
    }

    /// Go over the parts of an expression whose turn has not come yet.
    fn wait_for<const N: usize>(&mut self, parts: [ExprId; N]) {
        for part in parts {
            if (self.turn + 1..self.done.len()).contains(&part.index()) {
                self.go_over(part);
            }
        }
    }
}

/// Truths.
impl Editor<'_> {
    /// Write a choice between a truth `u` and 0 or 1 as `&&` or `||`, which
    /// work `u` out exactly when the choice would. It is made a number again
    /// where `u` was one.
    fn join_choice(&mut self, choice: ExprId, test: ExprId, arms: [ExprId; 2]) {
        let is_first = self.tree.number_of(arms[0]).is_some();
        let [constant, given] = if is_first { arms } else { [arms[1], arms[0]] };
        let op = match self.tree.number_of(constant) {
            Some(0) => Operator::Both,
            Some(1) => Operator::Either,
            _ => return,
        };
        let Some(truth) = self.tree.truth_in(given) else {
            return;
        };
        if !self.stands(choice) {
            return;
        }
        // `t ? 0 : u` and `t ? u : 1` work `u` out where `t` does not hold.
        let left = if is_first == (op == Operator::Both) {
            self.negated(test)
        } else {
            test
        };
        let joined = self.tree.binary(op, left, truth, Ty::BOOL);
        if given == truth {
            self.put(choice, joined);
        } else {
            self.hold_parts(joined);
            self.tree[choice].kind = ExprKind::Cast(joined);
            self.hold_parts(choice);
        }
    }

    /// Take a `!` into the operator that it turns over, where that makes no
    /// other: `!(a < b || !c)` is `a >= b && c`.
    fn turn_over(&mut self, expr: ExprId, truth: ExprId) {
        let is_binary = matches!(self.tree[truth].kind, ExprKind::Binary(..));
        if is_binary && self.tree.turns_freely(truth) && self.stands(expr) {
            let turned = self.negated(truth);
            self.put(expr, turned);
        }
    }

    /// Write a truth that is compared with 0 as the truth, and a choice with 0
    /// that is as `&&` or `||`.
    fn ask_truth(&mut self, expr: ExprId) {
        let ExprKind::Binary(op, left, zero) = self.tree[expr].kind else {
            return;
        };
        let is_equality = matches!(op, Operator::Equal | Operator::NotEqual);
        if !is_equality || self.tree.number_of(zero) != Some(0) {
            return;
        }
        if let Some(truth) = self.tree.truth_in(left)
            && self.stands(expr)
        {
            let asked = if op == Operator::Equal {
                self.negated(truth)
            } else {
                truth
            };
            self.put(expr, asked);
        } else if let ExprKind::Choose(test, then, other) = self.tree[left].kind {
            self.ask_choice(expr, test, [then, other]);
        }
    }

    /// Write `(t ? x : 0) != 0` as `t && x != 0` and `(t ? x : 0) == 0` as
    /// `!t || x == 0`, and the same with the arms the other way round: each
    /// works `x` out exactly when the choice would.
    fn ask_choice(&mut self, expr: ExprId, test: ExprId, arms: [ExprId; 2]) {
        let ExprKind::Binary(op, _, zero) = self.tree[expr].kind else {
            return;
        };
        let [is_first, is_last] = arms.map(|arm| self.tree.number_of(arm) == Some(0));
        if !(is_first || is_last) || !self.stands(expr) {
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
        let asked = arms[usize::from(!is_last)];
        let right = self.tree.binary(op, asked, zero, Ty::BOOL);
        self.hold_parts(right);
        self.tree[expr].kind = ExprKind::Binary(joins, left, right);
        self.hold_parts(expr);
    }

    /// The opposite of a truth, made as [`Tree::negated`] does.
    fn negated(&mut self, truth: ExprId) -> ExprId {
        let made = self.tree.negated(truth);
        self.hold_joined(made);
        made
    }

    /// Say where the parts of a truth stand, and those of all that it joins.
    fn hold_joined(&mut self, truth: ExprId) {
        self.hold_parts(truth);
        if let ExprKind::Binary(op, left, right) = self.tree[truth].kind
            && op.joins()
        {
            self.hold_joined(left);
            self.hold_joined(right);
        }
    }
}

impl Tree {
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
}

/// Other operators.
impl Editor<'_> {
    /// Write `p++ + 1` as `++p`, and `p-- - 1` as `--p`.
    fn step_first(&mut self, sum: ExprId) {
        let tree = &*self.tree;
        let ExprKind::Binary(op, step, one) = tree[sum].kind else {
            return;
        };
        let ExprKind::Step {
            place,
            down,
            after: true,
        } = tree[step].kind
        else {
            return;
        };
        let steps_so = op == if down { Operator::Sub } else { Operator::Add };
        let is_same = tree.number_of(one) == Some(1) && tree[sum].ty == tree[step].ty;
        if steps_so && is_same && self.stands(sum) {
            let after = false;
            self.tree[sum].kind = ExprKind::Step { place, down, after };
            self.hold_parts(sum);
        }
    }

    /// Write a cast of a cast as one where converting straight gives the same,
    /// and as none where the value is of that type already.
    fn cast_once(&mut self, cast: ExprId, middle: ExprId) {
        let tree = &*self.tree;
        let Some(value) = tree.before_cast(middle) else {
            return;
        };
        let (own, ty) = (tree.types.bare(tree[value].ty), tree[cast].ty);
        if !own.goes_straight(tree[middle].ty, ty) || !self.stands(cast) {
            return;
        }
        if own == ty {
            self.put(cast, value);
        } else if let ExprKind::Cast(inner) | ExprKind::Implied(inner) = &mut self.tree[cast].kind {
            *inner = value;
            self.uses.set_above(value, Above::Expr(cast));
        }
    }

    /// Write `*(p + i)` as `p[i]`, for a whole number `i`: what that is added
    /// to is the address.
    fn index(&mut self, place: ExprId, address: ExprId) {
        if let ExprKind::Binary(Operator::Add, base, index) = self.tree[address].kind
            && self.tree[index].ty.whole().is_some()
            && self.stands(place)
        {
            self.tree[place].kind = ExprKind::Element(base, index);
            self.hold_parts(place);
        }
    }
}
