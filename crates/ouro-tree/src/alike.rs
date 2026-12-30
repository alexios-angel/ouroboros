//! Parts of a tree that are written alike: whether two are, and writing one
//! once more.

use crate::tree::{
    BlockId, Callee, Expr, ExprId, ExprKind, StmtId, StmtKind, SwitchId, Tree, VarId,
};
use crate::walk::{Below, Parts};

impl Tree {
    /// Whether two expressions give one value where nothing is set between
    /// them: they are written alike, and only work something out.
    pub(crate) fn same(&self, one: ExprId, two: ExprId) -> bool {
        self.same_but(one, two, None)
    }

    /// The same, where the first variable of `alias` in the one expression
    /// stands for the second in the other.
    pub(crate) fn same_but(&self, one: ExprId, two: ExprId, alias: Option<(VarId, VarId)>) -> bool {
        // A variable that stands for another does not stand for itself.
        let is_one = |a, b| match alias {
            Some((from, to)) if a == from => b == to,
            _ => a == b,
        };
        self.are_alike(one, two, &is_one)
            && !self.any_under(one, &|part| match self[part].kind {
                ExprKind::Call(_)
                | ExprKind::List(_)
                | ExprKind::Undefined
                | ExprKind::Compound(_) => true,
                _ => self.acts(part),
            })
    }

    /// Whether a value is what a place holds.
    pub(crate) fn reads(&self, value: ExprId, place: ExprId) -> bool {
        matches!(self[value].kind, ExprKind::Read(read) if self.same(read, place))
    }

    /// Whether two expressions are written alike, where `is_one` says that of
    /// two variables.
    fn are_alike(&self, one: ExprId, two: ExprId, is_one: &impl Fn(VarId, VarId) -> bool) -> bool {
        if let (ExprKind::Var(a), ExprKind::Var(b)) = (self[one].kind, self[two].kind) {
            return is_one(a, b);
        }
        if self[one].ty != self[two].ty || !self.are_one_kind(one, two) {
            return false;
        }
        let (parts, others) = (self.parts(one), self.parts(two));
        let mut pairs = parts.iter().zip(&others);
        parts.len() == others.len() && pairs.all(|(a, b)| self.are_alike(*a, *b, is_one))
    }

    /// Whether two expressions are alike but for their parts.
    fn are_one_kind(&self, one: ExprId, two: ExprId) -> bool {
        use ExprKind::{
            Address, Assign, Binary, Call, Cast, Choose, Compound, Deref, Element, Implied,
            Intrinsic, List, Member, Read, Step, Unary, Wide,
        };
        match (self[one].kind, self[two].kind) {
            (Read(_), Read(_))
            | (Address(_), Address(_))
            | (Deref(_), Deref(_))
            | (Element(..), Element(..))
            | (Compound(_), Compound(_))
            | (Cast(_), Cast(_))
            | (Implied(_), Implied(_))
            | (Choose(..), Choose(..))
            | (List(_), List(_)) => true,
            (Binary(a, ..), Binary(b, ..)) => a == b,
            (Unary(a, _), Unary(b, _)) => a == b,
            (Assign(a, ..), Assign(b, ..)) => a == b,
            (
                Step { down, after, .. },
                Step {
                    down: b, after: a, ..
                },
            ) => (down, after) == (b, a),
            (Intrinsic(a, _), Intrinsic(b, _)) => a == b,
            (Member(_, a), Member(_, b)) => a == b,
            (Call(a), Call(b)) => {
                let (a, b) = (self[a], self[b]);
                let are_values =
                    matches!((a.callee, b.callee), (Callee::Value(_), Callee::Value(_)));
                a.pure == b.pure && (are_values || a.callee == b.callee)
            }
            (Wide(_), Wide(_)) => self.constant_of(one) == self.constant_of(two),
            (a, b) => a == b,
        }
    }

    /// Whether two statements are one that is written twice.
    pub(crate) fn is_twice(&self, one: StmtId, two: StmtId) -> bool {
        use StmtKind::{Do, Expr, For, If, Jump, Return, Switch, While};
        let is_one_kind = match (self[one].kind, self[two].kind) {
            (Expr(_), Expr(_))
            | (Jump(_), Jump(_))
            | (If(..), If(..))
            | (While(..), While(..))
            | (Do(..), Do(..)) => true,
            (Return(a), Return(b)) => a.is_some() == b.is_some(),
            (
                For { test, step, .. },
                For {
                    test: a, step: b, ..
                },
            ) => (test.is_some(), step.is_some()) == (a.is_some(), b.is_some()),
            (Switch(_, a), Switch(_, b)) => {
                let numbers = |ways: SwitchId| self[ways].arms.iter().map(|arm| &arm.numbers);
                numbers(a).eq(numbers(b))
            }
            (a, b) => a == b,
        };
        let (parts, others) = (self.below(one), self.below(two));
        let mut pairs = parts.iter().zip(&others);
        is_one_kind
            && pairs.all(|pair| match pair {
                (Below::Expr(a), Below::Expr(b)) => self.are_alike(*a, *b, &|a, b| a == b),
                (Below::First(a), Below::First(b)) => self.is_twice(*a, *b),
                (Below::Block(a), Below::Block(b)) => self.are_twice(*a, *b),
                _ => false,
            })
    }

    /// Whether two blocks are one that is written twice.
    pub(crate) fn are_twice(&self, one: BlockId, two: BlockId) -> bool {
        let mut pairs = self[one].iter().zip(&self[two]);
        self[one].len() == self[two].len() && pairs.all(|(a, b)| self.is_twice(*a, *b))
    }

    fn below(&self, stmt: StmtId) -> Parts<Below> {
        let mut found = Parts::new();
        self.each_below(stmt, |below| found.push(below));
        found
    }

    /// Write an expression once more.
    pub(crate) fn copy(&mut self, expr: ExprId) -> ExprId {
        let Expr { mut kind, ty } = self[expr];
        match &mut kind {
            ExprKind::Read(one)
            | ExprKind::Address(one)
            | ExprKind::Unary(_, one)
            | ExprKind::Cast(one)
            | ExprKind::Implied(one)
            | ExprKind::Step { place: one, .. }
            | ExprKind::Deref(one)
            | ExprKind::Member(one, _)
            | ExprKind::Compound(one) => *one = self.copy(*one),
            ExprKind::Binary(_, one, two)
            | ExprKind::Element(one, two)
            | ExprKind::Assign(_, one, two) => {
                (*one, *two) = (self.copy(*one), self.copy(*two));
            }
            ExprKind::Choose(one, two, three) => {
                (*one, *two, *three) = (self.copy(*one), self.copy(*two), self.copy(*three));
            }
            ExprKind::List(list) | ExprKind::Intrinsic(_, list) => {
                let parts = self.copy_parts(expr);
                *list = self.list(&parts);
            }
            ExprKind::Call(call) => {
                let mut call = self[*call];
                let mut parts = self.copy_parts(expr);
                if let Callee::Value(value) = &mut call.callee {
                    *value = parts.remove(0);
                }
                return self.call(call.callee, &parts, call.pure, ty);
            }
            _ => {}
        }
        self.expr(kind, ty)
    }

    fn copy_parts(&mut self, expr: ExprId) -> Parts<ExprId> {
        let parts = self.parts(expr).into_iter();
        parts.map(|part| self.copy(part)).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::small::Small;
    use crate::tree::Intrinsic;
    use crate::ty::Ty;
    use ouro_core::number::Number;

    /// Two each of some expressions that differ in no part: only those of one
    /// pair are the same.
    fn are_told_apart(small: &Small, pairs: &[[ExprId; 2]]) {
        for (at, [one, _]) in pairs.iter().enumerate() {
            for (other, [_, two]) in pairs.iter().enumerate() {
                assert_eq!(small.tree.same(*one, *two), at == other, "{at}, {other}");
            }
        }
    }

    #[test]
    fn what_differs_in_no_part_is_told_apart() {
        let mut small = Small::new(1);
        let tree = &mut small.tree;
        let place = tree.var(small.vars[0]);
        let names = ["one", "two"].map(|name| tree.texts.add(name));
        let members = names.map(|name| ExprKind::Member(place, name));
        let members = members.map(|kind| [(); 2].map(|()| tree.expr(kind, Ty::INT)));
        let read = tree.read(place);
        let computed = [Intrinsic::FromBits, Intrinsic::ToBits];
        let computed =
            computed.map(|name| [(); 2].map(|()| tree.intrinsic(name, &[read], Ty::INT)));
        let wide = [1, 2].map(|high| Number::from(high) << 64);
        let wide = wide.map(|number| [(); 2].map(|()| tree.constant(number, Ty::unsigned(128))));
        are_told_apart(&small, &[members, computed, wide].concat());
    }

    #[test]
    fn a_variable_that_stands_for_another_is_not_itself() {
        let mut small = Small::new(2);
        let [one, two] = [0, 1].map(|var| small.read(var));
        let alias = Some((small.vars[0], small.vars[1]));
        let is_same = |one, two| [None, alias].map(|alias| small.tree.same_but(one, two, alias));
        assert_eq!(is_same(one, one), [true, false]);
        assert_eq!(is_same(one, two), [false, true]);
        assert_eq!(is_same(two, two), [true, true]);
        assert_eq!(is_same(two, one), [false, false]);
    }
}
