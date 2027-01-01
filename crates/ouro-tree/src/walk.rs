//! Going through a tree.

use smallvec::SmallVec;

use crate::around::Around;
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

    /// Hand out the expressions right under one but for the last, and give
    /// that. Most have one alone: a walk goes on with it without a call, in half
    /// the time.
    #[inline]
    pub(crate) fn all_but_last(
        &self,
        expr: ExprId,
        mut visit: impl FnMut(ExprId),
    ) -> Option<ExprId> {
        let mut last = None;
        self.each_part(expr, |part| {
            if let Some(before) = last.replace(part) {
                visit(before);
            }
        });
        last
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
        self.each_block(stmt, |block| found.push(block));
        found
    }

    /// Hand out the same without a list of them.
    #[inline]
    pub(crate) fn each_block(&self, stmt: StmtId, mut visit: impl FnMut(BlockId)) {
        self.each_below(stmt, |below| {
            if let Below::Block(block) = below {
                visit(block);
            }
        });
    }

    /// The statements of a block and all under them, each before what it
    /// holds. What a `for` does first comes right after it.
    #[must_use]
    pub fn stmts_under(&self, block: BlockId) -> Vec<StmtId> {
        let mut found = Vec::new();
        self.find_stmts(block, &mut found);
        found
    }

    pub(crate) fn find_stmts(&self, block: BlockId, found: &mut Vec<StmtId>) {
        for stmt in &self[block] {
            found.push(*stmt);
            self.each_below(*stmt, |below| match below {
                Below::First(first) => found.push(first),
                Below::Block(inner) => self.find_stmts(inner, found),
                Below::Expr(_) => {}
            });
        }
    }

    /// Whether nothing written after a block runs: it ends by going elsewhere.
    /// See [`Tree::leaves`].
    pub(crate) fn goes_away(&self, block: BlockId, around: Option<&dyn Around>) -> bool {
        let last = self[block].last();
        last.is_some_and(|last| self.leaves(*last, around))
    }

    /// Whether nothing written after a statement runs: it goes elsewhere, as an
    /// `if` does whose sides both do, or calls what is known never to come
    /// back.
    pub(crate) fn leaves(&self, stmt: StmtId, around: Option<&dyn Around>) -> bool {
        let goes_away = |side: BlockId| self.goes_away(side, around);
        match self[stmt].kind {
            StmtKind::Return(_)
            | StmtKind::Break
            | StmtKind::Continue
            | StmtKind::Goto(_)
            | StmtKind::Jump(_) => true,
            StmtKind::If(_, then, other) => goes_away(then) && goes_away(other),
            StmtKind::Expr(expr) => around.is_some_and(|around| self.never_returns(expr, around)),
            _ => false,
        }
    }

    /// Whether an expression calls what never comes back, for all that is known
    /// of the program `around`.
    pub fn never_returns(&self, expr: ExprId, around: &dyn Around) -> bool {
        let ExprKind::Call(call) = self[expr].kind else {
            return false;
        };
        match self[call].callee {
            Callee::Function(address) => around.called(address).never_returns,
            Callee::Named(name) => ouro_library::never_returns(self.texts.get(name)),
            Callee::Value(_) => false,
        }
    }

    /// Whether a block holds no more operations than another one, variables not
    /// counted. Of the larger one it counts only some, as the sides of an `if`
    /// may hold many more that ask the same.
    pub(crate) fn is_no_larger(&self, one: BlockId, other: BlockId) -> bool {
        let mut most = 64;
        loop {
            let [size, beside] = [one, other].map(|block| self.size_within(block, most));
            if size.min(beside) < most {
                return size <= beside;
            }
            most *= 4;
        }
    }

    /// How many operations a block holds, variables not counted. Where it holds
    /// `most` or more, some number that is no less.
    fn size_within(&self, block: BlockId, most: usize) -> usize {
        let mut size = 0;
        for stmt in &self[block] {
            if size >= most {
                break;
            }
            size += self.stmt_size(*stmt, most - size);
        }
        size
    }

    /// The same for a statement.
    fn stmt_size(&self, stmt: StmtId, most: usize) -> usize {
        let mut size = 1;
        self.each_below(stmt, |below| {
            size += match below {
                Below::Expr(expr) => 1 + self.size_of(expr),
                Below::First(first) => self.stmt_size(first, most),
                Below::Block(inner) => self.size_within(inner, most.saturating_sub(size)),
            };
        });
        size
    }

    /// How many operations an expression is, variables not counted.
    pub(crate) fn size_of(&self, expr: ExprId) -> usize {
        let mut size = 0;
        self.each_under(expr, &mut |part| {
            size += usize::from(!matches!(self[part].kind, ExprKind::Var(_)));
        });
        size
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

    /// Every expression of a statement and of all that it holds, in the same
    /// order.
    pub(crate) fn find_exprs_of(&self, stmt: StmtId, found: &mut Vec<ExprId>) {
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
    use crate::small::Small;
    use crate::tree::Arm;

    /// A block with a statement that reads a variable.
    fn reading(small: &mut Small, var: usize) -> BlockId {
        let read = small.read(var);
        small.block([StmtKind::Expr(read)])
    }

    /// The variables of a function, in the order they are used.
    fn used(small: &Small) -> Vec<usize> {
        let exprs = small.tree.all_exprs().into_iter();
        let vars = exprs.filter_map(|expr| match small.tree[expr].kind {
            ExprKind::Var(var) => Some(var.index()),
            _ => None,
        });
        vars.collect()
    }

    #[test]
    fn statements_come_in_the_order_they_run() {
        let mut small = Small::new(5);
        let turns = reading(&mut small, 0);
        let looped = StmtKind::Do(turns, small.read(1));
        // The default first, as `each_below` says.
        let default = reading(&mut small, 3);
        let arm = Arm {
            numbers: smallvec::smallvec![7],
            body: reading(&mut small, 4),
        };
        let ways = small.tree.switch(vec![arm], default);
        let chosen = StmtKind::Switch(small.read(2), ways);
        small.run([looped, chosen]);
        assert_eq!(used(&small), [0, 1, 2, 3, 4]);
    }

    /// A block of so many statements that only read a variable.
    fn so_many(small: &mut Small, count: usize) -> BlockId {
        let reads = (0..count).map(|_| StmtKind::Expr(small.read(0)));
        let reads: Vec<_> = reads.collect();
        small.block(reads)
    }

    #[test]
    fn a_block_that_holds_less_is_told_from_one_that_holds_more() {
        let mut small = Small::new(1);
        let [few, some, many] = [3, 300, 301].map(|count| so_many(&mut small, count));
        // One of them inside of something else counts as much and more.
        let around = StmtKind::If(small.read(0), some, few);
        let around = small.block([around]);
        let order = [few, some, many, around];
        for (at, one) in order.iter().enumerate() {
            for (beside, other) in order.iter().enumerate() {
                assert_eq!(small.tree.is_no_larger(*one, *other), at <= beside);
            }
        }
    }

    #[test]
    fn a_variable_is_used_when_it_is_set() {
        let mut small = Small::new(4);
        let plain = small.set(1, 0);
        let address = small.read(2);
        let (place, value) = (small.tree.deref(address), small.read(3));
        let through = small.tree.assign(place, value);
        small.run([plain, through].map(StmtKind::Expr));
        assert_eq!(used(&small), [0, 1, 2, 3]);
    }
}
