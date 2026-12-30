//! Small functions for the tests.

use crate::tree::{BlockId, ExprId, ExprKind, StmtKind, Tree, VarId, VarName};
use crate::ty::Ty;

/// A function whose variables are whole numbers, declared at its start.
pub struct Small {
    pub tree: Tree,
    pub vars: Vec<VarId>,
}

impl Small {
    /// A function with some variables, which does nothing yet.
    pub fn new(count: u32) -> Self {
        let mut tree = Tree::default();
        let vars = (1..=count).map(|at| tree.declare(VarName::Local(at), Ty::INT));
        let vars: Vec<_> = vars.collect();
        let mut small = Self { tree, vars };
        let declared = small.vars.clone().into_iter().map(StmtKind::Local);
        small.tree.body = Some(small.block(declared));
        small
    }

    /// A number.
    pub fn number(&mut self, number: u64) -> ExprId {
        self.tree.expr(ExprKind::Const(number), Ty::INT)
    }

    /// What a variable holds.
    pub fn read(&mut self, var: usize) -> ExprId {
        self.tree.read_var(self.vars[var])
    }

    /// Set a variable to what another holds.
    pub fn set(&mut self, to: usize, from: usize) -> ExprId {
        let (place, value) = (self.tree.var(self.vars[to]), self.read(from));
        self.tree.assign(place, value)
    }

    /// A block with some statements.
    pub fn block(&mut self, kinds: impl IntoIterator<Item = StmtKind>) -> BlockId {
        let block = self.tree.block();
        self.put(block, kinds);
        block
    }

    /// Put statements at the end of the function.
    pub fn run(&mut self, kinds: impl IntoIterator<Item = StmtKind>) {
        let body = self.tree.body.expect("it has a body");
        self.put(body, kinds);
    }

    fn put(&mut self, block: BlockId, kinds: impl IntoIterator<Item = StmtKind>) {
        for kind in kinds {
            let stmt = self.tree.stmt(kind);
            self.tree[block].push(stmt);
        }
    }
}
