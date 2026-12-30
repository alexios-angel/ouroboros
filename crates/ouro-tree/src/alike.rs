//! Expressions that are written alike.

use crate::tree::{Callee, ExprId, ExprKind, Tree};

impl Tree {
    /// Whether two expressions give one value where nothing is set between
    /// them: they are written alike, and only work something out.
    pub(crate) fn same(&self, one: ExprId, two: ExprId) -> bool {
        self.are_alike(one, two)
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

    /// Whether two expressions are written alike.
    fn are_alike(&self, one: ExprId, two: ExprId) -> bool {
        if self[one].ty != self[two].ty || !self.are_one_kind(one, two) {
            return false;
        }
        let (parts, others) = (self.parts(one), self.parts(two));
        let mut pairs = parts.iter().zip(&others);
        parts.len() == others.len() && pairs.all(|(a, b)| self.are_alike(*a, *b))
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
}
