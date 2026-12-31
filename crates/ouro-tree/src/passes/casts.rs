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
use crate::tree::{Call, CallId, Expr, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree};
use crate::ty::Ty;

/// Leave out the casts of a function that C makes by itself.
///
/// Where C would make something else of what is left, the last pass,
/// [`c_convert`](super::c_convert), writes a cast again.
pub fn c_casts(tree: &mut Tree, around: &dyn Around) {
    let edit = Editor::new(tree);
    for stmt in edit.uses.stmts() {
        edit.tree.uncast_given(*stmt);
    }
    for expr in edit.uses.exprs() {
        edit.tree.uncast_in(*expr, around);
    }
}

/// Whether C makes both sides of an operator numbers of one type before it
/// works it out.
const fn is_converted(op: Operator) -> bool {
    !op.joins() && !matches!(op, Operator::Left | Operator::Right)
}

impl Tree {
    /// Leave out the cast of what a statement gives back.
    fn uncast_given(&mut self, stmt: StmtId) {
        if let StmtKind::Return(Some(value)) = self[stmt].kind {
            self.imply(value, self.gives);
        }
    }

    /// Leave out the casts of what stands right in an expression.
    fn uncast_in(&mut self, expr: ExprId, around: &dyn Around) {
        match self[expr].kind {
            ExprKind::Assign(None, place, value) => self.imply(value, self[place].ty),
            ExprKind::Assign(Some(op), place, value) if is_converted(op) => {
                self.imply_beside(value, place);
            }
            ExprKind::Binary(op, left, right) if is_converted(op) => {
                self.imply_side(left, right);
                self.imply_side(right, left);
            }
            ExprKind::Element(_, index) => self.uncast_index(index),
            ExprKind::Call(call) => self.uncast_formatted(call, around),
            _ => {}
        }
    }

    /// Have a value be cast to a type without a word of it, where its own cast
    /// is to that type or one on the way to it that changes nothing.
    fn imply(&mut self, value: ExprId, ty: Ty) {
        let Some(inner) = self.before_cast(value) else {
            return;
        };
        let from = self.types.bare(self[inner].ty);
        if from.goes_straight(self[value].ty, ty) {
            let kind = ExprKind::Implied(inner);
            self.reword(value, Expr { kind, ty });
        }
    }

    /// The same for a value that an operator has beside what a place holds:
    /// where it is cast to a wider number of just that type, C widens it so.
    fn imply_beside(&mut self, value: ExprId, place: ExprId) {
        let ty = self[value].ty;
        let is_wider = self.before_cast(value).is_some_and(|inner| {
            let from = self.types.bare(self[inner].ty);
            from.bits() < ty.bits() && ty.bits() >= Some(32)
        });
        if is_wider && self[place].ty == ty {
            self.imply(value, ty);
        }
    }

    /// The same for one side of an operator, where the other is what a place
    /// holds.
    fn imply_side(&mut self, side: ExprId, other: ExprId) {
        if let ExprKind::Read(place) = self[other].kind {
            self.imply_beside(side, place);
        }
    }

    /// Take away the casts of an index that keep its number.
    fn uncast_index(&mut self, index: ExprId) {
        while let Some(inner) = self.before_cast(index)
            && self.is_held(inner, self[index].ty)
        {
            self.put(index, inner);
        }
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

    /// Take away the casts of what a function of the `printf` family is handed
    /// after its format, where it reads as many bits without them.
    fn uncast_formatted(&mut self, call: CallId, around: &dyn Around) {
        let Call {
            callee, arguments, ..
        } = self[call];
        let name = callee.library(&self.texts, around);
        let format = name.and_then(ouro_library::function);
        let format = format.and_then(Function::format_at);
        let read = format.and_then(|at| self.formatted(arguments, at, around.widths()));
        for (at, bits) in read.into_iter().flatten().enumerate() {
            // A call may hand over fewer than its format asks for.
            let value = self.listed(arguments).get(at).copied();
            if let (Some(value), Some(bits)) = (value, bits) {
                self.uncast_read(value, bits);
            }
        }
    }

    /// Take away the casts of an argument of which so many bits are read: C
    /// hands over a number that is narrower than an `int` as one.
    fn uncast_read(&mut self, value: ExprId, bits: u32) {
        let whole = |ty: Ty| ty.whole().map(|(bits, _)| bits);
        while let Some(inner) = self.before_cast(value)
            && whole(self[inner].ty).map(|own| own.max(32)) == Some(bits)
            && whole(self[value].ty) >= Some(bits)
        {
            self.put(value, inner);
        }
    }
}
