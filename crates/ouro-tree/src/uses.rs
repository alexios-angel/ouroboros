//! Where each part of a tree stands, and where each variable is used.

use smallvec::SmallVec;

use crate::tree::{BlockId, Changes, ExprId, ExprKind, StmtId, StmtKind, Tree, VarId};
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
    /// For how many changes of a tree this holds.
    known: Option<Changes>,
    /// Every statement, and for how many changes of those that holds.
    stmts: Vec<StmtId>,
    listed: Option<[u64; 3]>,
    /// When each statement works out what is right under it, among `turns`.
    turn: Vec<u32>,
    turns: u32,
    above: Vec<Above>,
    of_var: Vec<SmallVec<[ExprId; 4]>>,
    /// Whether the uses of each variable are in the order they are worked out,
    /// and none is gone.
    are_sorted: bool,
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

    /// Go through a tree once and find them, unless that was done for it as it is
    /// by now.
    pub(crate) fn find(&mut self, tree: &Tree) {
        if self.known == Some(tree.changes()) {
            debug_assert!(self.are_kept(tree), "a change of the tree was not counted");
            return;
        }
        self.forget(tree);
        self.list(tree);
        self.known = Some(tree.changes());
        self.are_sorted = true;
    }

    /// Say that a pass kept this right in all it changed, and where `in_order`
    /// that the uses of each variable are still sorted if they were.
    pub(crate) fn keep(&mut self, tree: &Tree, in_order: bool) {
        for var in 0..self.has_address.len() {
            self.has_address[var] = self.has_address[var] && self.is_addressed(tree, var);
        }
        self.are_sorted &= in_order;
        debug_assert!(self.are_kept(tree), "a pass lost sight of what it changed");
        self.known = Some(tree.changes());
    }

    /// Have the lists of the statements and of the variables they declare be
    /// those of a tree as it is by now.
    pub(crate) fn list_again(&mut self, tree: &Tree) {
        if self.listed != Some(tree.changes().of_stmts()) {
            self.list(tree);
        }
        debug_assert!(self.stmts == tree.all_stmts(), "a change was not counted");
    }

    /// List the statements, and say where each stands and what is right under
    /// it. Where nothing is known yet, say that of all under it.
    fn list(&mut self, tree: &Tree) {
        self.stmts.clear();
        self.turns = 0;
        blank(&mut self.turn, tree.stmt_count());
        self.declared.clone_from(&tree.params);
        blank(&mut self.declared_by, tree.var_count());
        self.above.resize(tree.expr_count(), Above::Nothing);
        self.block_of.resize(tree.stmt_count(), None);
        self.holder_of.resize(tree.block_count(), None);
        if let Some(body) = tree.body {
            self.add_block(tree, body);
        }
        self.listed = Some(tree.changes().of_stmts());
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

    /// Know nothing any more but the variables that a tree has.
    fn forget(&mut self, tree: &Tree) {
        let vars = tree.var_count();
        self.known = None;
        self.of_var.iter_mut().for_each(SmallVec::clear);
        self.of_var.resize_with(vars, SmallVec::new);
        blank(&mut self.has_address, vars);
        self.above.clear();
        self.block_of.clear();
        self.holder_of.clear();
        self.has_choice = false;
    }

    fn add_block(&mut self, tree: &Tree, block: BlockId) {
        for stmt in &tree[block] {
            self.block_of[stmt.index()] = Some(block);
            // Most are one expression and hold nothing else.
            if let StmtKind::Expr(expr) = tree[*stmt].kind {
                self.stmts.push(*stmt);
                self.add_whole(tree, expr, *stmt);
            } else {
                self.add_stmt(tree, *stmt);
            }
        }
    }

    /// Say where a statement and all it holds stands, but for what is under the
    /// expressions that are right under one.
    #[inline]
    fn add_stmt(&mut self, tree: &Tree, stmt: StmtId) {
        self.stmts.push(stmt);
        if let StmtKind::Local(var) = tree[stmt].kind {
            self.declared.push(var);
            self.declared_by[var.index()] = Some(stmt);
        }
        tree.each_below(stmt, |below| match below {
            Below::Expr(expr) => self.add_whole(tree, expr, stmt),
            Below::First(first) => self.add_stmt(tree, first),
            Below::Block(block) => {
                self.holder_of[block.index()] = Some(stmt);
                self.add_block(tree, block);
            }
        });
    }

    /// Say that an expression is right under a statement, which works it out
    /// after all that were added before. The uses of each variable are found in
    /// that order, too.
    #[inline]
    fn add_whole(&mut self, tree: &Tree, expr: ExprId, stmt: StmtId) {
        self.turn[stmt.index()] = self.turns;
        self.turns += 1;
        if self.known.is_none() {
            self.add_expr(tree, expr, Above::Stmt(stmt));
        } else {
            self.above[expr.index()] = Above::Stmt(stmt);
        }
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
            ExprKind::Var(var) => self.of_var[var.index()].push(expr),
            ExprKind::Address(place) => {
                if let Some(var) = tree.var_of(place) {
                    self.has_address[var.index()] = true;
                }
            }
            ExprKind::Choose(..) => self.has_choice = true,
            _ => {}
        }
    }

    /// Every statement there was when they were listed, as [`Tree::all_stmts`]
    /// gives them.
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
        tree.each_below(stmt, |below| match below {
            Below::Expr(expr) => self.add_expr(tree, expr, Above::Stmt(stmt)),
            Below::First(first) => self.add_made(tree, first),
            Below::Block(block) => {
                self.holder_of[block.index()] = Some(stmt);
                for held in &tree[block] {
                    self.set_block(*held, Some(block));
                    self.add_made(tree, *held);
                }
            }
        });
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
        self.are_sorted = false;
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

    /// Whether all that this says holds for a tree, the order of uses as well.
    fn are_kept(&self, tree: &Tree) -> bool {
        let now = Self::of(tree);
        let is_same = |var: &VarId| self.of_var(*var) == now.of_var(*var);
        self.are_of(tree) && (!self.are_sorted || now.declared.iter().all(is_same))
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
            && (self.has_choice || !now.has_choice)
            && now.stmts.iter().all(is_held)
            && now.declared.iter().all(is_used)
    }

    /// The expressions that are one variable as a place, in no order that says
    /// anything ([`Order`](crate::order::Order) puts them in one). Some may be
    /// gone.
    #[must_use]
    pub fn of_var(&self, var: VarId) -> &[ExprId] {
        self.of_var.get(var.index()).map_or(&[], |all| all)
    }

    /// Whether the uses of each variable are known to be in the order they are
    /// worked out, without any that is gone.
    pub(crate) fn are_sorted(&self) -> bool {
        self.are_sorted
    }

    /// Say that they are by now.
    pub(crate) fn set_sorted(&mut self) {
        self.are_sorted = true;
    }

    /// Have some expressions be the uses of a variable.
    pub(crate) fn set_uses(&mut self, var: VarId, places: SmallVec<[ExprId; 4]>) {
        self.of_var[var.index()] = places;
        self.are_sorted = false;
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
        self.are_sorted = false;
    }

    /// Say that one use of a variable is one of another from now on.
    pub(crate) fn move_use(&mut self, place: ExprId, var: VarId, to: VarId) {
        self.of_var[var.index()].retain(|each| *each != place);
        self.of_var[to.index()].push(place);
        self.are_sorted = false;
    }

    /// Say that the function takes the address of a variable somewhere.
    pub(crate) fn take_address(&mut self, var: VarId) {
        self.has_address[var.index()] = true;
    }

    /// Whether the function takes the address of a variable somewhere.
    #[must_use]
    pub(crate) fn has_address(&self, var: VarId) -> bool {
        self.has_address[var.index()]
    }

    /// Say that the function chooses between two values somewhere.
    pub(crate) fn add_choice(&mut self) {
        self.has_choice = true;
    }

    /// Whether the function may choose between two values by a `?:`.
    pub(crate) fn has_choice(&self) -> bool {
        self.has_choice
    }

    /// The variables of the function when they were listed: its parameters, and
    /// the others in the order they are declared.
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
    pub fn stmt_of(&self, expr: ExprId) -> Option<StmtId> {
        self.whole_of(expr).map(|(_, stmt)| stmt)
    }

    /// The expression that one is part of and that is part of no other, and the
    /// statement that it stands right under.
    pub(crate) fn whole_of(&self, mut expr: ExprId) -> Option<(ExprId, StmtId)> {
        loop {
            match self.above(expr) {
                Above::Expr(outer) => expr = outer,
                Above::Stmt(stmt) => return Some((expr, stmt)),
                Above::Nothing => return None,
            }
        }
    }

    /// When an expression is worked out among all statements that were listed.
    /// What is right under one of them has one turn. None for what is gone.
    pub(crate) fn turn_of(&self, expr: ExprId) -> Option<u32> {
        self.turn.get(self.stmt_of(expr)?.index()).copied()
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
