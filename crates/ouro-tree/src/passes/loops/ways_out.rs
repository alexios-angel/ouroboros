//! The way out of a `while (1)` made its test.
//!
//! Where an `if (!t) break;` is the first or the last thing a turn does, it is
//! the loop's test. What stands before it is taken into the test, put before
//! the loop or moved after the test, where the function does the same then.

use super::Loops;
use crate::tree::{BlockId, ExprId, ExprKind, StmtId, StmtKind, VarId};
use crate::uses::Above;

/// The most operations that are written twice so that a loop has a test.
const TWICE: usize = 24;

/// An `if (t) { ...; break; }` that a loop is left by.
#[derive(Clone, Copy)]
pub(super) struct Way {
    /// The statements of the loop.
    pub body: BlockId,
    /// Where among these the `if` stands.
    pub at: usize,
    /// What it asks.
    pub test: ExprId,
    /// What it does where that holds.
    pub then: BlockId,
}

impl Loops<'_> {
    /// A statement of a `while (1)` as a way out of it. What that does before
    /// it leaves will stand after the loop. So every other way out has to do it
    /// as well, and there is none, and it must not go on with the loop.
    pub(super) fn way_out(&self, body: BlockId, at: usize) -> Option<Way> {
        let tree = &*self.edit.tree;
        let StmtKind::If(test, then, other) = tree[*tree[body].get(at)?].kind else {
            return None;
        };
        let leaving = *tree[then].last()?;
        let leaves = tree[leaving].kind == StmtKind::Break && tree[other].is_empty();
        let is_only = || self.is_only_break(body, leaving) && !self.may_stay(then, body);
        let way = Way {
            body,
            at,
            test,
            then,
        };
        (leaves && (tree[then].len() == 1 || is_only())).then_some(way)
    }

    /// Whether nothing but one `break` leaves a loop that way.
    pub(super) fn is_only_break(&self, body: BlockId, leaving: StmtId) -> bool {
        self.edit.tree.jumps(body, StmtKind::Break)[..] == [leaving]
    }

    /// Whether some `continue` goes on with a loop.
    pub(super) fn goes_on(&self, body: BlockId) -> bool {
        !self.edit.tree.jumps(body, StmtKind::Continue).is_empty()
    }

    /// Whether a block in a loop may go on with the loop, or to a label in it.
    fn may_stay(&self, block: BlockId, body: BlockId) -> bool {
        let tree = &*self.edit.tree;
        let goes_to_label = |stmt: StmtId| matches!(tree[stmt].kind, StmtKind::Goto(label) if tree.has_label(body, label));
        self.goes_on(block) || tree.stmts_under(block).into_iter().any(goes_to_label)
    }

    /// The way out that a `while (1)` ends with. A `continue` in a `do` goes to
    /// the test, which in the `while (1)` it skips.
    fn last_way(&self, body: BlockId) -> Option<Way> {
        let last = self.edit.tree[body].len().checked_sub(1)?;
        let way = self.way_out(body, last)?;
        (!self.goes_on(body)).then_some(way)
    }

    /// The first `if` of a `while (1)`, where that is a way out and more of
    /// the loop follows it: with nothing before it, it is the loop's test.
    fn early_way(&self, stmt: StmtId) -> Option<Way> {
        let tree = &*self.edit.tree;
        let body = tree.endless(stmt)?;
        let way = self.way_out(body, self.first_if(body)?)?;
        (way.at + 1 < tree[body].len()).then_some(way)
    }

    fn first_if(&self, body: BlockId) -> Option<usize> {
        let tree = &*self.edit.tree;
        let mut stmts = tree[body].iter();
        stmts.position(|stmt| matches!(tree[*stmt].kind, StmtKind::If(..)))
    }

    /// Write `while (1) { ...; if (t) return v; }` as `while (1) { ...; if (t)
    /// break; } return v;`, and the same of a `goto`, where no `break` leaves
    /// the loop: nothing comes to what stands after it. That is for its first
    /// `if` or its last statement, which can be its test. Gives what stands
    /// after it then.
    pub(super) fn left_by_break(&mut self, stmt: StmtId) -> Option<StmtId> {
        let body = self.edit.tree.endless(stmt)?;
        if self.edit.tree.is_left(body) {
            return None;
        }
        let ways = [
            self.first_if(body),
            self.edit.tree[body].len().checked_sub(1),
        ];
        let mut ways = ways.into_iter().flatten();
        let then = ways.find_map(|at| self.leaves_for_good(body, at))?;
        let leaving = self.edit.tree[then].pop()?;
        let out = self.edit.tree.stmt(StmtKind::Break);
        let end = self.edit.tree[then].len();
        self.edit.insert(then, end, &[out]);
        self.put_after(stmt, &[leaving]);
        Some(leaving)
    }

    /// What an `if` in a loop does, where that ends by leaving the function or
    /// going to a label that is not in the loop.
    fn leaves_for_good(&self, body: BlockId, at: usize) -> Option<BlockId> {
        let tree = &*self.edit.tree;
        let StmtKind::If(_, then, other) = tree[tree[body][at]].kind else {
            return None;
        };
        let leaves = match tree[*tree[then].last()?].kind {
            StmtKind::Return(_) | StmtKind::Jump(_) => true,
            StmtKind::Goto(label) => !tree.has_label(body, label),
            _ => false,
        };
        (leaves && tree[other].is_empty()).then_some(then)
    }

    /// Put statements right after one.
    pub(super) fn put_after(&mut self, stmt: StmtId, stmts: &[StmtId]) {
        if let Some((block, at)) = self.edit.place_of(stmt) {
            self.edit.insert(block, at + 1, stmts);
        }
    }

    /// Undo `left_by_break` where that gave the loop no test.
    pub(super) fn left_at_once(&mut self, stmt: StmtId, leaving: Option<StmtId>) {
        let Some(leaving) = leaving.filter(|leaving| self.edit.before(*leaving) == Some(stmt))
        else {
            return;
        };
        let body = self.edit.tree.endless(stmt);
        let way = body.and_then(|body| self.edit.tree.jumps(body, StmtKind::Break).pop());
        if let Some(way) = way
            && let Some((then, last)) = self.edit.place_of(way)
        {
            self.edit.detach(leaving);
            self.edit.detach(way);
            self.edit.insert(then, last, &[leaving]);
        }
    }

    /// Write `a; while (1) { b; a; }` as `while (1) { a; b; }`, as it was
    /// before a compiler had the loop begin with its second half.
    pub(super) fn unrotated(&mut self, stmt: StmtId) {
        let tree = &*self.edit.tree;
        let (Some(body), Some((block, at))) = (tree.endless(stmt), self.edit.place_of(stmt)) else {
            return;
        };
        let pairs = tree[block][..at].iter().rev().zip(tree[body].iter().rev());
        let is_twice = |(once, again): &(&StmtId, &StmtId)| {
            tree.is_twice(**once, **again) && self.stays_in(**again)
        };
        let twice = pairs.take_while(is_twice).count();
        if twice == 0 || twice == tree[body].len() || self.goes_on(body) {
            return;
        }
        let once = tree[block][at - twice..at].to_vec();
        self.edit.take_out(&once);
        self.edit.tree[body].rotate_right(twice);
    }

    /// Whether no `break` or `continue` in a statement is about a loop around
    /// it.
    fn stays_in(&self, stmt: StmtId) -> bool {
        let tree = &*self.edit.tree;
        let kind = tree[stmt].kind;
        let is_switch = matches!(kind, StmtKind::Switch(..));
        let is_jump = matches!(kind, StmtKind::Break | StmtKind::Continue);
        let mut blocks = tree.blocks_of(stmt).into_iter();
        let stays = |block| {
            let is_left = !is_switch && tree.is_left(block);
            !is_left && !self.goes_on(block)
        };
        self.is_loop(stmt) || !is_jump && blocks.all(stays)
    }

    /// Write `while (1) { x = e; if (!t) break; ... }` as `x = e; while (1) {
    /// if (!t) break; ... }`, where the loop sets `x` only there, and to the
    /// same on every turn.
    pub(super) fn set_before(&mut self, stmt: StmtId) {
        let Some(way) = self.early_way(stmt) else {
            return;
        };
        for _ in 0..way.at {
            let first = self.edit.tree[way.body][0];
            if !self.sets_the_same(first, stmt) {
                return;
            }
            if let Some((block, at)) = self.edit.place_of(stmt) {
                self.edit.detach(first);
                self.edit.insert(block, at, &[first]);
            }
        }
    }

    /// Whether a statement of a loop sets a variable that the loop sets
    /// nowhere else, to what is the same on every turn: it is worked out of
    /// numbers and of variables that the loop does not set.
    fn sets_the_same(&self, stmt: StmtId, whole: StmtId) -> bool {
        let edit = &self.edit;
        let Some((place, value)) = edit.tree.assignment(stmt) else {
            return false;
        };
        let changes = |part: ExprId| match edit.tree[part].kind {
            ExprKind::Read(place) => {
                let own = edit.own(place);
                own.is_none_or(|var| !edit.sets_in(var, whole).is_empty())
            }
            ExprKind::Const(_)
            | ExprKind::Wide(_)
            | ExprKind::Cast(_)
            | ExprKind::Implied(_)
            | ExprKind::Binary(..)
            | ExprKind::Var(_) => false,
            _ => true,
        };
        let var = edit.own(place);
        var.is_some_and(|var| edit.sets_in(var, whole).len() == 1)
            && !edit.tree.any_under(value, &changes)
    }

    /// Write `while (1) { x = f(); if (x < 0) break; ... }` as `while (1) { if
    /// ((x = f()) < 0) break; ... }`, which begins with its test. A variable
    /// that does no more than carry a value to the test goes: `v = f(); *p =
    /// v; if (v < 0) break;` is `if ((*p = f()) < 0) break;`, and `v = *p; *p =
    /// v - 1; if (v < 1) break;` is `if ((*p)-- < 1) break;`.
    pub(super) fn gathered(&mut self, stmt: StmtId) {
        if let Some(way) = self.early_way(stmt) {
            let before = self.edit.tree[way.body][..way.at].to_vec();
            self.set_inside(&before, way.test);
        }
    }

    /// Write `while (1) { v = f(); t = *p; if (v) break; ... }` as `while (1) {
    /// v = f(); if (v) break; t = *p; ... } t = *p;`, which begins with its
    /// test. What two ways both begin with a compiler works out once, before
    /// it is known which is taken.
    pub(super) fn unhoisted(&mut self, stmt: StmtId) {
        let Some(way) = self.early_way(stmt) else {
            return;
        };
        let first = way.at - self.hoisted(&way);
        if first == way.at || !self.can_begin(&way, first) {
            return;
        }
        let after = self.needed(&way, first);
        let exprs = after
            .iter()
            .filter_map(|each| self.edit.tree.expr_of(*each));
        if exprs.map(|expr| self.size(expr)).sum::<usize>() > TWICE {
            return;
        }
        for each in after.iter().rev() {
            self.put_again(*each, way.then);
        }
        self.edit.tree[way.body][first..=way.at].rotate_right(1);
        if first == 1 {
            self.asked_itself(self.edit.tree[way.body][0], way.test);
        }
        self.gathered(stmt);
    }

    /// Whether a way out can be a loop's test once only its `first` statements
    /// come before it: it can be the only way, and take in the one there is.
    fn can_begin(&self, way: &Way, first: usize) -> bool {
        let tree = &*self.edit.tree;
        let before = &tree[way.body][..first];
        let is_taken = match before {
            [] => true,
            [only] => self.taken_in(*only, way.test).is_some(),
            _ => false,
        };
        let leaving = tree[way.then].last();
        self.after.is_some()
            && is_taken
            && tree.is_idle(way.test)
            && leaving.is_some_and(|leaving| self.is_only_break(way.body, *leaving))
    }

    /// How many of the last statements before a way out set a variable that it
    /// does not ask for, and do nothing else.
    fn hoisted(&self, way: &Way) -> usize {
        let tree = &*self.edit.tree;
        let is_hoisted = |stmt: &&StmtId| {
            let Some((place, value)) = tree.assignment(**stmt) else {
                return false;
            };
            let var = self.edit.own(place);
            var.is_some_and(|var| !tree.uses_var(way.test, var)) && tree.is_idle(value)
        };
        let before = tree[way.body][..way.at].iter().rev();
        before.take_while(is_hoisted).count()
    }

    /// Which of the assignments from the `first` statement of a loop to a way
    /// out work out what is read after the loop, or by the way out before it
    /// leaves.
    fn needed(&self, way: &Way, first: usize) -> Vec<StmtId> {
        let tree = &*self.edit.tree;
        let (mut read, mut found) = (Vec::new(), Vec::new());
        for stmt in tree[way.body][first..way.at].iter().rev() {
            if let Some((place, value)) = tree.assignment(*stmt)
                && let Some(var) = tree.var_of(place)
                && (read.contains(&var) || self.is_read_past(way, var))
            {
                tree.each_under(value, &mut |part| read.extend(tree.var_of(part)));
                found.push(*stmt);
            }
        }
        found.reverse();
        found
    }

    /// Whether a way out reads a variable before it leaves the loop, or
    /// something reads it after that.
    fn is_read_past(&self, way: &Way, var: VarId) -> bool {
        let guard = self.edit.tree[way.body][way.at];
        let whole = self.edit.uses.holder_of(way.body);
        let after = self.after.as_ref().zip(whole);
        let mut uses = self.edit.uses_in(var, guard).into_iter();
        after.is_none_or(|(after, whole)| after.reads(whole, var))
            || uses.any(|place| self.edit.read_of(place).is_some())
    }

    /// How many operations a statement is that an expression stands in: itself
    /// and what gives its value among them, and variables not.
    fn size(&self, expr: ExprId) -> usize {
        let mut size = 2;
        self.edit.tree.each_under(expr, &mut |part| {
            let is_place = matches!(self.edit.tree[part].kind, ExprKind::Var(_));
            size += usize::from(!is_place);
        });
        size
    }

    /// Write an expression that is a statement once more, at the start of a
    /// block.
    fn put_again(&mut self, stmt: StmtId, block: BlockId) {
        if let Some(expr) = self.edit.tree.expr_of(stmt) {
            let expr = self.edit.tree.copy(expr);
            let stmt = self.edit.tree.stmt(StmtKind::Expr(expr));
            self.edit.insert(block, 0, &[stmt]);
            self.edit.uses.add_made(self.edit.tree, stmt);
        }
    }

    /// Write `while (1) { if (!t) { a; break; } ... }` as `while (t) { ... }
    /// a;`, and `while (1) { ...; if (!t) { a; break; } }` as `do { ... } while
    /// (t); a;`. Where something else leaves the loop too, `a` has to be
    /// nothing.
    pub(super) fn promoted(&mut self, stmt: StmtId) {
        let Some(body) = self.edit.tree.endless(stmt) else {
            return;
        };
        let first = self.way_out(body, 0);
        let Some(way) = first.or_else(|| self.last_way(body)) else {
            return;
        };
        let test = self.edit.tree.negated(way.test);
        self.edit.tree[body].remove(way.at);
        self.edit.tree[stmt].kind = if first.is_some() {
            StmtKind::While(test, body)
        } else {
            StmtKind::Do(body, test)
        };
        self.edit
            .uses
            .set_under(self.edit.tree, test, Above::Stmt(stmt));
        let mut leaving = std::mem::take(&mut self.edit.tree[way.then]);
        leaving.pop();
        self.put_after(stmt, &leaving);
    }
}
