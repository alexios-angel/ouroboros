//! A tree while a pass changes it.

use crate::tree::{BlockId, ExprId, ExprKind, StmtId, StmtKind, Tree, VarId};
use crate::uses::{Above, Uses};

/// A tree and where everything in it stands: what a pass works with.
///
/// A pass changes expressions in place, so that nothing else moves. Where it
/// does move one, it says so in `uses`.
#[derive(Debug)]
pub struct Editor<'t> {
    /// The tree.
    pub tree: &'t mut Tree,
    /// Where everything in it stands.
    pub uses: Uses,
}

impl<'t> Editor<'t> {
    /// Go through a tree once and find where everything stands.
    pub fn new(tree: &'t mut Tree) -> Self {
        let uses = Uses::of(tree);
        Self { tree, uses }
    }

    /// The expression that reads a place, where that is what is done with it.
    #[must_use]
    pub fn read_of(&self, place: ExprId) -> Option<ExprId> {
        let Above::Expr(read) = self.uses.above(place) else {
            return None;
        };
        matches!(self.tree[read].kind, ExprKind::Read(_)).then_some(read)
    }

    /// The cast that a value stands right under.
    #[must_use]
    pub fn cast_of(&self, value: ExprId) -> Option<ExprId> {
        let Above::Expr(cast) = self.uses.above(value) else {
            return None;
        };
        self.tree.before_cast(cast).map(|_| cast)
    }

    /// The assignment `x = e` that sets a place, where that is a statement by
    /// itself, which nothing reads.
    #[must_use]
    pub fn set_alone(&self, place: ExprId) -> Option<ExprId> {
        let Above::Expr(assign) = self.uses.above(place) else {
            return None;
        };
        let Above::Stmt(stmt) = self.uses.above(assign) else {
            return None;
        };
        let stands_alone = matches!(self.tree[stmt].kind, StmtKind::Expr(_));
        let kind = self.tree[assign].kind;
        let is_set = matches!(kind, ExprKind::Assign(None, set, _) if set == place);
        (is_set && stands_alone).then_some(assign)
    }

    /// Take a statement out of the block it stands in.
    pub fn take_out(&mut self, stmt: StmtId) {
        if let Some(block) = self.uses.block_of(stmt) {
            self.tree[block].retain(|each| *each != stmt);
        }
    }

    /// Take out each statement that only copies a variable to itself.
    pub fn drop_own_copies(&mut self, var: VarId) {
        for at in 0..self.uses.of_var(var).len() {
            let place = self.uses.of_var(var)[at];
            let assign = self.set_alone(place);
            let own = assign.filter(|assign| self.tree.copied(*assign) == Some(var));
            if let Some(stmt) = own.and_then(|assign| self.uses.stmt_of(assign)) {
                self.take_out(stmt);
                self.tidy_after(stmt);
            }
        }
    }

    /// Tidy the block that a statement was taken out of.
    fn tidy_after(&mut self, stmt: StmtId) {
        let block = self.uses.block_of(stmt);
        if let Some(holder) = block.and_then(|block| self.uses.holder_of(block)) {
            self.tidy_branch(holder);
        }
    }

    /// Turn an `if` round where only its first side is empty, and take it out
    /// where both are and its test does nothing.
    fn tidy_branch(&mut self, branch: StmtId) {
        let StmtKind::If(test, then, other) = self.tree[branch].kind else {
            return;
        };
        let is_empty = |block: BlockId| self.tree[block].is_empty();
        match (is_empty(then), is_empty(other)) {
            (true, false) => {
                let test = self.tree.negated(test);
                self.tree[branch].kind = StmtKind::If(test, other, then);
            }
            (true, true) if self.tree.is_idle(test) => {
                self.take_out(branch);
                self.tidy_after(branch);
            }
            _ => {}
        }
    }
}
