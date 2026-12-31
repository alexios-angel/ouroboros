//! An assignment that reads the place it sets, as `x += y` or `x++`.

use crate::editor::Editor;
use crate::tree::{ExprId, ExprKind, Operator, Tree};
use crate::uses::Above;

impl Editor<'_> {
    /// Write `x = x + y` as `x += y`, and `x = x + y - z` as `x += y - z`.
    ///
    /// The second is the same in the arithmetic of whole numbers, which wrap,
    /// and not in that of floating-point ones, where each sum is rounded.
    pub(crate) fn compound(&mut self, assign: ExprId) {
        let ExprKind::Assign(None, place, value) = self.tree[assign].kind else {
            return;
        };
        let ExprKind::Binary(op, left, right) = self.tree[value].kind else {
            return;
        };
        if op.compares() || op.joins() {
            return;
        }
        let is_left = self.tree.reads(left, place);
        let is_right = || op.commutes() && self.tree.reads(right, place);
        if is_left || is_right() && self.may_trade(left, right) {
            let (read, rest) = if is_left {
                (left, right)
            } else {
                (right, left)
            };
            self.uses.set_above(read, Above::Nothing);
            self.uses.set_above(rest, Above::Expr(assign));
            self.tree[assign].kind = ExprKind::Assign(Some(op), place, rest);
        } else if let Some((sum, read, rest)) = self.first_sum(value, place) {
            // (x + a) - b is x + (a - b): the place comes out from the start
            // of the chain.
            self.uses.set_above(read, Above::Nothing);
            self.tree.count_as(value, rest);
            self.put(sum, rest);
            self.tree[assign].kind = ExprKind::Assign(Some(Operator::Add), place, value);
        }
    }

    /// The `x + a` that a chain of sums and differences begins with, and its
    /// two sides, where `x` is what a place holds.
    fn first_sum(&self, chain: ExprId, place: ExprId) -> Option<(ExprId, ExprId, ExprId)> {
        let tree = &*self.tree;
        let mut sum = chain;
        while let ExprKind::Binary(Operator::Add | Operator::Sub, left, _) = tree[sum].kind
            && matches!(tree[left].kind, ExprKind::Binary(..))
        {
            sum = left;
        }
        let ExprKind::Binary(Operator::Add, read, rest) = tree[sum].kind else {
            return None;
        };
        let is_real = tree[chain].ty.real_bits().is_some();
        (!is_real && tree.reads(read, place)).then_some((sum, read, rest))
    }

    /// Write `x += 1` as `x++`, or as `++x` where what it gives is read.
    pub(crate) fn step(&mut self, assign: ExprId) {
        let kind = self.tree[assign].kind;
        if let ExprKind::Assign(Some(op @ (Operator::Add | Operator::Sub)), place, by) = kind
            && self.tree.number_of(by) == Some(1)
        {
            self.tree[assign].kind = ExprKind::Step {
                place,
                down: op == Operator::Sub,
                after: self.stands_alone(assign),
            };
        }
    }
}

impl Tree {
    /// Have a chain of sums give a number, as one of its parts does. It may
    /// have given an address, which is no part of it any more.
    fn count_as(&mut self, mut chain: ExprId, part: ExprId) {
        let ty = self[part].ty;
        while let ExprKind::Binary(_, left, _) = self[chain].kind {
            self[chain].ty = ty;
            chain = left;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::small::Small;
    use crate::tree::{Callee, StmtKind};
    use crate::ty::Ty;
    use Operator::{Add, Both, Equal, Mul, Sub};

    /// What `a = value;` is written as, for variables of a type. The value is
    /// made of what `a`, `b` and `c` hold.
    fn written(ty: Ty, value: impl Fn(&mut Small, [ExprId; 3]) -> ExprId) -> String {
        let mut small = Small::new(3);
        for var in small.vars.clone() {
            small.tree[var].ty = ty;
        }
        let read = [0, 1, 2].map(|var| small.read(var));
        let value = value(&mut small, read);
        let place = small.tree.var(small.vars[0]);
        let assign = small.tree.assign(place, value);
        small.run([StmtKind::Expr(assign)]);
        let mut edit = Editor::new(&mut small.tree);
        edit.compound(assign);
        edit.step(assign);
        assert!(edit.uses.are_of(edit.tree));
        drop(edit);
        small.text(assign)
    }

    #[test]
    fn a_place_comes_out_of_what_it_is_set_to() {
        let sides = |op, left: usize, right: usize| {
            written(Ty::INT, |small, read| {
                small.binary(op, read[left], read[right])
            })
        };
        assert_eq!(sides(Sub, 0, 1), "a -= b");
        assert_eq!(sides(Mul, 1, 0), "a *= b");
        assert_eq!(sides(Sub, 1, 0), "a = (b - a)");
        assert_eq!(sides(Add, 1, 2), "a = (b + c)");
        assert_eq!(sides(Equal, 0, 1), "a = (a == b)");
        assert_eq!(sides(Both, 0, 1), "a = (a && b)");
    }

    #[test]
    fn a_place_comes_out_from_the_start_of_a_chain() {
        let chain = |ty, first, then| {
            written(ty, |small, [a, b, c]| {
                let sum = small.binary(first, a, b);
                small.binary(then, sum, c)
            })
        };
        assert_eq!(chain(Ty::INT, Add, Sub), "a += (b - c)");
        assert_eq!(chain(Ty::INT, Sub, Add), "a = ((a - b) + c)");
        assert_eq!(chain(Ty::INT, Mul, Add), "a = ((a * b) + c)");
        // Each sum of these is rounded.
        assert_eq!(chain(Ty::real(64), Add, Sub), "a = ((a + b) - c)");
    }

    #[test]
    fn what_is_added_to_an_address_is_a_number() {
        let mut small = Small::new(1);
        let bytes = small.tree.types.pointer(Ty::BYTE);
        small.tree[small.vars[0]].ty = bytes;
        let (read, one, two) = (small.read(0), small.number(1), small.number(2));
        let sum = small.tree.binary(Add, read, one, bytes);
        let chain = small.tree.binary(Add, sum, two, bytes);
        let place = small.tree.var(small.vars[0]);
        let assign = small.tree.assign(place, chain);
        small.run([StmtKind::Expr(assign)]);
        Editor::new(&mut small.tree).compound(assign);
        assert_eq!(small.text(assign), "a += (1 + 2)");
        let types = [chain, sum].map(|part| small.tree[part].ty);
        assert_eq!(types, [small.tree[two].ty; 2]);
    }

    #[test]
    fn a_side_that_changes_the_place_stays_before_it() {
        let called = |small: &mut Small, [a, ..]: [ExprId; 3]| {
            let callee = Callee::Function(16);
            let call = small.tree.call(callee, &[], false, Ty::INT);
            small.binary(Add, call, a)
        };
        assert_eq!(written(Ty::INT, called), "a += ?");
        let set = |small: &mut Small, [a, ..]: [ExprId; 3]| {
            let set = small.set(0, 1);
            small.binary(Add, set, a)
        };
        assert_eq!(written(Ty::INT, set), "a = (a = b + a)");
    }

    #[test]
    fn one_more_is_a_step() {
        let sum = |op, number| {
            written(Ty::INT, |small, [a, ..]| {
                let number = small.number(number);
                small.binary(op, a, number)
            })
        };
        assert_eq!(sum(Add, 1), "a++");
        assert_eq!(sum(Sub, 1), "a--");
        assert_eq!(sum(Add, 2), "a += 2");
        assert_eq!(sum(Mul, 1), "a *= 1");
    }

    #[test]
    fn a_step_that_is_read_gives_what_the_place_holds_then() {
        let mut small = Small::new(2);
        let (read, one) = (small.read(0), small.number(1));
        let sum = small.binary(Add, read, one);
        let place = small.tree.var(small.vars[0]);
        let inner = small.tree.assign(place, sum);
        let place = small.tree.var(small.vars[1]);
        let outer = small.tree.assign(place, inner);
        small.run([StmtKind::Expr(outer)]);
        let mut edit = Editor::new(&mut small.tree);
        edit.compound(inner);
        edit.step(inner);
        drop(edit);
        assert_eq!(small.text(outer), "b = ++a");
    }
}
