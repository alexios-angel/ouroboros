//! Where each part of a tree stands, and where each variable is used.

use smallvec::SmallVec;

use crate::tree::{BlockId, ExprId, ExprKind, StmtId, StmtKind, Tree, VarId};
use crate::walk::Below;

/// What an expression stands right under.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Above {
    /// Another expression.
    Expr(ExprId),
    /// A statement.
    Stmt(StmtId),
    /// Nothing: it is no part of the function.
    Nothing,
}

/// Where each part of a tree stands, as it was when this was found.
///
/// It goes out of date where something is moved, and [`Uses::set_above`] brings
/// it up to date. What is made anew stands under nothing until then.
#[derive(Default, Debug)]
pub struct Uses {
    above: Vec<Above>,
    places: Vec<ExprId>,
    of_var: Vec<SmallVec<[ExprId; 4]>>,
    block_of: Vec<Option<BlockId>>,
    holder_of: Vec<Option<StmtId>>,
    declared: Vec<VarId>,
    declared_by: Vec<Option<StmtId>>,
}

impl Uses {
    /// Go through a tree once and find them.
    #[must_use]
    pub fn of(tree: &Tree) -> Self {
        let mut found = Self {
            above: vec![Above::Nothing; tree.expr_count()],
            places: Vec::with_capacity(tree.expr_count() / 4),
            of_var: vec![SmallVec::new(); tree.var_count()],
            block_of: vec![None; tree.stmt_count()],
            holder_of: vec![None; tree.block_count()],
            declared: tree.params.clone(),
            declared_by: vec![None; tree.var_count()],
        };
        if let Some(body) = tree.body {
            found.add_block(tree, body);
        }
        found
    }

    fn add_block(&mut self, tree: &Tree, block: BlockId) {
        for stmt in &tree[block] {
            self.block_of[stmt.index()] = Some(block);
            self.add_stmt(tree, *stmt);
        }
    }

    fn add_stmt(&mut self, tree: &Tree, stmt: StmtId) {
        if let StmtKind::Local(var) = tree[stmt].kind {
            self.declared.push(var);
            self.declared_by[var.index()] = Some(stmt);
        }
        tree.each_below(stmt, |below| match below {
            Below::Expr(expr) => self.add_expr(tree, expr, Above::Stmt(stmt)),
            Below::First(first) => self.add_stmt(tree, first),
            Below::Block(block) => {
                self.holder_of[block.index()] = Some(stmt);
                self.add_block(tree, block);
            }
        });
    }

    fn add_expr(&mut self, tree: &Tree, expr: ExprId, above: Above) {
        self.above[expr.index()] = above;
        if let ExprKind::Var(var) = tree[expr].kind {
            self.places.push(expr);
            self.of_var[var.index()].push(expr);
        }
        tree.each_part(expr, |part| self.add_expr(tree, part, Above::Expr(expr)));
    }

    /// What an expression stands right under.
    #[must_use]
    pub fn above(&self, expr: ExprId) -> Above {
        let known = self.above.get(expr.index());
        known.copied().unwrap_or(Above::Nothing)
    }

    /// Say what an expression stands under from now on.
    pub fn set_above(&mut self, expr: ExprId, above: Above) {
        if self.above.len() <= expr.index() {
            self.above.resize(expr.index() + 1, Above::Nothing);
        }
        self.above[expr.index()] = above;
    }

    /// Every expression that is a variable as a place, in the order they are
    /// worked out.
    #[must_use]
    pub fn places(&self) -> &[ExprId] {
        &self.places
    }

    /// The expressions that are one variable as a place, in the order they are
    /// worked out.
    #[must_use]
    pub fn of_var(&self, var: VarId) -> &[ExprId] {
        self.of_var.get(var.index()).map_or(&[], |all| all)
    }

    /// Say that each use of one variable is one of another from now on.
    pub fn rename(&mut self, var: VarId, to: VarId) {
        let moved = std::mem::take(&mut self.of_var[var.index()]);
        self.of_var[to.index()].extend(moved);
    }

    /// The variables of the function: its parameters, and the others in the
    /// order they are declared.
    #[must_use]
    pub fn declared(&self) -> &[VarId] {
        &self.declared
    }

    /// The statement that declares a variable. None for a parameter.
    #[must_use]
    pub fn declared_by(&self, var: VarId) -> Option<StmtId> {
        *self.declared_by.get(var.index())?
    }

    /// The statement an expression is part of.
    #[must_use]
    pub fn stmt_of(&self, mut expr: ExprId) -> Option<StmtId> {
        loop {
            match self.above(expr) {
                Above::Expr(outer) => expr = outer,
                Above::Stmt(stmt) => return Some(stmt),
                Above::Nothing => return None,
            }
        }
    }

    /// The block a statement stands in. None for what a `for` does first.
    #[must_use]
    pub fn block_of(&self, stmt: StmtId) -> Option<BlockId> {
        *self.block_of.get(stmt.index())?
    }

    /// The statement that holds a block. None for the function's own.
    #[must_use]
    pub fn holder_of(&self, block: BlockId) -> Option<StmtId> {
        *self.holder_of.get(block.index())?
    }
}
