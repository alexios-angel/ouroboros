//! Branches kept few and shallow, as a person writes them.
//!
//! A machine, a macro or a puzzle nests what can stand side by side, and writes
//! twice what can stand once. Two tests of which one stands in the other, and
//! which choose nothing else, become one `a && b`, and a way out that a loop
//! begins or ends with becomes a part of the loop's test. Two tests that lead
//! to the same become one `a || b`, and what both sides of an `if` begin or end
//! with comes before or after it. A way that changes nothing is not written.

mod choices;
mod leaps;
mod loop_tests;
mod same_ways;

use crate::around::Around;
use crate::editor::Editor;
use crate::tree::{BlockId, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, VarId};
use crate::ty::Ty;
use crate::uses::Above;
use crate::walk::{Below, Parts};

/// The most operations that work out a value which a variable is set to before
/// a test, needed or not.
const USUAL: usize = 5;

/// Join tests that stand one in another or lead to the same, and write once
/// what two ways have in common.
pub fn branches(tree: &mut Tree, around: &dyn Around) {
    let edit = Editor::new(tree);
    let stmts = edit.tree.all_stmts();
    let mut pass = Branches { edit, around };
    // Each comes after what it holds and what follows it, as those are by then.
    // It ends, as each rule leaves a statement or a jump less, or one that no
    // rule fits any more.
    for each in stmts.into_iter().rev() {
        while pass.edit.uses.block_of(each).is_some() && pass.flatten(each) {}
    }
    debug_assert!(pass.edit.uses.are_of(pass.edit.tree));
}

/// A function while its branches become few and shallow.
struct Branches<'t> {
    edit: Editor<'t>,
    around: &'t dyn Around,
}

/// Writes a statement in one way flatter. None where that can't be.
type Rule<'t> = fn(&mut Branches<'t>, StmtId) -> Option<()>;

impl<'t> Branches<'t> {
    /// Write a statement flatter by the first rule that fits it. Gives whether
    /// one does.
    fn flatten(&mut self, stmt: StmtId) -> bool {
        let rules: &[Rule<'t>] = match self.edit.tree[stmt].kind {
            StmtKind::Expr(_) => &[Self::kept_else, Self::passed_on],
            StmtKind::If(..) => &[
                Self::leapt,
                Self::joined,
                Self::ended_alike,
                Self::began_alike,
                Self::one_value,
                Self::either,
                Self::second,
            ],
            StmtKind::While(..) => &[Self::asked_first, Self::asked_twice, Self::one_loop],
            StmtKind::For { .. } => &[Self::asked_first],
            StmtKind::Do(..) => &[Self::asked_last],
            _ => &[],
        };
        rules.iter().any(|rule| rule(self, stmt).is_some())
    }

    /// Whether what a statement holds stands one deeper than it does. What the
    /// `if` of an `else if` holds does not: it goes on with the first.
    fn nests(&self, stmt: StmtId) -> bool {
        let (edit, tree) = (&self.edit, &*self.edit.tree);
        match tree[stmt].kind {
            StmtKind::If(..) => {
                let block = edit.uses.block_of(stmt);
                let holder = block.and_then(|block| edit.uses.holder_of(block));
                let first = holder.and_then(|holder| tree.branch(holder));
                let is_else = first.is_some_and(|(.., other)| Some(other) == block);
                !is_else || block.and_then(|block| edit.only(block)).is_none()
            }
            StmtKind::Switch(..) => true,
            _ => tree.is_loop(stmt),
        }
    }

    /// How many loops, choices and branches statements hold and are.
    fn holding(&self, stmts: &[StmtId]) -> usize {
        let tree = &*self.edit.tree;
        let mut count = 0;
        let mut add_choice = |part: ExprId| {
            count += usize::from(matches!(tree[part].kind, ExprKind::Choose(..)));
        };
        let mut nested = 0;
        for stmt in stmts {
            nested += usize::from(self.nests(*stmt));
            tree.each_below(*stmt, |below| match below {
                Below::Expr(expr) => tree.each_under(expr, &mut add_choice),
                Below::First(first) => nested += self.holding(&[first]),
                Below::Block(block) => nested += self.holding(&tree[block]),
            });
        }
        count + nested
    }

    /// Two tests as one, `a && b` or `a || b`: the second is asked after the
    /// first, and only where it has to be.
    fn both(&mut self, op: Operator, first: ExprId, second: ExprId) -> ExprId {
        let tree = &mut *self.edit.tree;
        // `a && (b && c)` is `(a && b) && c`, which needs no brackets.
        let (mut holder, mut next) = (None, second);
        while let ExprKind::Binary(joins, left, _) = tree[next].kind
            && joins == op
        {
            (holder, next) = (Some(next), left);
        }
        let made = tree.binary(op, first, next, Ty::BOOL);
        let mut whole = made;
        if let Some(holder) = holder
            && let ExprKind::Binary(_, left, _) = &mut tree[holder].kind
        {
            *left = made;
            self.edit.uses.set_above(made, Above::Expr(holder));
            whole = second;
        }
        for side in [first, next] {
            self.edit.uses.set_above(side, Above::Expr(made));
        }
        whole
    }

    /// Have a statement ask something else.
    fn ask(&mut self, stmt: StmtId, asked: ExprId) {
        match &mut self.edit.tree[stmt].kind {
            StmtKind::If(test, ..)
            | StmtKind::While(test, _)
            | StmtKind::Do(_, test)
            | StmtKind::For {
                test: Some(test), ..
            } => *test = asked,
            _ => return,
        }
        self.edit.uses.set_above(asked, Above::Stmt(stmt));
    }

    /// Whether a block begins with an `if`, once what is set right before that
    /// is set in its test. What adds to a sum stays a statement: it is work, and
    /// no part of a question.
    fn begins(&mut self, branch: StmtId) -> bool {
        let tree = &*self.edit.tree;
        let Some((test, ..)) = tree.branch(branch) else {
            return false;
        };
        let Some((block, at)) = self.edit.place_of(branch) else {
            return false;
        };
        let before = Parts::from_slice(&tree[block][..at]);
        let adds = |stmt: &StmtId| {
            let made = tree.expr_of(*stmt).map(|expr| tree[expr].kind);
            matches!(made, Some(ExprKind::Assign(Some(_), ..)))
        };
        if !before.iter().any(adds) {
            self.edit.set_inside(&before, test);
        }
        self.edit.tree[block].first() == Some(&branch)
    }

    /// Write `if (a) { if (b) { s; } }` as `if (a && b) { s; }`, and `if (a) {
    /// x = f(); if (x < 0) { s; } }` as `if (a && (x = f()) < 0) { s; }`.
    fn joined(&mut self, branch: StmtId) -> Option<()> {
        let (test, then) = self.edit.tree.lone_branch(branch)?;
        let inner = *self.edit.tree[then].last()?;
        let (asked, held) = self.edit.tree.lone_branch(inner)?;
        if !self.begins(inner) {
            self.set_before(branch, test, then)?;
        }
        self.edit.detach(inner);
        let held = std::mem::take(&mut self.edit.tree[held]);
        self.edit.insert(then, 0, &held);
        let both = self.both(Operator::Both, test, asked);
        self.ask(branch, both);
        Some(())
    }

    /// Have what an `if` sets before its last statement set before it, where
    /// only the `if` asks for that: `if (a) { v = x + 1; if (b) ... }` as
    /// `v = x + 1; if (a) { if (b) ... }`.
    fn set_before(&mut self, branch: StmtId, test: ExprId, then: BlockId) -> Option<()> {
        let tree = &*self.edit.tree;
        let count = tree[then].len().checked_sub(1)?;
        let mut first = tree[then][..count].iter();
        let is_free = |stmt: &StmtId| {
            let var = self.usual(*stmt, test);
            var.is_some_and(|var| self.is_set_first(var, branch, then))
        };
        if !self.nests(branch) || !first.all(is_free) {
            return None;
        }
        let first: Vec<_> = self.edit.tree[then].drain(..count).collect();
        self.edit.insert_by(branch, 0, &first)
    }

    /// The variable that a statement sets, where it does nothing else and can as
    /// well be done before a test: that does not use the variable, nor change
    /// what it is set to.
    fn usual(&self, stmt: StmtId, test: ExprId) -> Option<VarId> {
        let tree = &*self.edit.tree;
        let (place, value) = tree.assignment(stmt)?;
        let var = tree.var_of(place)?;
        let is_read = |part: ExprId| matches!(tree[part].kind, ExprKind::Read(_));
        let is_free = !tree.uses_var(test, var)
            && tree.always_works(value)
            && tree.size_of(value) <= USUAL
            && (tree.is_idle(test) || !tree.any_under(value, &is_read));
        is_free.then_some(var)
    }

    /// Whether nothing but an `if` uses a local variable, and that sets it
    /// first: a turn of a loop may ask for what the one before it set.
    fn is_set_first(&self, var: VarId, branch: StmtId, then: BlockId) -> bool {
        let (edit, tree) = (&self.edit, &*self.edit.tree);
        let mut stmts = tree[then].iter();
        let first = stmts.find(|stmt| !tree.leaves_alone(**stmt, var));
        let set = first.and_then(|first| tree.assignment(*first));
        edit.uses.declared_by(var).is_some()
            && edit.uses_in(var, branch).len() == edit.count_uses(var)
            && set.is_some_and(|(place, value)| {
                tree.var_of(place) == Some(var) && !tree.uses_var(value, var)
            })
    }

    /// Write `if (a) { if (b) { s; } } else { r; }` as `if (!a) { r; } else if
    /// (b) { s; }`, as what the second side asks stands no deeper than the first
    /// test. Of two sides that ask, the one that holds more comes second.
    fn second(&mut self, branch: StmtId) -> Option<()> {
        let (_, then, other) = self.edit.tree.branch(branch)?;
        if self.edit.tree[other].is_empty() {
            return None;
        }
        let holds = |pass: &Self, side: BlockId| pass.holding(&pass.edit.tree[side]);
        let is_second = self.asks(other) && holds(self, then) <= holds(self, other) + 1;
        if is_second || !self.asks(then) {
            return None;
        }
        self.edit.turn(branch);
        Some(())
    }

    /// Whether a block is no more than an `if`, once what is set right before
    /// that is set in its test, and a choice between two values is written as
    /// one.
    fn asks(&mut self, block: BlockId) -> bool {
        if let Some(only) = self.edit.only(block) {
            self.parted(only);
        }
        let last = self.edit.tree[block].last().copied();
        last.is_some_and(|last| self.begins(last))
    }
}
