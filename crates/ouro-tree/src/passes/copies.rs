//! Writes a value where it is read, and not first into a variable that only
//! carries it there.
//!
//! | There                               | Written          |
//! |-------------------------------------|------------------|
//! | `x = a + 1; f(x);`                  | `f(a + 1);`      |
//! | `if (t) { x = a; } else { x = b; }` | `x = t ? a : b;` |
//! | `if (t) { x = 1; } else { x = 0; }` | `x = t;`         |
//! | `x = *p; *p = x + 1;`               | `x = (*p)++;`    |
//!
//! After rev.ng's Clift transforms, read for their ideas. None of their code
//! is here.

use crate::editor::Editor;
use crate::tree::{BlockId, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree};
use crate::ty::Ty;
use crate::uses::Above;

/// Write a value where it is read where only the next statement reads the
/// variable it is put in, and two arms that set one variable as one `?:`.
///
/// `entry` is where the function begins, which tells its calls of itself.
/// Gives whether the function changes anything that its caller could see.
pub fn copies(tree: &mut Tree, entry: u64) -> bool {
    let mut edit = Editor::new(tree);
    let stmts = edit.all_stmts();
    let changes = edit.settle(entry);
    let mut pass = Copies { edit, gone: vec![] };
    // The innermost first, so that an arm made one assignment can be chosen in
    // turn.
    for stmt in stmts.iter().rev() {
        pass.choose_arms(*stmt);
        pass.edit.sink_step(*stmt);
    }
    for block in pass.blocks(&stmts) {
        pass.carry(block);
    }
    let Copies { mut edit, gone } = pass;
    edit.take_out(&gone);
    edit.keep();
    changes
}

struct Copies<'t> {
    edit: Editor<'t>,
    /// What declares the variables that nothing uses any more.
    gone: Vec<StmtId>,
}

/// One statement in the place of two that follow one another.
impl Copies<'_> {
    /// The blocks of the function, by its statements.
    fn blocks(&self, stmts: &[StmtId]) -> Vec<BlockId> {
        let tree = &*self.edit.tree;
        let mut found: Vec<_> = tree.body.into_iter().collect();
        for stmt in stmts {
            tree.each_block(*stmt, |block| found.push(block));
        }
        found
    }

    /// Join the statements of a block that can be.
    fn carry(&mut self, block: BlockId) {
        let mut joined = Vec::new();
        for at in 1..self.edit.tree[block].len() {
            let [before, stmt] = [at - 1, at].map(|at| self.edit.tree[block][at]);
            if self.step_past(before, stmt).is_some() {
                joined.push(stmt);
            }
        }
        if !joined.is_empty() {
            self.edit.tree[block].retain(|stmt| !joined.contains(stmt));
        }
        if !joined.is_empty() || !self.is_arm(block) {
            self.fold(block);
        }
    }

    /// Whether a block is an arm of an `if`: what stands there was folded
    /// already.
    fn is_arm(&self, block: BlockId) -> bool {
        let holder = self.edit.uses.holder_of(block);
        holder.is_some_and(|holder| matches!(self.edit.tree[holder].kind, StmtKind::If(..)))
    }

    /// Write what each statement of a block sets into the next one where that
    /// can be, from the first to the last.
    fn fold(&mut self, block: BlockId) {
        let count = self.edit.tree[block].len();
        let mut kept = 0;
        for at in 0..count {
            let stmt = self.edit.tree[block][at];
            while kept > 0 && self.write_into(self.edit.tree[block][kept - 1], stmt) {
                kept -= 1;
            }
            if kept < at {
                self.edit.tree[block][kept] = stmt;
            }
            kept += 1;
        }
        if kept < count {
            self.edit.tree[block].truncate(kept);
        }
    }

    /// Write the value that one statement sets where the next one reads it,
    /// when nothing else reads the variable and the move changes nothing that
    /// either does. Gives whether it is done.
    fn write_into(&mut self, before: StmtId, stmt: StmtId) -> bool {
        let Some((place, value)) = self.edit.tree.assignment(before) else {
            return false;
        };
        let read = self.read_next(place, stmt);
        let Some(read) = read.filter(|read| self.edit.may_move(value, *read)) else {
            return false;
        };
        let var = self.edit.own(place);
        let declared = var.and_then(|var| self.edit.uses.declared_by(var));
        self.gone.extend(declared);
        self.edit.uses.drop_stmt(self.edit.tree, before);
        self.edit.write_at(value, read);
        true
    }

    /// Where a statement reads a variable once, before it does anything else,
    /// that is set at `place` and used nowhere besides.
    fn read_next(&self, place: ExprId, stmt: StmtId) -> Option<ExprId> {
        if self.edit.tree.is_loop(stmt) {
            return None;
        }
        let uses = &self.edit.uses;
        let var = self.edit.own(place)?;
        uses.declared_by(var)?;
        let places = uses.of_var(var).iter().copied();
        let mut others = places.filter(|each| *each != place && uses.stmt_of(*each).is_some());
        let read = self.edit.read_of(others.next()?)?;
        (uses.stmt_of(read) == Some(stmt) && others.next().is_none()).then_some(read)
    }

    /// Write `t = p; p = t + 1;` as `t = p++;`, and `t = p + 1; p = t;` as `t =
    /// ++p;`, where `p` is not the function's own: the steps of those tell what
    /// a loop counts.
    fn step_past(&mut self, before: StmtId, stmt: StmtId) -> Option<()> {
        let tree = &mut *self.edit.tree;
        let kept = tree.assignment(before)?;
        let (read, op, after) = tree.step_in(kept, tree.assignment(stmt)?)?;
        if let ExprKind::Read(place) = tree[read].kind {
            let down = op == Operator::Sub;
            tree[read].kind = ExprKind::Step { place, down, after };
        }
        self.edit.uses.drop_stmt(tree, stmt);
        if !after {
            self.edit.write_as(kept.1, read);
        }
        Some(())
    }
}

/// One assignment in the place of an `if`.
impl Copies<'_> {
    /// Have each arm of an `if` be as few statements as it can be, and write
    /// `if (t) { x = a; } else { x = b; }` as `x = t ? a : b;` then.
    fn choose_arms(&mut self, stmt: StmtId) {
        let StmtKind::If(test, then, other) = self.edit.tree[stmt].kind else {
            return;
        };
        let arms = [then, other];
        let is_short = arms.iter().all(|arm| self.edit.only(*arm).is_some());
        for arm in arms {
            self.fold(arm);
        }
        let Some((place, values)) = self.sides(arms) else {
            return;
        };
        if !self.edit.tree.is_choice(values, is_short) {
            return;
        }
        let value = self.choice(test, values, self.edit.tree[place].ty);
        for arm in arms {
            self.edit
                .uses
                .drop_stmt(self.edit.tree, self.edit.tree[arm][0]);
        }
        let assign = self.edit.tree.assign(place, value);
        self.edit.hold_parts(assign);
        self.edit.uses.set_above(assign, Above::Stmt(stmt));
        self.edit.tree[stmt].kind = StmtKind::Expr(assign);
    }

    /// The variable that both arms of an `if` do nothing but set, and to what.
    fn sides(&self, arms: [BlockId; 2]) -> Option<(ExprId, [ExprId; 2])> {
        let set = |arm| self.edit.tree.assignment(self.edit.only(arm)?);
        let ((place, one), (beside, two)) = (set(arms[0])?, set(arms[1])?);
        let is_one = self.edit.own(place)? == self.edit.tree.var_of(beside)?;
        is_one.then_some((place, [one, two]))
    }

    /// The choice between two values by a test, which is that test or its
    /// opposite where it is a truth and they are 1 and 0.
    fn choice(&mut self, test: ExprId, values: [ExprId; 2], ty: Ty) -> ExprId {
        let tree = &mut *self.edit.tree;
        let numbers = values.map(|value| tree.number_of(value));
        match numbers {
            [Some(1), Some(0)] if tree.is_truth(test) => test,
            [Some(0), Some(1)] if tree.is_truth(test) => {
                let turned = tree.negated_number(test);
                self.edit.uses.set_under(tree, turned, Above::Nothing);
                turned
            }
            _ => {
                let choice = tree.expr(ExprKind::Choose(test, values[0], values[1]), ty);
                self.edit.hold_parts(choice);
                choice
            }
        }
    }
}

impl Tree {
    /// Where `kept = first; place = second;` reads the place, if one step of
    /// that does what the two do: which way it goes, and whether what is kept is
    /// what the place held before it.
    fn step_in(
        &self,
        (kept, first): (ExprId, ExprId),
        (place, second): (ExprId, ExprId),
    ) -> Option<(ExprId, Operator, bool)> {
        let (wide, room) = (self.whole_bits(place), self.whole_bits(kept));
        if self.is_own(place) || wide == 0 || room < wide {
            return None;
        }
        let last = self.step_from(second, wide);
        let (op, read, again) = if let Some((op, again)) = last {
            (op, self.lowest(first, wide), again)
        } else {
            let (op, read) = self.step_from(first, wide).filter(|_| room == wide)?;
            (op, read, self.lowest(second, wide))
        };
        let is_kept = self.read_var_of(again)? == self.var_of(kept)?;
        (is_kept && self.reads(read, place)).then_some((read, op, last.is_some()))
    }

    /// Whether a value is one more or one less than another, in its lowest
    /// `wide` bits: which of the two, and than what.
    fn step_from(&self, value: ExprId, wide: u32) -> Option<(Operator, ExprId)> {
        let ExprKind::Binary(op @ (Operator::Add | Operator::Sub), left, one) =
            self[self.lowest(value, wide)].kind
        else {
            return None;
        };
        (self.number_of(one) == Some(1)).then(|| (op, self.lowest(left, wide)))
    }

    /// Whether two values read well as the two of a `?:`. `is_short` says that
    /// each took one statement.
    fn is_choice(&self, values: [ExprId; 2], is_short: bool) -> bool {
        let is_any =
            |test: fn(&Self, ExprId) -> bool| values.iter().any(|value| test(self, *value));
        // With a truth beside 0 or 1 it comes to be a `&&` or a `||`, where a
        // reader looks for what is done only sometimes.
        let is_joined = is_any(Self::is_bit) && is_any(Self::is_truthful);
        // What a call gives is put in a variable first, wherever it goes then.
        let is_short = is_short || is_any(Self::is_called);
        is_joined || is_short && values.iter().all(|value| self.is_plain(*value))
    }

    /// Whether a value is 0 or 1 as a number.
    fn is_bit(&self, value: ExprId) -> bool {
        matches!(self.number_of(value), Some(0 | 1))
    }

    /// Whether a value is a truth, or a choice between one and 0 or 1, which
    /// `operators` makes one.
    fn is_truthful(&self, value: ExprId) -> bool {
        let ExprKind::Choose(_, then, other) = self[self.before_whole(value)].kind else {
            return self.truth_in(value).is_some();
        };
        let arms = [then, other];
        arms.iter().any(|arm| self.is_bit(*arm)) && arms.iter().any(|arm| self.is_truthful(*arm))
    }

    /// Whether a value is what a call gives.
    fn is_called(&self, value: ExprId) -> bool {
        matches!(self[self.before_whole(value)].kind, ExprKind::Call(_))
    }

    /// Whether a value holds no other choice and does nothing, but for a call
    /// that it is: that is seen at once in a `?:`, as one deeper in it is not.
    fn is_plain(&self, value: ExprId) -> bool {
        let does_nothing = if self.is_called(value) {
            let given = self.parts(self.before_whole(value));
            given.iter().all(|part| self.is_idle(*part))
        } else {
            self.is_idle(value)
        };
        let is_choice = |part: ExprId| matches!(self[part].kind, ExprKind::Choose(..));
        does_nothing && !self.any_under(value, &is_choice)
    }
}
