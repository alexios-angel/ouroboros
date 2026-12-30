//! Going through a tree.

use smallvec::SmallVec;

use crate::tree::{BlockId, Callee, ExprId, ExprKind, StmtId, StmtKind, Tree};

/// What stands right under an expression or a statement. Nearly nothing has
/// more than three such parts.
pub type Parts<T> = SmallVec<[T; 4]>;

/// What stands right under a statement.
#[derive(Clone, Copy)]
pub(crate) enum Below {
    /// An expression that it works out.
    Expr(ExprId),
    /// What a `for` does first.
    First(StmtId),
    /// Statements that it runs.
    Block(BlockId),
}

impl Tree {
    /// The expressions right under one, in the order they are worked out.
    #[must_use]
    pub fn parts(&self, expr: ExprId) -> Parts<ExprId> {
        let mut found = Parts::new();
        self.each_part(expr, |part| found.push(part));
        found
    }

    /// Hand out the expressions right under one, in the order they are worked
    /// out. This makes no list of them, so it is what a walk over all of a
    /// function is made of.
    #[inline]
    pub fn each_part(&self, expr: ExprId, mut visit: impl FnMut(ExprId)) {
        match self[expr].kind {
            ExprKind::Const(_)
            | ExprKind::Wide(_)
            | ExprKind::String(_)
            | ExprKind::Name(_)
            | ExprKind::Function(_)
            | ExprKind::Undefined
            | ExprKind::Var(_)
            | ExprKind::Global(_)
            | ExprKind::Outside(_) => {}
            ExprKind::Read(one)
            | ExprKind::Address(one)
            | ExprKind::Unary(_, one)
            | ExprKind::Cast(one)
            | ExprKind::Implied(one)
            | ExprKind::Step { place: one, .. }
            | ExprKind::Deref(one)
            | ExprKind::Member(one, _)
            | ExprKind::Compound(one) => visit(one),
            ExprKind::Binary(_, one, two) | ExprKind::Element(one, two) => {
                [one, two].into_iter().for_each(visit);
            }
            ExprKind::Assign(_, place, value) => {
                // A variable has nothing to work out and is used when it is
                // set: in `x = y` first `y` is read.
                let is_var = matches!(self[place].kind, ExprKind::Var(_));
                let (one, two) = if is_var {
                    (value, place)
                } else {
                    (place, value)
                };
                [one, two].into_iter().for_each(visit);
            }
            ExprKind::Choose(one, two, three) => [one, two, three].into_iter().for_each(visit),
            ExprKind::List(list) | ExprKind::Intrinsic(_, list) => {
                self.listed(list).iter().copied().for_each(visit);
            }
            ExprKind::Call(call) => {
                let call = self[call];
                if let Callee::Value(value) = call.callee {
                    visit(value);
                }
                self.listed(call.arguments).iter().copied().for_each(visit);
            }
        }
    }

    /// An expression and all under it, each after its parts.
    pub fn each_under(&self, expr: ExprId, visit: &mut impl FnMut(ExprId)) {
        self.each_part(expr, |part| self.each_under(part, visit));
        visit(expr);
    }

    /// Whether `test` holds for an expression or for any under it.
    pub fn any_under(&self, expr: ExprId, test: &impl Fn(ExprId) -> bool) -> bool {
        let mut found = test(expr);
        self.each_part(expr, |part| found = found || self.any_under(part, test));
        found
    }

    /// Hand out what stands right under a statement, in the order it is worked
    /// out where it has one.
    ///
    /// What a `switch` does for every other number comes before its arms,
    /// though it is written after them: the Python passes meet the two in that
    /// order, and which of two equal choices is taken and which number a
    /// variable gets follow from it.
    #[inline]
    pub(crate) fn each_below(&self, stmt: StmtId, mut visit: impl FnMut(Below)) {
        match self[stmt].kind {
            StmtKind::Local(var) => self[var].first.map(Below::Expr).into_iter().for_each(visit),
            StmtKind::Return(value) => value.map(Below::Expr).into_iter().for_each(visit),
            StmtKind::Expr(one) | StmtKind::Jump(one) => visit(Below::Expr(one)),
            StmtKind::If(test, then, other) => {
                visit(Below::Expr(test));
                [then, other].map(Below::Block).into_iter().for_each(visit);
            }
            StmtKind::While(..) | StmtKind::Do(..) | StmtKind::For { .. } => {
                self.each_of_loop(stmt, visit);
            }
            StmtKind::Switch(by, ways) => {
                let ways = &self[ways];
                visit(Below::Expr(by));
                visit(Below::Block(ways.default));
                let arms = ways.arms.iter().map(|arm| Below::Block(arm.body));
                arms.for_each(visit);
            }
            StmtKind::Break
            | StmtKind::Continue
            | StmtKind::Goto(_)
            | StmtKind::Label(_)
            | StmtKind::Comment(_) => {}
        }
    }

    /// What stands right under a loop.
    #[inline]
    fn each_of_loop(&self, stmt: StmtId, mut visit: impl FnMut(Below)) {
        match self[stmt].kind {
            StmtKind::While(test, body) => {
                visit(Below::Expr(test));
                visit(Below::Block(body));
            }
            StmtKind::Do(body, test) => {
                visit(Below::Block(body));
                visit(Below::Expr(test));
            }
            StmtKind::For {
                first,
                test,
                step,
                body,
            } => {
                first.map(Below::First).into_iter().for_each(&mut visit);
                let exprs = test.into_iter().chain(step);
                exprs.map(Below::Expr).for_each(&mut visit);
                visit(Below::Block(body));
            }
            _ => {}
        }
    }

    /// The expressions right under a statement, in the order they are worked
    /// out where that has one. What a declared variable starts as is one.
    #[must_use]
    pub fn exprs_of(&self, stmt: StmtId) -> Parts<ExprId> {
        let mut found = Parts::new();
        self.each_below(stmt, |below| {
            if let Below::Expr(expr) = below {
                found.push(expr);
            }
        });
        found
    }

    /// The blocks a statement holds. The default of a `switch` comes first.
    #[must_use]
    pub fn blocks_of(&self, stmt: StmtId) -> Parts<BlockId> {
        let mut found = Parts::new();
        self.each_below(stmt, |below| {
            if let Below::Block(block) = below {
                found.push(block);
            }
        });
        found
    }

    /// The statements of a block and all under them, each before what it
    /// holds. What a `for` does first comes right after it.
    #[must_use]
    pub fn stmts_under(&self, block: BlockId) -> Vec<StmtId> {
        let mut found = Vec::new();
        self.find_stmts(block, &mut found);
        found
    }

    fn find_stmts(&self, block: BlockId, found: &mut Vec<StmtId>) {
        for stmt in &self[block] {
            found.push(*stmt);
            self.each_below(*stmt, |below| match below {
                Below::First(first) => found.push(first),
                Below::Block(inner) => self.find_stmts(inner, found),
                Below::Expr(_) => {}
            });
        }
    }

    /// Whether nothing written after a block runs: it ends by going elsewhere,
    /// as an `if` does whose sides both do.
    #[must_use]
    pub fn goes_away(&self, block: BlockId) -> bool {
        let Some(last) = self[block].last() else {
            return false;
        };
        match self[*last].kind {
            StmtKind::Return(_)
            | StmtKind::Break
            | StmtKind::Continue
            | StmtKind::Goto(_)
            | StmtKind::Jump(_) => true,
            StmtKind::If(_, then, other) => self.goes_away(then) && self.goes_away(other),
            _ => false,
        }
    }

    /// Whether a `break` leaves the loop whose statements these are.
    #[must_use]
    pub fn is_left(&self, body: BlockId) -> bool {
        self[body].iter().any(|stmt| match self[*stmt].kind {
            StmtKind::Break => true,
            StmtKind::If(_, then, other) => self.is_left(then) || self.is_left(other),
            _ => false,
        })
    }

    /// Every statement of the function, each before what it holds.
    #[must_use]
    pub fn all_stmts(&self) -> Vec<StmtId> {
        self.body
            .map_or_else(Vec::new, |body| self.stmts_under(body))
    }

    /// Every expression of the function, each after its parts, in the order
    /// they are worked out where they have one.
    #[must_use]
    pub fn all_exprs(&self) -> Vec<ExprId> {
        let mut found = Vec::with_capacity(self.expr_count());
        if let Some(body) = self.body {
            self.find_exprs(body, &mut found);
        }
        found
    }

    fn find_exprs(&self, block: BlockId, found: &mut Vec<ExprId>) {
        for stmt in &self[block] {
            self.find_exprs_of(*stmt, found);
        }
    }

    fn find_exprs_of(&self, stmt: StmtId, found: &mut Vec<ExprId>) {
        self.each_below(stmt, |below| match below {
            Below::Expr(expr) => self.each_under(expr, &mut |each| found.push(each)),
            Below::First(first) => self.find_exprs_of(first, found),
            Below::Block(inner) => self.find_exprs(inner, found),
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tree::{Arm, VarId, VarName};
    use crate::ty::Ty;

    /// A tree with some variables, and with no statement in its body yet.
    fn with_vars(count: u32) -> (Tree, Vec<VarId>, BlockId) {
        let mut tree = Tree::default();
        let vars = (0..count).map(|at| tree.declare(VarName::Local(at), Ty::INT));
        let vars = vars.collect();
        let body = tree.block();
        tree.body = Some(body);
        (tree, vars, body)
    }

    /// Put a statement at the end of a block.
    fn add(tree: &mut Tree, block: BlockId, kind: StmtKind) {
        let stmt = tree.stmt(kind);
        tree[block].push(stmt);
    }

    /// A block with a statement for each variable, which reads it.
    fn reading(tree: &mut Tree, vars: &[VarId]) -> BlockId {
        let block = tree.block();
        for var in vars {
            let read = tree.read_var(*var);
            add(tree, block, StmtKind::Expr(read));
        }
        block
    }

    /// The variables of a tree by their numbers, in the order they are used.
    fn used(tree: &Tree) -> Vec<usize> {
        let exprs = tree.all_exprs().into_iter();
        let vars = exprs.filter_map(|expr| match tree[expr].kind {
            ExprKind::Var(var) => Some(var.index()),
            _ => None,
        });
        vars.collect()
    }

    #[test]
    fn statements_come_in_the_order_they_run() {
        let (mut tree, vars, body) = with_vars(5);
        let turns = reading(&mut tree, &vars[..1]);
        let looped = StmtKind::Do(turns, tree.read_var(vars[1]));
        // The default first, as `each_below` says.
        let default = reading(&mut tree, &vars[3..4]);
        let arm = Arm {
            numbers: smallvec::smallvec![7],
            body: reading(&mut tree, &vars[4..]),
        };
        let ways = tree.switch(vec![arm], default);
        let chosen = StmtKind::Switch(tree.read_var(vars[2]), ways);
        for kind in [looped, chosen] {
            add(&mut tree, body, kind);
        }
        assert_eq!(used(&tree), [0, 1, 2, 3, 4]);
    }

    #[test]
    fn a_variable_is_used_when_it_is_set() {
        let (mut tree, vars, body) = with_vars(4);
        let (place, value) = (tree.var(vars[1]), tree.read_var(vars[0]));
        let plain = tree.assign(place, value);
        let address = tree.read_var(vars[2]);
        let (place, value) = (tree.deref(address), tree.read_var(vars[3]));
        let through = tree.assign(place, value);
        for set in [plain, through] {
            add(&mut tree, body, StmtKind::Expr(set));
        }
        assert_eq!(used(&tree), [0, 1, 2, 3]);
    }
}
