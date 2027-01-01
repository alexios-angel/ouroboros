//! Leaves out the casts that C makes without being told.
//!
//! The tree has every cast written out. C makes many of them by itself: of
//! what is set to a place or given back, and of the narrower side of an
//! operator. Such a cast becomes an [`Implied`](ExprKind::Implied) one, which
//! is not written. The cast of an index goes altogether where it keeps the
//! number, and that of an argument of `printf` where as much of it is read
//! without it.

use ouro_library::Function;

use crate::around::Around;
use crate::editor::Editor;
use crate::tree::{Call, CallId, Expr, ExprId, ExprKind, Operator, StmtKind, Tree};
use crate::ty::Ty;
use crate::uses::{Above, Found};

/// Leave out the casts of a function that C makes by itself.
///
/// Where C would make something else of what is left, the last pass,
/// [`c_convert`](super::c_convert), writes a cast again.
pub fn c_casts(tree: &mut Tree, around: &dyn Around) {
    let mut edit = Editor::knowing(tree, Found::Places);
    for at in 0..edit.tree.expr_count() {
        edit.uncast(ExprId::new(at), around);
    }
    edit.keep();
}

/// Whether C makes both sides of an operator numbers of one type before it
/// works it out.
const fn is_converted(op: Operator) -> bool {
    !op.joins() && !matches!(op, Operator::Left | Operator::Right)
}

impl Editor<'_> {
    /// Leave out an expression that is a cast where C makes it by itself, and
    /// those of what a call is handed.
    fn uncast(&mut self, expr: ExprId, around: &dyn Around) {
        match self.tree[expr].kind {
            ExprKind::Cast(_) | ExprKind::Implied(_) if self.is_index(expr) => {
                self.uncast_index(expr);
            }
            ExprKind::Cast(inner) | ExprKind::Implied(inner) => self.imply(expr, inner),
            ExprKind::Call(call) => self.uncast_formatted(expr, call, around),
            _ => {}
        }
    }

    /// Whether an expression says which element of an array is meant.
    fn is_index(&self, expr: ExprId) -> bool {
        let Above::Expr(user) = self.uses.above(expr) else {
            return false;
        };
        matches!(self.tree[user].kind, ExprKind::Element(_, index) if index == expr)
    }

    /// Have a value be cast without a word of it, where its own cast is to the
    /// type that C makes of it or to one on the way there that changes nothing.
    fn imply(&mut self, cast: ExprId, inner: ExprId) {
        let Some(ty) = self.made_unasked(cast) else {
            return;
        };
        let from = self.tree.types.bare(self.tree[inner].ty);
        if from.goes_straight(self.tree[cast].ty, ty) && self.stands(cast) {
            let kind = ExprKind::Implied(inner);
            self.tree.reword(cast, Expr { kind, ty });
        }
    }

    /// The type that C makes of what a cast gives, by where that stands.
    fn made_unasked(&self, cast: ExprId) -> Option<Ty> {
        let tree = &*self.tree;
        let user = match self.uses.above(cast) {
            Above::Expr(user) => user,
            Above::Stmt(stmt) => {
                let is_given = matches!(tree[stmt].kind, StmtKind::Return(_));
                return is_given.then_some(tree.gives);
            }
            Above::Nothing => return None,
        };
        match tree[user].kind {
            ExprKind::Assign(None, place, _) => Some(tree[place].ty),
            ExprKind::Assign(Some(op), place, _) if is_converted(op) => {
                tree.widened_beside(cast, place)
            }
            ExprKind::Binary(op, left, right) if is_converted(op) => {
                let other = if left == cast { right } else { left };
                let ExprKind::Read(place) = tree[other].kind else {
                    return None;
                };
                tree.widened_beside(cast, place)
            }
            _ => None,
        }
    }

    /// Take away the casts of an index that keep its number.
    fn uncast_index(&mut self, index: ExprId) {
        while let Some(inner) = self.tree.before_cast(index)
            && self.tree.is_held(inner, self.tree[index].ty)
            && self.stands(index)
        {
            self.put(index, inner);
        }
    }

    /// Take away the casts of what a function of the `printf` family is handed
    /// after its format, where it reads as many bits without them.
    fn uncast_formatted(&mut self, expr: ExprId, call: CallId, around: &dyn Around) {
        let tree = &*self.tree;
        let Call {
            callee, arguments, ..
        } = tree[call];
        let name = callee.library(&tree.texts, around);
        let format = name.and_then(ouro_library::function);
        let format = format.and_then(Function::format_at);
        let read = format.and_then(|at| tree.formatted(arguments, at, around.widths()));
        let read = read.filter(|_| self.stands(expr));
        for (at, bits) in read.into_iter().flatten().enumerate() {
            // A call may hand over fewer than its format asks for.
            let value = self.tree.listed(arguments).get(at).copied();
            if let (Some(value), Some(bits)) = (value, bits) {
                self.uncast_read(value, bits);
            }
        }
    }

    /// Take away the casts of an argument of which so many bits are read: C
    /// hands over a number that is narrower than an `int` as one.
    fn uncast_read(&mut self, value: ExprId, bits: u32) {
        let whole = |ty: Ty| ty.whole().map(|(bits, _)| bits);
        while let Some(inner) = self.tree.before_cast(value)
            && whole(self.tree[inner].ty).map(|own| own.max(32)) == Some(bits)
            && whole(self.tree[value].ty) >= Some(bits)
        {
            self.put(value, inner);
        }
    }
}

impl Tree {
    /// The type of a cast that an operator has beside what a place holds, where
    /// that is the place's own and a wider one than what is cast has: C widens it
    /// so.
    fn widened_beside(&self, cast: ExprId, place: ExprId) -> Option<Ty> {
        let ty = self[cast].ty;
        let inner = self.before_cast(cast)?;
        let from = self.types.bare(self[inner].ty);
        let is_wider = from.bits() < ty.bits() && ty.bits() >= Some(32);
        (is_wider && self[place].ty == ty).then_some(ty)
    }

    /// Whether a type holds the whole number that a value is, as it holds
    /// every one of the value's own type, or every one below a mask.
    fn is_held(&self, value: ExprId, ty: Ty) -> bool {
        let own = self.types.bare(self[value].ty);
        let mask = match self[value].kind {
            ExprKind::Binary(Operator::And, _, mask) => self.number_of(mask),
            _ => None,
        };
        let most = mask.and_then(|mask| u128::try_from(mask).ok());
        ty.keeps_every(own)
            || own.whole().is_some() && most.is_some_and(|most| most <= ty.largest())
    }
}
