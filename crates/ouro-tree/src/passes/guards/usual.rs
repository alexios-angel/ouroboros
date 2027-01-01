//! What variables usually are, set before a test, and what is done with one
//! that a side only sets to a number.

use super::Guards;
use crate::exprs::lowest_bits;
use crate::liveness::{Followed, Starts};
use crate::tree::{BlockId, ExprId, ExprKind, StmtId, StmtKind, VarId};
use crate::uses::{Above, Found};

/// The most operations of a statement that is done in two places with a
/// `return`.
const STEP: usize = 6;

/// `if (t) { v = 7; } else { b; } f(v); return 0;`, where `b` holds something.
struct Early {
    /// `v`, and the side that sets it.
    var: VarId,
    side: BlockId,
    /// What `v` is then.
    number: ExprKind,
    /// `f(v)`, and the `return`.
    step: ExprId,
    jump: StmtKind,
}

impl Guards<'_> {
    /// Have what variables usually are set before a test, wherever a side of an
    /// `if` does nothing else.
    pub(super) fn set_first(&mut self, stmts: &[StmtId]) -> Option<()> {
        let mut vars = Vec::new();
        let is_usual = |stmt: &&StmtId| {
            let sets = self.may_set_first(**stmt);
            vars.extend(sets.iter().flatten().copied());
            sets.is_some()
        };
        let branches: Vec<_> = stmts.iter().filter(is_usual).copied().collect();
        // Few functions have one, and the walks take long.
        branches.first()?;
        self.edit.uses.find(self.edit.tree, Found::All);
        let followed = Followed::with_steps(&self.edit, vars);
        let starts = Starts::of(&self.edit, followed)?;
        for each in branches {
            self.usual_first(each, &starts);
        }
        Some(())
    }

    /// The variables that sides of an `if` only set, where it has two sides and
    /// one of them does no more. An `else if` would have to stand deeper for one
    /// to be set before it, and what a side that ends early leaves behind stands
    /// less deep.
    fn may_set_first(&self, branch: StmtId) -> Option<Vec<VarId>> {
        let tree = &*self.edit.tree;
        let (test, then, other) = tree.branch(branch)?;
        self.edit.uses.block_of(branch)?;
        if tree[then].is_empty() || tree[other].is_empty() {
            return None;
        }
        let sides = [then, other].map(|side| self.only_sets(side, test));
        let vars = sides
            .into_iter()
            .flatten()
            .reduce(|one, two| [one, two].concat())?;
        let stays =
            !self.edit.nests(branch) || self.goes_on_asking(other) || self.early(branch).is_some();
        (!stays).then_some(vars)
    }

    /// The variables that a side of an `if` sets, where it does nothing else and
    /// may as well do so before the test.
    fn only_sets(&self, side: BlockId, test: ExprId) -> Option<Vec<VarId>> {
        let tree = &*self.edit.tree;
        let vars = tree[side].iter().map(|stmt| tree.usual(*stmt, test));
        vars.collect()
    }

    /// Whether the other side of an `if` is an `else if`, or begins with an `if`
    /// that may be one.
    fn goes_on_asking(&self, other: BlockId) -> bool {
        let tree = &*self.edit.tree;
        let first = tree[other].first().and_then(|first| tree.branch(*first));
        first.is_some_and(|(_, then, _)| tree[other].len() == 1 || tree.goes_away(then, None))
    }

    /// Write `if (t) { a; v = x; } else { v = 7; }` as `v = 7; if (t) { a; v =
    /// x; }`, where `a` does not ask for `v`: a side that only sets variables
    /// may as well do so before the test.
    fn usual_first(&mut self, branch: StmtId, starts: &Starts) -> Option<()> {
        let (test, then, other) = self.edit.tree.branch(branch)?;
        let is_free = |(side, long): &(BlockId, BlockId)| {
            let vars = self.only_sets(*side, test);
            vars.is_some_and(|vars| !vars.iter().any(|var| starts.reads(*long, *var)))
        };
        let mut sides = [(other, then), (then, other)].into_iter();
        let (side, _) = sides.find(is_free)?;
        let first = std::mem::take(&mut self.edit.tree[side]);
        self.edit.insert_by(branch, 0, &first)?;
        self.edit.tidy_branch(branch);
        Some(())
    }

    /// Write `if (t) { v = 7; } else { b; } f(v); return 0;` as `if (t) { f(7);
    /// return 0; } b; f(v); return 0;`, where `b` holds something that then
    /// stands less deep.
    pub(super) fn ended_early(&mut self, branch: StmtId) -> Option<()> {
        let early = self.early(branch)?;
        let set = self.edit.only(early.side)?;
        let step = StmtKind::Expr(early.step);
        let step = self.edit.put_again(step, early.side, 1);
        self.read_as(step, early.var, early.number);
        self.edit.put_again(early.jump, early.side, 2);
        self.edit.take_out(&[set]);
        let (_, then, other) = self.edit.tree.branch(branch)?;
        if early.side == then {
            self.come_out(branch, other);
        } else {
            self.edit.turn(branch);
            self.come_out(branch, then);
        }
        Some(())
    }

    /// Write a number wherever a statement reads a variable.
    fn read_as(&mut self, step: StmtId, var: VarId, number: ExprKind) {
        for place in self.edit.uses_in(var, step) {
            if let Some(read) = self.edit.read_of(place) {
                self.edit.tree[read].kind = number;
                self.edit.uses.set_above(place, Above::Nothing);
            }
        }
    }

    /// An `if` and what comes after it, where that is an [`Early`].
    fn early(&self, branch: StmtId) -> Option<Early> {
        let (_, then, other) = self.edit.tree.branch(branch)?;
        let mut sides = [(then, other), (other, then)].into_iter();
        let (side, (var, number)) = sides.find_map(|(side, other)| {
            let set = self.number_set(side)?;
            let holds = self.edit.holding(&self.edit.tree[other]);
            (holds > 0).then_some((side, set))
        })?;
        let (step, jump) = self.handed_on(branch, var)?;
        Some(Early {
            var,
            side,
            number,
            step,
            jump,
        })
    }

    /// The short `f(v)` that comes after an `if`, and the `return` that comes
    /// next and does not ask for `v`.
    fn handed_on(&self, branch: StmtId, var: VarId) -> Option<(ExprId, StmtKind)> {
        let (edit, tree) = (&self.edit, &*self.edit.tree);
        let after = edit.after(branch)?;
        let step = tree.expr_of(after)?;
        let jump = self.goes_on(after)?;
        let StmtKind::Return(value) = jump else {
            return None;
        };
        let places = edit.uses_in(var, after);
        let is_read = |place: &ExprId| edit.read_of(*place).is_some();
        let fits = tree.size_of(step) <= STEP
            && !places.is_empty()
            && places.iter().all(is_read)
            && !value.is_some_and(|value| tree.uses_var(value, var));
        fits.then_some((step, jump))
    }

    /// The variable that a side of an `if` only sets to a number, and that as
    /// the variable keeps it.
    fn number_set(&self, side: BlockId) -> Option<(VarId, ExprKind)> {
        let tree = &*self.edit.tree;
        let (place, value) = tree.assignment(self.edit.only(side)?)?;
        let var = self.edit.own(place)?;
        let kept = tree.kept_as(tree.number_of(value)?, tree[place].ty)?;
        let wide = tree.whole_bits(place);
        (wide <= u64::BITS).then_some((var, ExprKind::Const(lowest_bits(kept, wide))))
    }
}
