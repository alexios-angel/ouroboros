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
    has_address: Vec<bool>,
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
            has_address: vec![false; tree.var_count()],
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
        match tree[expr].kind {
            ExprKind::Var(var) => {
                self.places.push(expr);
                self.of_var[var.index()].push(expr);
            }
            ExprKind::Address(place) => {
                if let Some(var) = tree.var_of(place) {
                    self.has_address[var.index()] = true;
                }
            }
            _ => {}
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

    /// Say again where an expression and all under it stand, once they were
    /// changed.
    pub(crate) fn set_under(&mut self, tree: &Tree, expr: ExprId, above: Above) {
        self.set_above(expr, above);
        let within = Above::Expr(expr);
        tree.each_part(expr, |part| self.set_under(tree, part, within));
    }

    /// Say where the parts of a statement stand that was made since, and is in
    /// a block by now.
    pub(crate) fn add_made(&mut self, tree: &Tree, stmt: StmtId) {
        self.above.resize(tree.expr_count(), Above::Nothing);
        self.holder_of.resize(tree.block_count(), None);
        self.add_stmt(tree, stmt);
    }

    /// Say where the parts of an expression stand that was made since. It
    /// stands under nothing yet.
    pub(crate) fn add_copy(&mut self, tree: &Tree, expr: ExprId) {
        self.above.resize(tree.expr_count(), Above::Nothing);
        self.add_expr(tree, expr, Above::Nothing);
    }

    /// Say that a statement and all it holds is no part of the function any
    /// more.
    pub(crate) fn drop_stmt(&mut self, tree: &Tree, stmt: StmtId) {
        self.set_block(stmt, None);
        tree.each_below(stmt, |below| match below {
            Below::Expr(expr) => self.set_above(expr, Above::Nothing),
            Below::First(first) => self.drop_stmt(tree, first),
            Below::Block(block) => {
                for held in &tree[block] {
                    self.drop_stmt(tree, *held);
                }
            }
        });
    }

    /// Whether this still says where everything in a tree stands, and that what
    /// was taken out of it stands nowhere. For a pass to check at its end that
    /// it kept this up to date.
    pub(crate) fn are_of(&self, tree: &Tree) -> bool {
        let now = Self::of(tree);
        let is_known = |expr: &ExprId| match now.above(*expr) {
            Above::Nothing => self.stmt_of(*expr).is_none(),
            above => self.above(*expr) == above,
        };
        let uses_of = |uses: &Self, var: &VarId| {
            let places = uses.of_var(*var).iter().copied();
            let mut places: Vec<_> = places
                .filter(|each| uses.stmt_of(*each).is_some())
                .collect();
            places.sort_unstable();
            places
        };
        let stmts = tree.all_stmts();
        let mut vars = now.declared.iter();
        tree.all_exprs().iter().all(is_known)
            && self.of_var.iter().flatten().all(is_known)
            && stmts
                .iter()
                .all(|stmt| self.block_of(*stmt) == now.block_of(*stmt))
            && vars.all(|var| uses_of(self, var) == uses_of(&now, var))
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

    /// Say that one use of a variable is one of another from now on.
    pub(crate) fn move_use(&mut self, place: ExprId, var: VarId, to: VarId) {
        self.of_var[var.index()].retain(|each| *each != place);
        self.of_var[to.index()].push(place);
    }

    /// Whether the function takes the address of a variable somewhere.
    #[must_use]
    pub(crate) fn has_address(&self, var: VarId) -> bool {
        self.has_address[var.index()]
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

    /// Say which block a statement stands in from now on.
    pub(crate) fn set_block(&mut self, stmt: StmtId, block: Option<BlockId>) {
        if self.block_of.len() <= stmt.index() {
            self.block_of.resize(stmt.index() + 1, None);
        }
        self.block_of[stmt.index()] = block;
    }

    /// The statement that holds a block. None for the function's own.
    #[must_use]
    pub fn holder_of(&self, block: BlockId) -> Option<StmtId> {
        *self.holder_of.get(block.index())?
    }
}
