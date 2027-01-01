//! What several passes ask of a statement: what it sets, how it steps a
//! variable, and which jumps are about the loop it stands in.

use crate::around::Around;
use crate::editor::Editor;
use crate::tree::{BlockId, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, VarId};
use crate::walk::{Below, Parts};

impl Operator {
    /// Whether a `for` steps its counter by it.
    pub(crate) const fn steps(self) -> bool {
        use Operator::{Add, Div, Left, Mul, Right, Sub};
        matches!(self, Add | Sub | Mul | Div | Left | Right)
    }
}

impl Tree {
    /// The expression that a statement is.
    pub(crate) fn expr_of(&self, stmt: StmtId) -> Option<ExprId> {
        match self[stmt].kind {
            StmtKind::Expr(expr) => Some(expr),
            _ => None,
        }
    }

    /// The place and the value of a statement `x = e;`.
    pub(crate) fn assignment(&self, stmt: StmtId) -> Option<(ExprId, ExprId)> {
        match self[self.expr_of(stmt)?].kind {
            ExprKind::Assign(None, place, value) => Some((place, value)),
            _ => None,
        }
    }

    /// Whether a statement is `x = e;` for a variable `x`.
    pub(crate) fn sets(&self, stmt: StmtId, var: VarId) -> bool {
        let set = self.assignment(stmt);
        set.is_some_and(|(place, _)| self.var_of(place) == Some(var))
    }

    /// The test and the two sides of an `if`.
    pub(crate) fn branch(&self, stmt: StmtId) -> Option<(ExprId, BlockId, BlockId)> {
        match self[stmt].kind {
            StmtKind::If(test, then, other) => Some((test, then, other)),
            _ => None,
        }
    }

    /// The test and the first side of an `if` with no `else`.
    pub(crate) fn lone_branch(&self, stmt: StmtId) -> Option<(ExprId, BlockId)> {
        let (test, then, other) = self.branch(stmt)?;
        self[other].is_empty().then_some((test, then))
    }

    /// Whether a statement may run again what it holds.
    pub(crate) fn is_loop(&self, stmt: StmtId) -> bool {
        let kind = self[stmt].kind;
        matches!(
            kind,
            StmtKind::While(..) | StmtKind::Do(..) | StmtKind::For { .. }
        )
    }

    /// The statements of a `while (1)`.
    pub(crate) fn endless(&self, stmt: StmtId) -> Option<BlockId> {
        let StmtKind::While(test, body) = self[stmt].kind else {
            return None;
        };
        let number = self.number_of(test);
        number.is_some_and(|number| number != 0).then_some(body)
    }

    /// The jumps of a kind that are about the loop which has these statements:
    /// each `break` that leaves it, or each `continue` that goes on with it.
    pub(crate) fn jumps(&self, body: BlockId, kind: StmtKind) -> Parts<StmtId> {
        let mut found = Parts::new();
        self.find_jumps(body, kind, &mut found);
        found
    }

    /// Whether a label, or a jump to one, stands in a block or under it.
    pub(crate) fn has(&self, block: BlockId, kind: StmtKind) -> bool {
        let mut stmts = self.stmts_under(block).into_iter();
        stmts.any(|stmt| self[stmt].kind == kind)
    }

    /// Whether a jump goes out of a block to another statement of the function.
    pub(crate) fn jumps_out(&self, block: BlockId) -> bool {
        let is_out = |stmt: StmtId| match self[stmt].kind {
            StmtKind::Goto(label) => !self.has(block, StmtKind::Label(label)),
            StmtKind::Jump(_) => true,
            _ => false,
        };
        let mut kinds = [StmtKind::Break, StmtKind::Continue].into_iter();
        kinds.any(|kind| !self.jumps(block, kind).is_empty())
            || self.stmts_under(block).into_iter().any(is_out)
    }

    fn find_jumps(&self, block: BlockId, kind: StmtKind, found: &mut Parts<StmtId>) {
        for stmt in &self[block] {
            let held = self[*stmt].kind;
            // Any in such a one is about that.
            let is_own = match held {
                StmtKind::Switch(..) => kind == StmtKind::Break,
                _ => self.is_loop(*stmt),
            };
            if held == kind {
                found.push(*stmt);
            }
            if !is_own {
                self.each_block(*stmt, |inner| self.find_jumps(inner, kind, found));
            }
        }
    }

    /// Whether a statement is an expression that does not use a variable, so
    /// that one that only sets that from itself and numbers may move past it.
    pub(crate) fn leaves_alone(&self, stmt: StmtId, var: VarId) -> bool {
        let expr = self.expr_of(stmt);
        expr.is_some_and(|expr| !self.uses_var(expr, var))
    }

    /// The variable `x` of a statement `x = x + k;`, `x += k;` or `x++;`, for
    /// `k` a number and `+` any operator that a `for` steps by.
    fn step_of(&self, stmt: StmtId) -> Option<VarId> {
        let is_number = |value| self.number_of(value).is_some();
        let (op, place, value) = match self[self.expr_of(stmt)?].kind {
            ExprKind::Step { place, .. } => return self.var_of(place),
            ExprKind::Assign(op, place, value) => (op, place, value),
            _ => return None,
        };
        let is_step = match self[value].kind {
            _ if op.is_some_and(Operator::steps) && is_number(value) => true,
            ExprKind::Binary(op, left, right) => {
                op.steps() && is_number(right) && self.reads(left, place)
            }
            _ => false,
        };
        self.var_of(place).filter(|_| is_step)
    }
}

impl Editor<'_> {
    /// Whether what a statement holds stands one deeper than it does. What the
    /// `if` of an `else if` holds does not: it goes on with the first.
    pub(crate) fn nests(&self, stmt: StmtId) -> bool {
        let tree = &*self.tree;
        match tree[stmt].kind {
            StmtKind::If(..) => {
                let block = self.uses.block_of(stmt);
                let first = self.holder(stmt).and_then(|holder| tree.branch(holder));
                let is_else = first.is_some_and(|(.., other)| Some(other) == block);
                !is_else || block.and_then(|block| self.only(block)).is_none()
            }
            StmtKind::Switch(..) => true,
            _ => tree.is_loop(stmt),
        }
    }

    /// How many loops, choices and branches statements hold and are.
    pub(crate) fn holding(&self, stmts: &[StmtId]) -> usize {
        let tree = &*self.tree;
        let mut count = 0;
        let mut add_choice = |part: ExprId| {
            count += usize::from(matches!(tree[part].kind, ExprKind::Choose(..)));
        };
        let mut nested = 0;
        for stmt in stmts {
            nested += usize::from(self.nests(*stmt));
            tree.each_below(*stmt, |below| match below {
                Below::Expr(expr) if self.uses.has_choice() => {
                    tree.each_under(expr, &mut add_choice);
                }
                Below::Expr(_) => {}
                Below::First(first) => nested += self.holding(&[first]),
                Below::Block(block) => nested += self.holding(&tree[block]),
            });
        }
        count + nested
    }

    /// Write `return f();` as `f();` where `f` never comes back, and no
    /// `return` after such a call.
    pub(crate) fn last_calls(&mut self, stmts: &[StmtId], around: &dyn Around) {
        let calls = stmts.iter().filter(|stmt| self.called_last(**stmt, around));
        let calls: Vec<_> = calls.copied().collect();
        let is_return = |stmt: &StmtId| matches!(self.tree[*stmt].kind, StmtKind::Return(_));
        let behind = calls.iter().filter_map(|call| self.after(*call));
        let returns: Vec<_> = behind.filter(is_return).collect();
        self.take_out(&returns);
    }

    /// Have a call that never comes back be a statement by itself, and say
    /// whether one is such a call.
    fn called_last(&mut self, stmt: StmtId, around: &dyn Around) -> bool {
        let (StmtKind::Expr(value) | StmtKind::Return(Some(value))) = self.tree[stmt].kind else {
            return false;
        };
        // No bit of it is asked for, so that no cast matters.
        let call = self.tree.lowest(value, 0);
        let is_last = self.tree.never_returns(call, around);
        if is_last {
            self.put(value, call);
            self.tree[stmt].kind = StmtKind::Expr(value);
        }
        is_last
    }

    /// Write `while (t) { ...; x++; s; }` as `while (t) { ...; s; x++; }`,
    /// where `x` is a variable that the test reads and `s` expressions that do
    /// not use it: the step goes last, where a `for` has it.
    pub(crate) fn sink_step(&mut self, stmt: StmtId) {
        let StmtKind::While(test, body) = self.tree[stmt].kind else {
            return;
        };
        let tree = &*self.tree;
        let counter = |each: StmtId| {
            let var = tree.step_of(each);
            var.filter(|var| tree.reads_var(test, *var))
        };
        let mut last = tree[body].iter().enumerate().rev();
        let Some((at, var)) = last.find_map(|(at, each)| Some((at, counter(*each)?))) else {
            return;
        };
        let mut after = tree[body][at + 1..].iter();
        let is_own = !self.uses.has_address(var);
        if is_own && after.all(|each| tree.leaves_alone(*each, var)) {
            self.tree[body][at..].rotate_left(1);
        }
    }
}
