//! Ways out of a loop made a part of its test, and two loops made one.

use super::Branches;
use crate::tree::{BlockId, ExprId, Operator, StmtId, StmtKind};
use crate::uses::Above;

/// The most operations of a question that is asked again after the loop that it
/// ends.
const QUESTION: usize = 5;

impl Branches<'_> {
    /// The test of an `if (t) break;`.
    fn way_out(&self, stmt: StmtId) -> Option<ExprId> {
        let (test, then) = self.edit.tree.lone_branch(stmt)?;
        let only = self.edit.only(then)?;
        (self.edit.tree[only].kind == StmtKind::Break).then_some(test)
    }

    /// A test the other way round, for it to stand somewhere else.
    pub(super) fn turned(&mut self, test: ExprId) -> ExprId {
        let turned = self.edit.tree.negated(test);
        let uses = &mut self.edit.uses;
        uses.set_under(self.edit.tree, turned, Above::Nothing);
        turned
    }

    /// Write `while (a) { if (!b) break; s; }` as `while (a && b) { s; }`, and
    /// `while (a) { x = f(); if (x < 0) break; s; }` as `while (a && (x = f()) >=
    /// 0) { s; }`.
    pub(super) fn asked_first(&mut self, stmt: StmtId) -> Option<()> {
        let tree = &*self.edit.tree;
        let (StmtKind::While(test, body)
        | StmtKind::For {
            test: Some(test),
            body,
            ..
        }) = tree[stmt].kind
        else {
            return None;
        };
        let is_branch = |stmt: &StmtId| tree.branch(*stmt).is_some();
        let at = tree[body].iter().position(is_branch)?;
        let guard = tree[body][at];
        let asked = self.way_out(guard)?;
        // Else the loop would do all it does in its test.
        let does_more = at == 0 || at + 1 < tree[body].len();
        if !does_more || tree.number_of(test).is_some() || !self.begins(guard) {
            return None;
        }
        self.edit.take_out(&[guard]);
        let asked = self.turned(asked);
        let both = self.both(Operator::Both, test, asked);
        self.ask(stmt, both);
        Some(())
    }

    /// Write `while (1) { if (a) return x; if (b) break; s; }` as `while (!a &&
    /// !b) { s; } if (a) return x;`, where `a` is a short question that neither
    /// test can change. What stands before the `return` may not go on with the
    /// loop.
    pub(super) fn asked_twice(&mut self, stmt: StmtId) -> Option<()> {
        let body = self.edit.tree.endless(stmt)?;
        let [(first, asked), (second, last)] = self.two_ways_out(body)?;
        let again = self.edit.copy(asked);
        self.edit.take_out(&[second]);
        self.edit.detach(first);
        self.edit.insert_by(stmt, 1, &[first])?;
        let sides = [again, last].map(|side| self.turned(side));
        let both = self.both(Operator::Both, sides[0], sides[1]);
        self.ask(stmt, both);
        Some(())
    }

    /// The `if (a) return x;` and `if (b) break;` that the block of a loop
    /// begins with, and what they ask, where that can be asked again after the
    /// loop and nothing else leaves it.
    fn two_ways_out(&self, body: BlockId) -> Option<[(StmtId, ExprId); 2]> {
        let tree = &*self.edit.tree;
        let [first, second, _, ..] = tree[body][..] else {
            return None;
        };
        let (asked, then) = tree.lone_branch(first)?;
        let last = self.way_out(second)?;
        let returns = matches!(tree[*tree[then].last()?].kind, StmtKind::Return(_));
        let is_left_once = tree.jumps(body, StmtKind::Break).len() == 1;
        let may_ask = tree.is_idle(asked) && tree.is_idle(last) && tree.size_of(asked) <= QUESTION;
        let fits = returns && !tree.jumps_out(then) && is_left_once && may_ask;
        fits.then_some([(first, asked), (second, last)])
    }

    /// The `break` that alone leaves a loop with these statements, where one of
    /// them is `if (t) break;`.
    fn only_break(&self, turns: BlockId) -> Option<StmtId> {
        let edit = &self.edit;
        let [way] = edit.tree.jumps(turns, StmtKind::Break)[..] else {
            return None;
        };
        let guard = edit.uses.holder_of(edit.uses.block_of(way)?)?;
        self.way_out(guard)?;
        (edit.uses.block_of(guard) == Some(turns)).then_some(way)
    }

    /// Whether a statement is a label that a jump from a block goes to.
    fn is_met(&self, stmt: StmtId, from: BlockId) -> bool {
        let tree = &*self.edit.tree;
        match tree[stmt].kind {
            StmtKind::Label(label) => tree.has(from, StmtKind::Goto(label)),
            _ => false,
        }
    }

    /// Write `while (1) { while (1) { r; if (a) break; s; } t; }` as `while (1)
    /// { r; if (a) { t; continue; } s; }`, where `t` holds no more than `s`, as it
    /// comes to stand deeper. No jump may go there, as none goes into a block.
    pub(super) fn one_loop(&mut self, stmt: StmtId) -> Option<()> {
        let tree = &*self.edit.tree;
        let body = tree.endless(stmt)?;
        let inner = *tree[body].first()?;
        let turns = tree.endless(inner)?;
        let way = self.only_break(turns)?;
        let rest = &tree[body][1..];
        let is_met = rest.iter().any(|stmt| self.is_met(*stmt, turns));
        if is_met || self.holding(rest) >= self.holding(&tree[turns]) {
            return None;
        }
        let then = self.edit.uses.block_of(way)?;
        self.edit.detach(way);
        let mut rest = self.edit.tree[body].split_off(1);
        let last = rest.last().copied();
        if !last.is_some_and(|last| self.edit.tree.leaves(last, Some(self.around))) {
            rest.push(self.edit.tree.stmt(StmtKind::Continue));
        }
        self.edit.insert(then, 0, &rest);
        self.edit.detach(inner);
        let turns = std::mem::take(&mut self.edit.tree[turns]);
        self.edit.insert(body, 0, &turns);
        Some(())
    }

    /// Write `do { s; if (!b) break; } while (a);` as `do { s; } while (b &&
    /// a);`.
    pub(super) fn asked_last(&mut self, stmt: StmtId) -> Option<()> {
        let tree = &*self.edit.tree;
        let StmtKind::Do(body, test) = tree[stmt].kind else {
            return None;
        };
        let guard = *tree[body].last()?;
        let asked = self.way_out(guard)?;
        if !tree.jumps(body, StmtKind::Continue).is_empty() {
            return None;
        }
        self.edit.take_out(&[guard]);
        let asked = self.turned(asked);
        let both = self.both(Operator::Both, asked, test);
        self.ask(stmt, both);
        Some(())
    }
}
