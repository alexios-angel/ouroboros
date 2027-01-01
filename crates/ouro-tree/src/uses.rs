//! Where each part of a tree stands, and where each variable is used.

use smallvec::SmallVec;

use crate::tree::{BlockId, ExprId, ExprKind, StmtId, StmtKind, Tree, VarId};
use crate::walk::Below;

/// What an expression stands right under.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub enum Above {
    /// Another expression.
    Expr(ExprId),
    /// A statement.
    Stmt(StmtId),
    /// Nothing: it is no part of the function.
    #[default]
    Nothing,
}

/// Where each part of a tree stands, as it was when this was found.
///
/// It goes out of date where something is moved, and [`Uses::set_above`] brings
/// it up to date. What is made anew stands under nothing until then.
#[derive(Clone, Default, Debug)]
pub struct Uses {
    /// How often the tree had been changed when this was found.
    found_at: Option<u64>,
    /// The same when a pass last [kept](Uses::keep) this.
    kept_at: Option<u64>,
    stmts: Vec<StmtId>,
    above: Vec<Above>,
    places: Vec<ExprId>,
    of_var: Vec<SmallVec<[ExprId; 4]>>,
    block_of: Vec<Option<BlockId>>,
    holder_of: Vec<Option<StmtId>>,
    declared: Vec<VarId>,
    declared_by: Vec<Option<StmtId>>,
    has_address: Vec<bool>,
    /// Whether there was a `?:`. No pass but the first makes one.
    has_choice: bool,
}

/// Have a list be so long and say nothing yet, in the room it has.
fn blank<T: Clone + Default>(list: &mut Vec<T>, count: usize) {
    list.clear();
    list.resize(count, T::default());
}

impl Uses {
    /// Go through a tree once and find them.
    #[must_use]
    pub fn of(tree: &Tree) -> Self {
        let mut found = Self::default();
        found.find(tree);
        found
    }

    /// Go through a tree once and find them, unless nothing was changed there
    /// since that was done last.
    pub(crate) fn find(&mut self, tree: &Tree) {
        if self.are_new(tree) {
            debug_assert!(self.are_of(tree), "a change of the tree was not counted");
            return;
        }
        self.forget(tree);
        if let Some(body) = tree.body {
            self.add_block(tree, body);
        }
        self.found_at = Some(tree.changes());
        self.kept_at = self.found_at;
    }

    /// Say that a pass kept this right in all it changed. Only the order of
    /// the lists may be old then, and they may hold what is gone.
    pub(crate) fn keep(&mut self, tree: &Tree) {
        for var in 0..self.has_address.len() {
            self.has_address[var] = self.has_address[var] && self.is_addressed(tree, var);
        }
        debug_assert!(self.are_of(tree), "a pass lost sight of what it changed");
        self.kept_at = Some(tree.changes());
    }

    /// Find them again, unless every pass since that was done last kept them.
    pub(crate) fn go_on(&mut self, tree: &Tree) {
        if self.kept_at != Some(tree.changes()) {
            self.find(tree);
        }
    }

    /// Whether some place of a variable stands under what takes its address.
    fn is_addressed(&self, tree: &Tree, var: usize) -> bool {
        self.of_var[var]
            .iter()
            .any(|place| match self.above(*place) {
                Above::Expr(user) => {
                    matches!(tree[user].kind, ExprKind::Address(_)) && self.stmt_of(user).is_some()
                }
                _ => false,
            })
    }

    /// Whether nothing was changed in a tree since this was found for it.
    pub(crate) fn are_new(&self, tree: &Tree) -> bool {
        self.found_at == Some(tree.changes())
    }

    /// Know nothing any more, and have the room that a tree takes.
    fn forget(&mut self, tree: &Tree) {
        let vars = tree.var_count();
        self.stmts.clear();
        self.places.clear();
        self.declared.clone_from(&tree.params);
        self.of_var.iter_mut().for_each(SmallVec::clear);
        self.of_var.resize_with(vars, SmallVec::new);
        blank(&mut self.above, tree.expr_count());
        blank(&mut self.block_of, tree.stmt_count());
        blank(&mut self.holder_of, tree.block_count());
        blank(&mut self.declared_by, vars);
        blank(&mut self.has_address, vars);
        self.has_choice = false;
    }

    fn add_block(&mut self, tree: &Tree, block: BlockId) {
        for stmt in &tree[block] {
            self.block_of[stmt.index()] = Some(block);
            self.add_stmt(tree, *stmt);
        }
    }

    fn add_stmt(&mut self, tree: &Tree, stmt: StmtId) {
        self.stmts.push(stmt);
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

    /// Say where an expression and all under it stand.
    fn add_expr(&mut self, tree: &Tree, expr: ExprId, mut above: Above) {
        let mut next = Some(expr);
        while let Some(expr) = next {
            self.above[expr.index()] = above;
            self.note(tree, expr);
            above = Above::Expr(expr);
            next = tree.all_but_last(expr, |part| self.add_expr(tree, part, above));
        }
    }

    /// Note what an expression itself does with a variable.
    #[inline]
    fn note(&mut self, tree: &Tree, expr: ExprId) {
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
            ExprKind::Choose(..) => self.has_choice = true,
            _ => {}
        }
    }

    /// Every statement there was when this was found, as [`Tree::all_stmts`]
    /// gives them. Those that were made since come last.
    pub(crate) fn stmts(&self) -> &[StmtId] {
        &self.stmts
    }

    /// Every expression there was when this was found, in no order that says
    /// anything.
    pub(crate) fn exprs(&self) -> impl Iterator<Item = ExprId> + use<'_> {
        let above = self.above.iter().enumerate();
        let stand = above.filter(|(_, above)| **above != Above::Nothing);
        stand.map(|(at, _)| ExprId::new(at))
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
        let is_held = |stmt: &StmtId| {
            let blocks = tree.blocks_of(*stmt).into_iter();
            self.block_of(*stmt) == now.block_of(*stmt)
                && blocks
                    .map(|block| self.holder_of(block))
                    .all(|by| by == Some(*stmt))
        };
        let is_used = |var: &VarId| {
            uses_of(self, var) == uses_of(&now, var)
                && self.declared_by(*var) == now.declared_by(*var)
                && self.has_address(*var) == now.has_address(*var)
        };
        tree.all_exprs().iter().all(is_known)
            && self.of_var.iter().flatten().all(is_known)
            && now.stmts.iter().all(is_held)
            && now.declared.iter().all(is_used)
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

    /// Forget each use of a variable that is gone.
    pub(crate) fn forget_gone(&mut self, var: VarId) {
        let mut places = std::mem::take(&mut self.of_var[var.index()]);
        places.retain(|place| self.stmt_of(*place).is_some());
        self.of_var[var.index()] = places;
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

    /// Whether the function may choose between two values by a `?:`.
    pub(crate) fn has_choice(&self) -> bool {
        self.has_choice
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
