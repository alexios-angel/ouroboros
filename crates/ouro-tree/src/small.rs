//! Small functions for the tests.

use crate::tree::{BlockId, ExprId, ExprKind, Operator, StmtKind, Tree, VarId, VarName};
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

    /// Two values with an operator between them.
    pub fn binary(&mut self, op: Operator, left: ExprId, right: ExprId) -> ExprId {
        let ty = self.tree[left].ty;
        self.tree.binary(op, left, right, ty)
    }

    /// An expression as text, with brackets around each value that is worked
    /// out. The variables are `a`, `b` and so on.
    pub fn text(&self, expr: ExprId) -> String {
        let text = |expr| self.text(expr);
        match self.tree[expr].kind {
            ExprKind::Var(var) => char::from(b'a' + var.index() as u8).to_string(),
            ExprKind::Const(number) => number.to_string(),
            ExprKind::Read(place) => text(place),
            ExprKind::Binary(op, left, right) => {
                format!("({} {} {})", text(left), op.symbol(), text(right))
            }
            ExprKind::Assign(op, left, right) => {
                let op = op.map_or("", Operator::symbol);
                format!("{} {op}= {}", text(left), text(right))
            }
            ExprKind::Step {
                place,
                down: false,
                after: true,
            } => text(place) + "++",
            ExprKind::Step {
                place,
                down: true,
                after: true,
            } => text(place) + "--",
            ExprKind::Step {
                place, down: false, ..
            } => format!("++{}", text(place)),
            ExprKind::Step { place, .. } => format!("--{}", text(place)),
            _ => "?".to_owned(),
        }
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
