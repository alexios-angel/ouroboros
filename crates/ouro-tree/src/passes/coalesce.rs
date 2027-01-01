//! Makes one variable of two that never hold two wanted values at once, so
//! that no value is copied from one to the other only to be read there.

use std::collections::BTreeSet;

use smallvec::SmallVec;

use crate::editor::Editor;
use crate::liveness::{Followed, Lives, Set};
use crate::tree::{ExprId, StmtId, StmtKind, Tree, VarId, VarName};

/// Give two variables one name where one is copied to the other and they never
/// hold two wanted values at once. A loop then changes its variables in place.
/// Those that have no name but a number are numbered again after that.
pub fn coalesce(tree: &mut Tree) {
    let mut pass = Coalesce(Editor::new(tree));
    pass.join();
    pass.number_again();
    let mut edit = pass.0;
    edit.uses.list_again(edit.tree);
    edit.keep();
}

struct Coalesce<'t>(Editor<'t>);

impl Coalesce<'_> {
    /// Make one variable of two wherever that can be.
    fn join(&mut self) {
        let mut followed = Followed::none(self.0.tree);
        let copies = self.copies(&mut followed);
        if copies.is_empty() {
            return;
        }
        let Some(lives) = Lives::of(&self.0, &followed) else {
            return;
        };
        let is_param = |var| self.0.tree.params.contains(var);
        let is_param = followed.vars.iter().map(is_param).collect();
        let mut joining = Joining::new(copies, lives, is_param);
        joining.run();
        self.rename(&followed.vars, &mut joining);
    }

    /// The statements that do nothing but copy one variable to another of its
    /// type, in their order, where a walk can follow both.
    fn copies(&self, followed: &mut Followed) -> Vec<Copy> {
        let places = self.0.uses.places().iter();
        let copies = places.filter_map(|place| self.copied_at(*place));
        let mut follow = |var| followed.follow(&self.0, var);
        let copies = copies.filter_map(|(stmt, to, from)| {
            let (to, from) = (follow(to)?, follow(from)?);
            Some(Copy { stmt, to, from })
        });
        copies.collect()
    }

    /// The statement that sets a place, that variable and the one it copies
    /// there, where that is all it does and they are two of one type.
    fn copied_at(&self, place: ExprId) -> Option<(StmtId, VarId, VarId)> {
        let assign = self.0.set_alone(place)?;
        let stmt = self.0.uses.stmt_of(assign)?;
        let tree = &*self.0.tree;
        let (to, from) = (tree.var_of(place)?, tree.copied(assign)?);
        let is_copy = to != from && tree[to].ty == tree[from].ty;
        is_copy.then_some((stmt, to, from))
    }

    /// Have each variable that became part of another be that one, and take
    /// out what copied it to itself by now, and what declared it.
    fn rename(&mut self, vars: &[VarId], joining: &mut Joining) {
        let mut out = Vec::new();
        for (at, var) in vars.iter().enumerate() {
            let now = vars[joining.now(at)];
            if now != *var {
                self.0.rename(*var, now);
                out.extend(self.0.uses.declared_by(*var));
            }
        }
        for at in 0..joining.copies.len() {
            let Copy { stmt, to, from } = joining.copies[at];
            if joining.now(to) == joining.now(from) {
                out.push(stmt);
            }
        }
        self.0.take_out(&out);
    }

    /// Number the variables again that have no name but a number, from 1 on in
    /// the order the function first uses them, and declare them in that order,
    /// so that no number is left out where two became one.
    fn number_again(&mut self) {
        let Some(body) = self.0.tree.body else {
            return;
        };
        let used = self.first_uses();
        let tree = &mut *self.0.tree;
        let stmts = tree[body].iter().copied();
        let (mut numbered, mut stmts): (Vec<_>, Vec<_>) =
            stmts.partition(|stmt| has_number(tree, *stmt));
        // Those that are not used stay in their order, after the others.
        numbered.sort_by_key(|stmt| declared(tree, *stmt).map(|var| used[var.index()]));
        for (at, stmt) in numbered.iter().enumerate() {
            if let Some(var) = declared(tree, *stmt) {
                tree[var].name = VarName::Local(at as u32 + 1);
            }
        }
        let work = stmts
            .iter()
            .position(|stmt| declared(tree, *stmt).is_none());
        let work = work.unwrap_or(stmts.len());
        stmts.splice(work..work, numbered);
        if tree[body] != stmts {
            tree[body] = stmts;
        }
    }

    /// Where among all places each variable is first used. The highest number
    /// for one that is not.
    fn first_uses(&self) -> Vec<usize> {
        let mut first = vec![usize::MAX; self.0.tree.var_count()];
        for (at, place) in self.0.uses.places().iter().enumerate() {
            // What was taken out uses nothing any more.
            if let Some(var) = self.0.tree.var_of(*place)
                && first[var.index()] == usize::MAX
                && self.0.uses.stmt_of(*place).is_some()
            {
                first[var.index()] = at;
            }
        }
        first
    }
}

/// The variable that a statement declares.
fn declared(tree: &Tree, stmt: StmtId) -> Option<VarId> {
    match tree[stmt].kind {
        StmtKind::Local(var) => Some(var),
        _ => None,
    }
}

/// Whether a statement declares a variable that has no name but a number.
fn has_number(tree: &Tree, stmt: StmtId) -> bool {
    let var = declared(tree, stmt);
    var.is_some_and(|var| matches!(tree[var].name, VarName::Local(_)))
}

/// A statement that copies one followed variable to another, by the numbers
/// of the two.
#[derive(Clone, Copy)]
struct Copy {
    stmt: StmtId,
    to: usize,
    from: usize,
}

/// Which variables became one. A variable is told by its number among those
/// that are followed.
struct Joining {
    copies: Vec<Copy>,
    is_param: Vec<bool>,
    lives: Lives,
    /// The variable each became part of. Itself for one that did not.
    became: Vec<usize>,
    /// Which variables each is by now.
    members: Vec<Set>,
    /// The copies from or to each, by their places in `copies`.
    touching: Vec<SmallVec<[usize; 4]>>,
    /// Whether the two of each copy were found to meet.
    met: Vec<bool>,
}

impl Joining {
    fn new(copies: Vec<Copy>, lives: Lives, is_param: Vec<bool>) -> Self {
        let count = is_param.len();
        let mut touching = vec![SmallVec::new(); count];
        for (at, copy) in copies.iter().enumerate() {
            touching[copy.to].push(at);
            touching[copy.from].push(at);
        }
        let alone = |at| {
            let mut alone = Set::none(count);
            alone.insert(at);
            alone
        };
        Self {
            met: vec![false; copies.len()],
            copies,
            is_param,
            lives,
            became: (0..count).collect(),
            members: (0..count).map(alone).collect(),
            touching,
        }
    }

    /// Join the two of the first copy that can be, and look again from the
    /// first one on, until none is left. Each join takes a variable away.
    fn run(&mut self) {
        let mut again = BTreeSet::new();
        let mut next = 0;
        while next < self.copies.len() || !again.is_empty() {
            let first = again.pop_first().unwrap_or_else(|| {
                next += 1;
                next - 1
            });
            let Some((stays, goes)) = self.pair(first) else {
                continue;
            };
            self.met[first] = self.meet(stays, goes);
            if !self.met[first] {
                self.join(stays, goes);
                // Two that met where one was set to a copy of a third may not
                // meet any more, now that the third is the other. For all
                // other copies nothing has changed.
                let touching = self.touching[stays].iter().copied();
                again.extend(touching.filter(|at| self.met[*at]));
            }
        }
    }

    /// Of the two variables of a copy the one that stays and the one that
    /// goes: a parameter stays, or else the one that is set. None where they
    /// are one already, and for two parameters.
    fn pair(&mut self, copy: usize) -> Option<(usize, usize)> {
        let Copy { to, from, .. } = self.copies[copy];
        let (to, from) = (self.now(to), self.now(from));
        let (stays, goes) = if self.is_param[from] {
            (from, to)
        } else {
            (to, from)
        };
        (stays != goes && !self.is_param[goes]).then_some((stays, goes))
    }

    /// The variable that one is part of by now.
    fn now(&mut self, mut var: usize) -> usize {
        while self.became[var] != var {
            // The way is made shorter for the next time.
            self.became[var] = self.became[self.became[var]];
            var = self.became[var];
        }
        var
    }

    /// Whether two variables hold two wanted values at once: one is set, but
    /// for a copy of the other, where the other is read later.
    fn meet(&self, one: usize, two: usize) -> bool {
        let is_lost = |set: usize, other: usize| {
            let other = &self.members[other];
            self.lives.after(set).iter().any(|later| {
                let is_copy = later.copied.is_some_and(|from| other.has(from));
                !is_copy && later.read.meets(other)
            })
        };
        is_lost(one, two) || is_lost(two, one)
    }

    /// Make a variable part of another.
    fn join(&mut self, stays: usize, goes: usize) {
        self.became[goes] = stays;
        self.lives.join(goes, stays);
        let members = std::mem::replace(&mut self.members[goes], Set::none(0));
        self.members[stays].join(&members);
        let touching = std::mem::take(&mut self.touching[goes]);
        self.touching[stays].extend(touching);
        self.keep_first(stays);
    }

    /// Of all copies between a variable and another one keep the first:
    /// whether two meet is the same for all of theirs.
    fn keep_first(&mut self, var: usize) {
        let mut touching = std::mem::take(&mut self.touching[var]);
        let mut seen = Set::none(self.is_param.len());
        seen.insert(var);
        touching.sort_unstable();
        touching.retain(|at| {
            let Copy { to, from, .. } = self.copies[*at];
            let (to, from) = (self.now(to), self.now(from));
            let other = if to == var { from } else { to };
            let is_first = !seen.has(other);
            seen.insert(other);
            is_first
        });
        self.touching[var] = touching;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::small::Small;
    use crate::ty::Ty;
    use StmtKind::{Expr, If, While};

    /// Which variables a function declares after the pass, in their order.
    fn left(small: &mut Small) -> Vec<usize> {
        coalesce(&mut small.tree);
        let stmts = small.tree.all_stmts().into_iter();
        let left = stmts.filter_map(|stmt| declared(&small.tree, stmt));
        left.map(VarId::index).collect()
    }

    /// Set a variable to a number.
    fn number(small: &mut Small, var: usize) -> ExprId {
        let (place, seven) = (small.tree.var(small.vars[var]), small.number(7));
        small.tree.assign(place, seven)
    }

    #[test]
    fn two_that_met_are_looked_at_again() {
        // `1 = 7; 0 = 1; 0; 2 = 1; 2; 3 = 7; 1 = 3; if (0 = 3) { 1; 0; }`: at
        // `0 = 3` the first two meet, until 1 is 2 and then 3 is.
        let mut small = Small::new(4);
        let (one, three) = (number(&mut small, 1), number(&mut small, 3));
        let start = [one, small.set(0, 1), small.read(0)].map(Expr);
        let next = [small.set(2, 1), small.read(2), three, small.set(1, 3)].map(Expr);
        let then = [small.read(1), small.read(0)].map(Expr);
        let (then, other) = (small.block(then), small.block([]));
        let last = [If(small.set(0, 3), then, other)];
        small.run(start.into_iter().chain(next).chain(last));
        assert_eq!(left(&mut small), [0]);
    }

    #[test]
    fn what_became_one_is_set_where_either_was() {
        // `while (3) { 0 = 1; 2 = 0; 1 = 7; 2; }`: 1 becomes 0, which is set to
        // 7 then where 2 is wanted.
        let mut small = Small::new(4);
        let set = number(&mut small, 1);
        let turn = [small.set(0, 1), small.set(2, 0), set, small.read(2)].map(Expr);
        let turn = small.block(turn);
        let looped = While(small.read(3), turn);
        small.run([looped]);
        assert_eq!(left(&mut small), [3, 0, 2]);
    }

    #[test]
    fn of_all_copies_between_two_the_first_is_kept() {
        // `0 = 1; 2 = 3; 2 = 1; 0 = 1; 2 = 0;`, where 1 becomes 0.
        let pairs = [(0, 1), (2, 3), (2, 1), (0, 1), (2, 0)];
        let mut small = Small::new(4);
        let line = pairs.map(|(to, from)| Expr(small.set(to, from)));
        small.run(line);
        let pass = Coalesce(Editor::new(&mut small.tree));
        let mut followed = Followed::all(&pass.0);
        let copies = pass.copies(&mut followed);
        let lives = Lives::of(&pass.0, &followed).unwrap();
        let mut joining = Joining::new(copies, lives, vec![false; 4]);
        joining.join(0, 1);
        assert_eq!(joining.touching[0].to_vec(), [2]);
    }

    #[test]
    fn a_wanted_value_is_kept() {
        // `0 = 1; 0 = 7; 1; 0;`
        let mut small = Small::new(2);
        let set = number(&mut small, 0);
        let line = [small.set(0, 1), set, small.read(1), small.read(0)];
        small.run(line.map(Expr));
        assert_eq!(left(&mut small), [1, 0]);
    }

    #[test]
    fn two_of_different_types_stay_two() {
        // `0 = (int)1; 0;`
        let mut small = Small::new(2);
        small.tree[small.vars[1]].ty = Ty::int(32, false);
        let (place, value) = (small.tree.var(small.vars[0]), small.read(1));
        let value = small.tree.cast(Ty::INT, value);
        let line = [small.tree.assign(place, value), small.read(0)];
        small.run(line.map(Expr));
        assert_eq!(left(&mut small), [1, 0]);
    }

    #[test]
    fn two_parameters_stay_two() {
        // `1 = 7; 0 = 1; 0;`
        let mut small = Small::new(2);
        small.tree.params.clone_from(&small.vars);
        let set = number(&mut small, 1);
        let line = [set, small.set(0, 1), small.read(0)].map(Expr);
        small.tree.body = Some(small.block(line));
        coalesce(&mut small.tree);
        assert_eq!(small.tree.all_stmts().len(), 3);
    }

    #[test]
    fn numbers_go_by_the_first_use() {
        // `1 = 3; 2; 0; 1;`, where 0 has a name, and 3 becomes 1.
        let mut small = Small::new(4);
        let name = VarName::Known(small.tree.texts.add("name"));
        small.tree[small.vars[0]].name = name;
        let line = [small.set(1, 3), small.read(2), small.read(0), small.read(1)];
        small.run(line.map(Expr));
        assert_eq!(left(&mut small), [0, 2, 1]);
        let names = [0, 2, 1].map(|var| small.tree[small.vars[var]].name);
        assert_eq!(names, [name, VarName::Local(1), VarName::Local(2)]);
    }
}
