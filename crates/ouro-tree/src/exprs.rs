//! What several passes ask of an expression, and how a truth is turned over.

use crate::raise::Around;
use crate::text::Texts;
use crate::tree::{Callee, Expr, ExprId, ExprKind, Prefix, Tree, VarId};
use crate::ty::Ty;

impl Callee {
    /// The name of the library function that is called. None where it is one
    /// of the program's own, or what a value is the address of.
    #[must_use]
    pub fn library<'a>(self, texts: &'a Texts, around: &'a dyn Around) -> Option<&'a str> {
        match self {
            Self::Named(name) => Some(texts.get(name)),
            Self::Function(address) => around.library(address),
            Self::Value(_) => None,
        }
    }
}

impl Tree {
    /// How many bits a whole number has, or the one a place holds, by whatever
    /// name its type goes. 0 for anything else.
    #[must_use]
    pub fn whole_bits(&self, expr: ExprId) -> u32 {
        let bare = self.types.bare(self[expr].ty);
        bare.whole().map_or(0, |(bits, _)| bits)
    }

    /// Whether working an expression out does nothing but give a value, so
    /// that nobody can tell whether it is done.
    #[must_use]
    pub fn is_idle(&self, expr: ExprId) -> bool {
        !self.any_under(expr, &|part| match self[part].kind {
            ExprKind::Assign(..) | ExprKind::Step { .. } => true,
            ExprKind::Call(call) => !self[call].pure,
            _ => false,
        })
    }

    /// What is cast, where an expression is a cast.
    #[must_use]
    pub fn before_cast(&self, expr: ExprId) -> Option<ExprId> {
        match self[expr].kind {
            ExprKind::Cast(inner) | ExprKind::Implied(inner) => Some(inner),
            _ => None,
        }
    }

    /// The variable that an assignment `x = y` copies, as it is or as a whole
    /// number just as wide.
    #[must_use]
    pub fn copied(&self, assign: ExprId) -> Option<VarId> {
        let ExprKind::Assign(_, place, mut value) = self[assign].kind else {
            return None;
        };
        let wide = self.whole_bits(place);
        let keeps_all = |expr| wide != 0 && self.whole_bits(expr) == wide;
        while let Some(inner) = self.before_cast(value)
            && keeps_all(value)
            && keeps_all(inner)
        {
            value = inner;
        }
        let is_read = matches!(self[value].kind, ExprKind::Read(_));
        self.var_of(value).filter(|_| is_read)
    }

    /// The opposite of a truth that is only asked whether it is 0, made by
    /// changing its expression where that can be.
    pub fn negated(&mut self, expr: ExprId) -> ExprId {
        if let ExprKind::Unary(Prefix::IsFalse, inner) = self[expr].kind {
            return inner;
        }
        if let Some(kind) = self.turned_over(expr) {
            self[expr].kind = kind;
            return expr;
        }
        self.unary(Prefix::IsFalse, expr)
    }

    /// What says the opposite of a comparison, or of truths that are joined.
    /// None for anything else, and for a comparison of floating-point numbers:
    /// a NaN is neither less than a number nor not less.
    fn turned_over(&mut self, expr: ExprId) -> Option<ExprKind> {
        let ExprKind::Binary(op, left, right) = self[expr].kind else {
            return None;
        };
        if op.joins() {
            // By De Morgan: both sides turn over, and what joins them.
            let (left, right) = (self.negated(left), self.negated(right));
            return Some(ExprKind::Binary(op.flipped(), left, right));
        }
        let Expr { ty, .. } = self[left];
        let is_real = self.types.bare(ty).real_bits().is_some();
        let op = op.opposite().filter(|_| !is_real)?;
        Some(ExprKind::Binary(op, left, right))
    }

    /// Whether an expression is a truth, 0 or 1.
    #[must_use]
    pub fn is_truth(&self, expr: ExprId) -> bool {
        self[expr].ty == Ty::BOOL
    }
}
