//! Going through a tree.

use std::iter;

use smallvec::{SmallVec, smallvec};

use crate::tree::{BlockId, Callee, ExprId, ExprKind, StmtId, StmtKind, Tree};

/// What stands right under an expression or a statement. Nearly nothing has
/// more than three such parts.
pub type Parts<T> = SmallVec<[T; 4]>;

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
            ExprKind::Binary(_, one, two)
            | ExprKind::Assign(_, one, two)
            | ExprKind::Element(one, two) => [one, two].into_iter().for_each(visit),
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

    /// The expressions right under a statement, in the order they are worked
    /// out where that has one. What a declared variable starts as is one.
    #[must_use]
    pub fn exprs_of(&self, stmt: StmtId) -> Parts<ExprId> {
        match self[stmt].kind {
            StmtKind::Local(var) => self[var].first.into_iter().collect(),
            StmtKind::Expr(one)
            | StmtKind::If(one, ..)
            | StmtKind::While(one, _)
            | StmtKind::Do(_, one)
            | StmtKind::Switch(one, _)
            | StmtKind::Jump(one) => smallvec![one],
            StmtKind::Return(value) => value.into_iter().collect(),
            StmtKind::For { test, step, .. } => test.into_iter().chain(step).collect(),
            StmtKind::Break
            | StmtKind::Continue
            | StmtKind::Goto(_)
            | StmtKind::Label(_)
            | StmtKind::Comment(_) => smallvec![],
        }
    }

    /// The blocks a statement holds. What a `switch` does for every other
    /// number comes before its arms, though it is written after them: the
    /// Python passes meet the two in that order, and which of two equal
    /// choices is taken and which number a variable gets follow from it.
    #[must_use]
    pub fn blocks_of(&self, stmt: StmtId) -> Parts<BlockId> {
        match self[stmt].kind {
            StmtKind::If(_, then, other) => smallvec![then, other],
            StmtKind::While(_, body) | StmtKind::Do(body, _) | StmtKind::For { body, .. } => {
                smallvec![body]
            }
            StmtKind::Switch(_, ways) => {
                let ways = &self[ways];
                let arms = ways.arms.iter().map(|arm| arm.body);
                iter::once(ways.default).chain(arms).collect()
            }
            StmtKind::Local(_)
            | StmtKind::Expr(_)
            | StmtKind::Return(_)
            | StmtKind::Break
            | StmtKind::Continue
            | StmtKind::Goto(_)
            | StmtKind::Jump(_)
            | StmtKind::Label(_)
            | StmtKind::Comment(_) => smallvec![],
        }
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
            if let StmtKind::For { first, .. } = self[*stmt].kind {
                found.extend(first);
            }
            for inner in self.blocks_of(*stmt) {
                self.find_stmts(inner, found);
            }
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

    /// Every expression of the function, each after its parts.
    #[must_use]
    pub fn all_exprs(&self) -> Vec<ExprId> {
        let mut found = Vec::with_capacity(self.expr_count());
        for stmt in self.all_stmts() {
            for expr in self.exprs_of(stmt) {
                self.each_under(expr, &mut |each| found.push(each));
            }
        }
        found
    }
}
