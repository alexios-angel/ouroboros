//! A tree while a pass changes it.

use crate::order::Order;
use crate::tree::{BlockId, Expr, ExprId, ExprKind, StmtId, StmtKind, Tree, VarId};
use crate::ty::{Ty, Type};
use crate::uses::{Above, Uses};
use crate::walk::Parts;

/// A tree and where everything in it stands: what a pass works with.
///
/// A pass changes expressions in place, so that nothing else moves. Where it
/// does move one, it says so in `uses`.
#[derive(Debug)]
pub struct Editor<'t> {
    /// The tree.
    pub tree: &'t mut Tree,
    /// Where everything in it stands.
    pub uses: Uses,
}

impl Drop for Editor<'_> {
    /// Leave what is known with the tree: the next pass may find it as it is.
    fn drop(&mut self) {
        self.tree.uses = std::mem::take(&mut self.uses);
    }
}

impl<'t> Editor<'t> {
    /// Find where everything in a tree stands, by a walk through it only where
    /// it was changed since the last one.
    pub fn new(tree: &'t mut Tree) -> Self {
        let mut uses = std::mem::take(&mut tree.uses);
        uses.find(tree);
        Self { tree, uses }
    }

    /// End a pass that said in `uses` where all stands that it moved.
    pub(crate) fn keep(mut self) {
        self.uses.keep(self.tree, false);
    }

    /// The same for one that moved no use of a variable past another one since
    /// they were put in order.
    pub(crate) fn keep_sorted(mut self) {
        self.uses.keep(self.tree, true);
    }

    /// Every statement of the function as it is by now, each before what it
    /// holds.
    #[must_use]
    pub(crate) fn all_stmts(&mut self) -> Vec<StmtId> {
        self.uses.list_again(self.tree);
        self.uses.stmts().to_vec()
    }

    /// The variables of the function as it is by now: its parameters, and the
    /// others in the order they are declared.
    #[must_use]
    pub(crate) fn all_vars(&mut self) -> Vec<VarId> {
        self.uses.list_again(self.tree);
        self.uses.declared().to_vec()
    }

    /// Whether an expression is part of the function. What a pass left behind may
    /// still be said to stand where it did, but is no part of that any more.
    #[must_use]
    pub(crate) fn stands(&self, mut expr: ExprId) -> bool {
        while let Above::Expr(outer) = self.uses.above(expr) {
            let mut is_part = false;
            self.tree.each_part(outer, |part| is_part |= part == expr);
            if !is_part {
                return false;
            }
            expr = outer;
        }
        match self.uses.above(expr) {
            Above::Stmt(stmt) => self.tree.exprs_of(stmt).contains(&expr),
            _ => false,
        }
    }

    /// The expression that reads a place, where that is what is done with it.
    #[must_use]
    pub fn read_of(&self, place: ExprId) -> Option<ExprId> {
        let Above::Expr(read) = self.uses.above(place) else {
            return None;
        };
        matches!(self.tree[read].kind, ExprKind::Read(_)).then_some(read)
    }

    /// The cast that a value stands right under.
    #[must_use]
    pub fn cast_of(&self, value: ExprId) -> Option<ExprId> {
        let Above::Expr(cast) = self.uses.above(value) else {
            return None;
        };
        self.tree.before_cast(cast).map(|_| cast)
    }

    /// The assignment `x = e` that sets a place, where that is a statement by
    /// itself, which nothing reads.
    #[must_use]
    pub fn set_alone(&self, place: ExprId) -> Option<ExprId> {
        let Above::Expr(assign) = self.uses.above(place) else {
            return None;
        };
        let kind = self.tree[assign].kind;
        let is_set = matches!(kind, ExprKind::Assign(None, set, _) if set == place);
        (is_set && self.stands_alone(assign)).then_some(assign)
    }

    /// Whether an expression is a statement by itself, so that nothing reads
    /// what it gives.
    #[must_use]
    pub(crate) fn stands_alone(&self, expr: ExprId) -> bool {
        let Above::Stmt(stmt) = self.uses.above(expr) else {
            return false;
        };
        matches!(self.tree[stmt].kind, StmtKind::Expr(_))
    }

    /// The variable that a place is, where nothing but the function's own
    /// statements reads and sets it: nobody has its address.
    #[must_use]
    pub(crate) fn own(&self, place: ExprId) -> Option<VarId> {
        let ExprKind::Var(var) = self.tree[place].kind else {
            return None;
        };
        let is_array = matches!(self.tree.types.get(self.tree[var].ty), Type::Array(..));
        (!is_array && !self.uses.has_address(var)).then_some(var)
    }

    /// The variable of the function's own that an expression reads.
    #[must_use]
    pub(crate) fn own_read(&self, expr: ExprId) -> Option<VarId> {
        match self.tree[expr].kind {
            ExprKind::Read(place) => self.own(place),
            _ => None,
        }
    }

    /// How often the function uses a variable.
    #[must_use]
    pub(crate) fn count_uses(&self, var: VarId) -> usize {
        let places = self.uses.of_var(var).iter();
        let used = places.filter(|place| self.uses.stmt_of(**place).is_some());
        used.count()
    }

    /// Where a variable is used inside a statement.
    #[must_use]
    pub(crate) fn uses_in(&self, var: VarId, within: StmtId) -> Parts<ExprId> {
        let places = self.uses.of_var(var).iter().copied();
        places.filter(|place| self.is_in(*place, within)).collect()
    }

    /// What sets a variable inside a statement.
    #[must_use]
    pub(crate) fn sets_in(&self, var: VarId, within: StmtId) -> Parts<ExprId> {
        let places = self.uses_in(var, within).into_iter();
        let users = places.filter_map(|place| match self.uses.above(place) {
            Above::Expr(user) => self.tree.set_by(user).map(|_| user),
            _ => None,
        });
        users.collect()
    }

    /// Whether an expression is part of a statement, or of one it holds.
    fn is_in(&self, expr: ExprId, stmt: StmtId) -> bool {
        let mut at = self.uses.stmt_of(expr);
        while at.is_some_and(|inner| inner != stmt) {
            at = at.and_then(|inner| self.holder(inner));
        }
        at.is_some()
    }

    /// The block a statement stands in, and where in it.
    #[must_use]
    pub(crate) fn place_of(&self, stmt: StmtId) -> Option<(BlockId, usize)> {
        let block = self.uses.block_of(stmt)?;
        let at = self.tree[block].iter().position(|each| *each == stmt)?;
        Some((block, at))
    }

    /// The statement that one stands in.
    #[must_use]
    pub(crate) fn holder(&self, stmt: StmtId) -> Option<StmtId> {
        self.uses.holder_of(self.uses.block_of(stmt)?)
    }

    /// The one statement of a block that has no other.
    #[must_use]
    pub(crate) fn only(&self, block: BlockId) -> Option<StmtId> {
        match self.tree[block][..] {
            [only] => Some(only),
            _ => None,
        }
    }

    /// The statement right before one in its block.
    #[must_use]
    pub(crate) fn before(&self, stmt: StmtId) -> Option<StmtId> {
        let (block, at) = self.place_of(stmt)?;
        self.tree[block][..at].last().copied()
    }

    /// The statement right after one in its block.
    #[must_use]
    pub(crate) fn after(&self, stmt: StmtId) -> Option<StmtId> {
        let (block, at) = self.place_of(stmt)?;
        self.tree[block].get(at + 1).copied()
    }

    /// Put statements into a block, from a place in it on.
    pub(crate) fn insert(&mut self, block: BlockId, at: usize, stmts: &[StmtId]) {
        for stmt in stmts {
            self.uses.set_block(*stmt, Some(block));
        }
        self.tree[block].splice(at..at, stmts.iter().copied());
    }

    /// Put statements right before another one, or so many places after that.
    pub(crate) fn insert_by(&mut self, stmt: StmtId, past: usize, stmts: &[StmtId]) -> Option<()> {
        let (block, at) = self.place_of(stmt)?;
        self.insert(block, at + past, stmts);
        Some(())
    }

    /// Take a statement out of its block, for it to stand somewhere else.
    pub(crate) fn detach(&mut self, stmt: StmtId) {
        if let Some((block, at)) = self.place_of(stmt) {
            self.tree[block].remove(at);
            self.uses.set_block(stmt, None);
        }
    }

    /// Write a statement that holds no others once more, at a place in a block.
    pub(crate) fn put_again(&mut self, stmt: StmtKind, block: BlockId, at: usize) -> StmtId {
        let kind = match stmt {
            StmtKind::Expr(expr) => StmtKind::Expr(self.tree.copy(expr)),
            StmtKind::Return(value) => StmtKind::Return(value.map(|value| self.tree.copy(value))),
            _ => stmt,
        };
        let made = self.tree.stmt(kind);
        self.insert(block, at, &[made]);
        self.uses.add_made(self.tree, made);
        made
    }

    /// Write an expression once more, for it to stand somewhere else as well.
    pub(crate) fn copy(&mut self, expr: ExprId) -> ExprId {
        let copy = self.tree.copy(expr);
        self.uses.add_copy(self.tree, copy);
        copy
    }

    /// Have what is `other` stand where `expr` stands, as [`Tree::put`] does.
    pub(crate) fn put(&mut self, expr: ExprId, other: ExprId) {
        self.tree.put(expr, other);
        self.hold_parts(expr);
    }

    /// Have an assignment set a variable of type `ty`: to a value of that type,
    /// or to 0, as it is; to one that was cast from that type, as it was
    /// before; and to anything else by a cast.
    pub(crate) fn set_as(&mut self, assign: ExprId, ty: Ty) {
        let tree = &mut *self.tree;
        let ExprKind::Assign(op, place, mut value) = tree[assign].kind else {
            return;
        };
        if tree[value].ty != ty && tree.number_of(value) != Some(0) {
            let inner = tree.before_cast(value);
            let inner = inner.filter(|inner| tree[*inner].ty == ty);
            value = inner.unwrap_or_else(|| tree.cast(ty, value));
            self.hold_parts(value);
        }
        let kind = ExprKind::Assign(op, place, value);
        self.tree[assign] = Expr { kind, ty };
        self.hold_parts(assign);
    }

    /// Have the value of an expression be what `other` gives, as its own type.
    pub(crate) fn write_as(&mut self, expr: ExprId, other: ExprId) {
        if self.tree[expr].ty == self.tree[other].ty {
            self.put(expr, other);
        } else {
            self.tree[expr].kind = ExprKind::Cast(other);
            self.hold_parts(expr);
        }
    }

    /// Say that the parts of an expression stand under it, once they are its
    /// parts.
    pub(crate) fn hold_parts(&mut self, expr: ExprId) {
        let (uses, above) = (&mut self.uses, Above::Expr(expr));
        self.tree
            .each_part(expr, |part| uses.set_above(part, above));
    }

    /// Have a use of one variable be one of another.
    pub(crate) fn use_instead(&mut self, place: ExprId, to: VarId) {
        if let ExprKind::Var(var) = self.tree[place].kind {
            self.tree[place].kind = ExprKind::Var(to);
            self.uses.move_use(place, var, to);
        }
    }

    /// Put the uses of each variable in the order they are worked out, and forget
    /// those that are gone, unless it is known that this is done. All statements
    /// are listed, in the order they have by now.
    pub(crate) fn sort_uses(&mut self) {
        if self.uses.are_sorted() {
            return;
        }
        let mut order = Order::default();
        for at in 0..self.uses.declared().len() {
            let var = self.uses.declared()[at];
            let places = self.uses.of_var(var);
            if !Order::has(self, places) {
                let sorted = order.sorted(self, places);
                self.uses.set_uses(var, sorted);
            }
        }
        self.uses.set_sorted();
    }

    /// Have one variable stand wherever another does.
    pub fn rename(&mut self, var: VarId, to: VarId) {
        for place in self.uses.of_var(var) {
            self.tree[*place].kind = ExprKind::Var(to);
        }
        self.uses.rename(var, to);
    }

    /// Take out each statement that only copies a variable to itself.
    pub fn drop_own_copies(&mut self, var: VarId) {
        let places = self.uses.of_var(var).iter();
        let sets = places.filter_map(|place| self.set_alone(*place));
        let own = sets.filter(|assign| self.tree.copied(*assign) == Some(var));
        let out: Vec<_> = own.filter_map(|own| self.uses.stmt_of(own)).collect();
        self.take_out(&out);
    }

    /// Take statements out of the blocks they stand in, and tidy each `if`
    /// that has nothing left on a side. What stood right under one stands
    /// under nothing from then on.
    pub fn take_out(&mut self, stmts: &[StmtId]) {
        let blocks = stmts.iter().filter_map(|stmt| self.uses.block_of(*stmt));
        let mut blocks: Vec<_> = blocks.collect();
        for stmt in stmts {
            self.uses.drop_stmt(self.tree, *stmt);
        }
        blocks.sort_unstable();
        blocks.dedup();
        for block in &blocks {
            let uses = &self.uses;
            self.tree[*block].retain(|stmt| uses.block_of(*stmt).is_some());
        }
        blocks.retain(|block| self.tree[*block].is_empty());
        for block in blocks {
            if let Some(holder) = self.uses.holder_of(block) {
                self.tidy_branch(holder);
            }
        }
    }

    /// Write `if (t) a else b` as `if (!t) b else a`.
    pub(crate) fn turn(&mut self, branch: StmtId) {
        if let StmtKind::If(test, then, other) = self.tree[branch].kind {
            let test = self.tree.negated(test);
            self.tree[branch].kind = StmtKind::If(test, other, then);
            self.uses.set_under(self.tree, test, Above::Stmt(branch));
        }
    }

    /// Turn an `if` round where only its first side is empty, and take it out
    /// where both are and its test does nothing.
    pub(crate) fn tidy_branch(&mut self, branch: StmtId) {
        let StmtKind::If(test, then, other) = self.tree[branch].kind else {
            return;
        };
        let is_empty = |block: BlockId| self.tree[block].is_empty();
        match (is_empty(then), is_empty(other)) {
            (true, false) => self.turn(branch),
            (true, true) if self.tree.is_idle(test) => self.take_out(&[branch]),
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::small::Small;
    use crate::tree::Operator;
    use StmtKind::{Expr, If};

    #[test]
    fn a_renamed_variable_leaves_no_use_behind() {
        let mut small = Small::new(2);
        let stmts = [small.read(0), small.read(1)].map(Expr);
        small.run(stmts);
        let mut edit = Editor::new(&mut small.tree);
        edit.rename(small.vars[0], small.vars[1]);
        let used = small.vars.iter().map(|var| edit.uses.of_var(*var).len());
        assert_eq!(used.collect::<Vec<_>>(), [0, 2]);
        let places = edit.uses.of_var(small.vars[1]).iter();
        let vars = places.filter_map(|place| edit.tree.var_of(*place));
        assert_eq!(vars.collect::<Vec<_>>(), [small.vars[1]; 2]);
    }

    #[test]
    fn an_if_with_nothing_left_in_it_goes() {
        // `if (0 = 1) { if (0) { 1; } }`: the outer one does something still.
        let mut small = Small::new(2);
        let held = Expr(small.read(1));
        let (then, other) = (small.block([held]), small.block([]));
        let inner = If(small.read(0), then, other);
        let (outer, other) = (small.block([inner]), small.block([]));
        let branch = If(small.set(0, 1), outer, other);
        small.run([branch]);
        let held = small.tree[then][0];
        Editor::new(&mut small.tree).take_out(&[held]);
        assert!(small.tree[outer].is_empty());
        let last = small.tree.all_stmts().pop();
        assert_eq!(last.map(|last| small.tree[last].kind), Some(branch));
    }

    #[test]
    fn an_if_with_only_an_else_is_turned_round() {
        // `if (0) { 1; } else { 0; }`
        let mut small = Small::new(2);
        let (one, two) = (Expr(small.read(1)), Expr(small.read(0)));
        let (then, other) = (small.block([one]), small.block([two]));
        let branch = If(small.read(0), then, other);
        let block = small.block([branch]);
        small.tree.body = Some(block);
        let held = small.tree[then][0];
        let mut edit = Editor::new(&mut small.tree);
        edit.take_out(&[held]);
        assert!(edit.uses.are_of(edit.tree));
        let branch = edit.tree[edit.tree[block][0]].kind;
        assert!(matches!(branch, If(_, first, second) if (first, second) == (other, then)));
    }

    #[test]
    fn a_change_is_seen_by_the_next_one_that_edits() {
        let mut small = Small::new(1);
        let read = small.read(0);
        small.run([Expr(read)]);
        let used = |small: &mut Small| {
            let edit = Editor::new(&mut small.tree);
            edit.uses.of_var(small.vars[0]).len()
        };
        assert_eq!(used(&mut small), 1);
        small.tree[read].kind = ExprKind::Const(0);
        assert_eq!(used(&mut small), 0);
    }

    #[test]
    fn what_was_made_after_its_holder_is_found_by_numbers_too() {
        // `(a + b) + 1;`, whose first sum was made last. Another sum of the same
        // parts and the number that stood in its place are in no statement.
        let mut small = Small::new(2);
        let (first, one) = (small.number(0), small.number(1));
        let sum = small.binary(Operator::Add, first, one);
        small.run([Expr(sum)]);
        let (a, b) = (small.read(0), small.read(1));
        let [late, gone] = [(); 2].map(|()| small.binary(Operator::Add, a, b));
        small.tree[sum].kind = ExprKind::Binary(Operator::Add, late, one);
        let edit = Editor::new(&mut small.tree);
        assert!(edit.uses.are_of(edit.tree));
        let above = [late, a, first, gone].map(|expr| edit.uses.above(expr));
        let (sum, late) = (Above::Expr(sum), Above::Expr(late));
        assert_eq!(above, [sum, late, Above::Nothing, Above::Nothing]);
    }

    #[test]
    fn what_was_copied_away_stands_no_more() {
        // `(a + b) + 1;` becomes `a + b;` and then `0;`.
        let mut small = Small::new(2);
        let (a, b) = (small.read(0), small.read(1));
        let (one, zero) = (small.number(1), small.number(0));
        let inner = small.binary(Operator::Add, a, b);
        let sum = small.binary(Operator::Add, inner, one);
        small.run([Expr(sum)]);
        let mut edit = Editor::new(&mut small.tree);
        let stand = |edit: &Editor| [sum, inner, one, a].map(|expr| edit.stands(expr));
        assert_eq!(stand(&edit), [true; 4]);
        edit.put(sum, inner);
        // It is still said to stand there.
        assert_eq!(edit.uses.above(inner), Above::Expr(sum));
        assert_eq!(stand(&edit), [true, false, false, true]);
        let stmt = edit.uses.stmt_of(sum).unwrap();
        edit.tree[stmt].kind = Expr(zero);
        assert_eq!(stand(&edit), [false; 4]);
    }

    #[test]
    fn statements_are_listed_anew_where_one_moved() {
        // `a; if (b) {} switch (b) {}`
        let mut small = Small::new(2);
        let (then, other) = (small.block([]), small.block([]));
        let (read, test) = (Expr(small.read(0)), small.read(1));
        let ways = small.tree.switch(vec![], other);
        let chosen = StmtKind::Switch(small.read(1), ways);
        small.run([read, If(test, then, other), chosen]);
        let mut edit = Editor::new(&mut small.tree);
        let [.., read, branch, _] = edit.all_stmts()[..] else {
            panic!("it has three statements");
        };
        let mut listed = |change: &dyn Fn(&mut Editor)| {
            change(&mut edit);
            let listed = edit.all_stmts();
            assert_eq!(listed, edit.tree.all_stmts());
            listed.len()
        };
        assert_eq!(listed(&|edit| edit.tree[test].ty = Ty::BOOL), 5);
        assert_eq!(listed(&|edit| edit.detach(read)), 4);
        assert_eq!(listed(&|edit| edit.tree[then].push(read)), 5);
        assert_eq!(
            listed(&|edit| edit.tree[branch].kind = If(test, other, other)),
            4
        );
        assert_eq!(listed(&|edit| edit.tree[ways].default = then), 5);
    }
}
