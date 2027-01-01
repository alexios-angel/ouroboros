//! What a tree says of its parts.

use super::{Call, Changes, Expr, ExprId, ExprKind, Stmt, StmtKind, Tree, VarId};
use ouro_core::number::Number;

impl Tree {
    /// How many expressions were made, those no longer in use among them: as
    /// long as a table beside them has to be.
    #[must_use]
    pub fn expr_count(&self) -> usize {
        self.exprs.len()
    }

    /// How many variables were made.
    #[must_use]
    pub fn var_count(&self) -> usize {
        self.vars.len()
    }

    /// How many blocks were made.
    #[must_use]
    pub const fn block_count(&self) -> usize {
        self.blocks_used
    }

    /// Every call that was made, those no longer in use among them.
    #[must_use]
    pub fn calls(&self) -> &[Call] {
        &self.calls
    }

    /// How many statements were made.
    #[must_use]
    pub fn stmt_count(&self) -> usize {
        self.stmts.len()
    }

    /// How many jumps to a label were made and, where two trees have as many,
    /// how many statements: of two ways to write a function the better one has
    /// less.
    pub(crate) fn length(&self) -> (usize, usize) {
        let is_jump = |stmt: &&Stmt| matches!(stmt.kind, StmtKind::Goto(_));
        let jumps = self.stmts.iter().filter(is_jump);
        (jumps.count(), self.stmts.len())
    }

    /// The number an expression is, by its bits.
    #[must_use]
    pub fn constant_of(&self, expr: ExprId) -> Option<Number> {
        match self[expr].kind {
            ExprKind::Const(number) => Some(Number::from(number)),
            ExprKind::Wide(at) => Some(self.wide[at as usize]),
            _ => None,
        }
    }

    /// The whole number an expression is, read with the sign its type has.
    /// None for one of more than 64 bits, and for a floating-point number.
    #[must_use]
    pub fn number_of(&self, expr: ExprId) -> Option<i128> {
        let Expr { kind, ty } = self[expr];
        let ExprKind::Const(number) = kind else {
            return None;
        };
        let ty = self.types.bare(ty);
        if ty.real_bits().is_some() {
            return None;
        }
        Some(match ty.whole() {
            Some((bits @ 1..=64, true)) => {
                let above = 64 - bits;
                i128::from((number << above) as i64 >> above)
            }
            _ => i128::from(number),
        })
    }

    /// The variable that a place is, or that a value is read from.
    #[must_use]
    pub fn var_of(&self, expr: ExprId) -> Option<VarId> {
        match self[expr].kind {
            ExprKind::Var(var) => Some(var),
            ExprKind::Read(place) => match self[place].kind {
                ExprKind::Var(var) => Some(var),
                _ => None,
            },
            _ => None,
        }
    }

    /// Have what is `other` stand where `expr` stands. `other` may be a part
    /// of `expr`. It must not be read from where it was any more.
    pub fn put(&mut self, expr: ExprId, other: ExprId) {
        self[expr] = self[other];
    }

    /// How often a part of the tree may have been changed so far.
    pub(crate) const fn changes(&self) -> Changes {
        self.changes
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ty::Ty;

    #[test]
    fn a_number_is_read_as_its_type_says() {
        let mut tree = Tree::default();
        let mut read = |bits, ty| {
            let number = tree.number(bits, ty);
            tree.number_of(number)
        };
        assert_eq!(read(0xff, Ty::int(8, true)), Some(-1));
        assert_eq!(read(0xff, Ty::BYTE), Some(255));
        assert_eq!(read(0xffff_ffff, Ty::INT), Some(-1));
        assert_eq!(read(0, Ty::real(64)), None);
    }
}
