//! Sides that leave early, so that what the other side holds stands less deep.
//!
//! Where nothing is left to do after an `if` but to go on with a loop, or to
//! leave it or the function, the side with little to do can say so: `if (t) {
//! a; continue; } b;` holds `b` one level less deep than `if (t) { a; } else {
//! b; }`. Where both ways leave already, the one that holds less is the one to
//! stand in the `if`.

mod answers;
mod usual;

use crate::around::Around;
use crate::editor::Editor;
use crate::passes::loops::Loops;
use crate::tree::{BlockId, StmtId, StmtKind, Tree};
use crate::ty::Ty;
use crate::uses::Above;

/// The most operations of a value that is returned in two places.
const SHORT: usize = 4;

/// Have a side with little to do leave, where nothing is left to do after its
/// `if`.
pub fn guards(tree: &mut Tree, around: &dyn Around) {
    let edit = Editor::new(tree);
    let mut pass = Guards { edit, around };
    let stmts = pass.edit.tree.all_stmts();
    pass.answered(&stmts);
    // Each before what it holds, which stands less deep by then.
    for each in &stmts {
        pass.shallower(*each);
    }
    pass = pass.promoted(&stmts);
    pass.set_first(&stmts);
    pass.truths();
    debug_assert!(pass.edit.uses.are_of(pass.edit.tree));
}

/// A function while its sides are made to leave early.
struct Guards<'t> {
    edit: Editor<'t>,
    around: &'t dyn Around,
}

impl Guards<'_> {
    /// Have what an `if` holds stand less deep by each rule that fits it.
    fn shallower(&mut self, branch: StmtId) {
        let is_there = self.edit.uses.block_of(branch).is_some();
        if is_there && self.edit.nests(branch) {
            self.turned(branch);
            self.guarded(branch);
            self.ended_early(branch);
            self.one_more_case(branch);
        }
    }

    /// Give each loop a test that may have one by now: two tests joined since
    /// the loops were written may be all that one begins with.
    fn promoted(self, stmts: &[StmtId]) -> Self {
        let Self { edit, around } = self;
        let mut loops = Loops { edit, after: None };
        for each in stmts {
            loops.promoted(*each);
        }
        let edit = loops.edit;
        Self { edit, around }
    }

    /// The statement that comes next: in its block, or after the `if` of which
    /// that is a side.
    fn next(&self, stmt: StmtId) -> Option<StmtId> {
        let after = self.edit.after(stmt);
        after.or_else(|| {
            let holder = self.edit.holder(stmt)?;
            self.edit.tree.branch(holder)?;
            self.next(holder)
        })
    }

    /// The loop or `switch` that a statement stands in, past each `if`. None
    /// for one of the function's own.
    fn outside(&self, stmt: StmtId) -> Option<StmtId> {
        let holder = self.edit.holder(stmt)?;
        match self.edit.tree.branch(holder) {
            Some(_) => self.outside(holder),
            None => Some(holder),
        }
    }

    /// A jump to where control goes after a statement, where one can say that:
    /// the one that comes next, if it is short, and in the last place of a loop
    /// or of a function that gives nothing `continue` or `return`.
    fn goes_on(&self, stmt: StmtId) -> Option<StmtKind> {
        let tree = &*self.edit.tree;
        if let Some(next) = self.next(stmt) {
            let is_short = match tree[next].kind {
                StmtKind::Break | StmtKind::Continue | StmtKind::Return(None) => true,
                StmtKind::Return(Some(value)) => tree.size_of(value) <= SHORT,
                _ => false,
            };
            return is_short.then_some(tree[next].kind);
        }
        match self.outside(stmt) {
            Some(whole) => tree.is_loop(whole).then_some(StmtKind::Continue),
            None => (tree.gives == Ty::VOID).then_some(StmtKind::Return(None)),
        }
    }

    /// Have a block end with a jump that stands elsewhere, where it does not
    /// leave yet.
    fn leave_by(&mut self, block: BlockId, jump: StmtKind) {
        if !self.edit.tree.goes_away(block, Some(self.around)) {
            let end = self.edit.tree[block].len();
            self.edit.put_again(jump, block, end);
        }
    }

    /// Whether some statements are or hold a label. A jump may lead there,
    /// which it had better not do once they stand in a side.
    fn led_to(&self, stmts: &[StmtId]) -> bool {
        let tree = &*self.edit.tree;
        stmts.iter().any(|stmt| {
            let mut blocks = tree.blocks_of(*stmt).into_iter();
            matches!(tree[*stmt].kind, StmtKind::Label(_))
                || blocks.any(|block| self.led_to(&tree[block]))
        })
    }

    /// Whether a side of an `if` holds more loops, choices and branches than some
    /// statements do.
    fn holds_more(&self, side: BlockId, stmts: &[StmtId]) -> bool {
        let mut more = self.edit.holding(&self.edit.tree[side]);
        stmts.iter().all(|stmt| {
            more = more.saturating_sub(self.edit.holding(&[*stmt]));
            more > 0
        })
    }

    /// Whether an `if` has no `else` and holds a way out.
    fn is_way_out(&self, branch: StmtId) -> bool {
        let tree = &*self.edit.tree;
        let held = tree.lone_branch(branch);
        held.is_some_and(|(_, then)| tree.goes_away(then, Some(self.around)))
    }

    /// Write `if (t) { a; return; } b; return;` as `if (!t) { b; return; } a;
    /// return;`, where more in `a` then stands less deep than in `b` stands
    /// deeper.
    fn turned(&mut self, branch: StmtId) -> Option<()> {
        let (_, then, other) = self.edit.tree.branch(branch)?;
        let (block, at) = self.edit.place_of(branch)?;
        let rest = &self.edit.tree[block][at + 1..];
        if !self.is_way_out(branch) || !self.holds_more(then, rest) || self.led_to(rest) {
            return None;
        }
        let last = *rest.last()?;
        if !self.edit.tree.leaves(last, Some(self.around)) {
            let jump = self.goes_on(last)?;
            self.leave_by(block, jump);
        }
        let rest = self.edit.tree[block].split_off(at + 1);
        self.edit.insert(other, 0, &rest);
        self.edit.turn(branch);
        self.come_out(branch, then);
        Some(())
    }

    /// Have what a side of an `if` holds stand after that.
    fn come_out(&mut self, branch: StmtId, side: BlockId) {
        let held = std::mem::take(&mut self.edit.tree[side]);
        self.edit.insert_by(branch, 1, &held);
    }

    /// An `if` and each `else if` after it.
    fn row(&self, branch: StmtId) -> Vec<StmtId> {
        let next = |link: &StmtId| {
            let (.., other) = self.edit.tree.branch(*link)?;
            let only = self.edit.only(other)?;
            self.edit.tree.branch(only).map(|_| only)
        };
        std::iter::successors(Some(branch), next).collect()
    }

    /// How many loops, choices and branches a statement stands in.
    fn depth(&self, stmt: StmtId) -> usize {
        let holder = |stmt: &StmtId| self.edit.holder(*stmt);
        let holders = std::iter::successors(holder(&stmt), holder);
        holders.filter(|each| self.edit.nests(*each)).count()
    }

    /// Write `if (t) { a; } else { b; }` as `if (t) { a; continue; } b;`, or as
    /// `if (!t) { b; continue; } a;`, where what comes out of its side holds
    /// something that then stands less deep. A row of `else if`s is taken apart
    /// whole.
    fn guarded(&mut self, branch: StmtId) -> Option<()> {
        let jump = self.goes_on(branch)?;
        let row = self.row(branch);
        let last = *row.last()?;
        let (_, then, other) = self.edit.tree.branch(last)?;
        let [first, second] = [then, other].map(|side| self.edit.holding(&self.edit.tree[side]));
        // Each `else if` that becomes an `if` costs as much as it stands deep.
        if first.max(second) <= self.depth(branch) * (row.len() - 1) {
            return None;
        }
        if first > second {
            self.edit.turn(last);
        }
        for link in row {
            let (_, then, other) = self.edit.tree.branch(link)?;
            self.leave_by(then, jump);
            self.come_out(link, other);
        }
        Some(())
    }

    /// Write `else { if (t) { a; return; } b; }` as `else if (t) { a; return; }
    /// else { b; }`.
    fn one_more_case(&mut self, branch: StmtId) -> Option<()> {
        let tree = &*self.edit.tree;
        let (.., other) = tree.branch(branch)?;
        let (.., block) = tree.branch(self.edit.holder(branch)?)?;
        let rest = tree[block].strip_prefix(&[branch])?;
        if !self.is_way_out(branch) || self.led_to(rest) {
            return None;
        }
        let rest = self.edit.tree[block].split_off(1);
        self.edit.insert(other, 0, &rest);
        Some(())
    }

    /// Have a function that says whether something holds give back its last
    /// test.
    fn truths(&mut self) {
        if self.edit.tree.gives == Ty::BOOL {
            for each in self.edit.tree.all_stmts() {
                self.tested(each);
            }
        }
    }

    /// The number that a statement returns.
    fn returned(&self, stmt: StmtId) -> Option<i128> {
        match self.edit.tree[stmt].kind {
            StmtKind::Return(value) => self.edit.tree.number_of(value?),
            _ => None,
        }
    }

    /// Write `if (t) return true; return false;` as `return t;`.
    fn tested(&mut self, last: StmtId) -> Option<()> {
        let branch = self.edit.before(last)?;
        let (test, then) = self.edit.tree.lone_branch(branch)?;
        let held = self.edit.only(then)?;
        if (self.returned(held)?, self.returned(last)?) != (1, 0) {
            return None;
        }
        self.edit.take_out(&[branch]);
        self.edit.tree[last].kind = StmtKind::Return(Some(test));
        self.edit.uses.set_above(test, Above::Stmt(last));
        Some(())
    }
}
