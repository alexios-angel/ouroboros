//! What is read later: after a variable is set, which others are read before
//! they are set again.
//!
//! What each expression does with the variables that are followed is found
//! once ([`Doings`]). Then a walk goes over the statements from the last to
//! the first, with what is read after each. It notes either what is read
//! after each place where a variable is set ([`Lives`]), or what is read after
//! each statement that holds others ([`After`]), or from the start of each
//! side of an `if` on ([`Starts`]).

mod doings;

use std::hash::Hash;

use rustc_hash::FxHashMap;
use smallvec::{SmallVec, smallvec};

use crate::editor::Editor;
use crate::tree::{
    BlockId, ExprId, ExprKind, Label, Operator, Prefix, StmtId, StmtKind, SwitchId, Tree, VarId,
};
use crate::uses::Above;
use doings::{Does, Doings, Write};

/// Some of the variables that are followed, one bit for each.
#[derive(Debug)]
pub(crate) struct Set(SmallVec<[u64; 2]>);

impl Clone for Set {
    /// A walk does this for each `if`, and the list's own `clone` goes from
    /// number to number.
    fn clone(&self) -> Self {
        Self(SmallVec::from_slice(&self.0))
    }

    fn clone_from(&mut self, other: &Self) {
        self.0.copy_from_slice(&other.0);
    }
}

impl Set {
    /// None of `count` variables.
    pub fn none(count: usize) -> Self {
        Self(smallvec![0; count.div_ceil(64)])
    }

    pub fn has(&self, var: usize) -> bool {
        self.0[var / 64] >> (var % 64) & 1 == 1
    }

    pub fn insert(&mut self, var: usize) {
        self.0[var / 64] |= 1 << (var % 64);
    }

    fn remove(&mut self, var: usize) {
        self.0[var / 64] &= !(1 << (var % 64));
    }

    fn clear(&mut self) {
        self.0.fill(0);
    }

    /// Add all that are in another. Gives whether that is more than before.
    pub fn join(&mut self, other: &Self) -> bool {
        let mut more = 0;
        for (held, added) in self.0.iter_mut().zip(&other.0) {
            more |= added & !*held;
            *held |= added;
        }
        more != 0
    }

    /// Whether some variable is in both.
    pub fn meets(&self, other: &Self) -> bool {
        let mut pairs = self.0.iter().zip(&other.0);
        pairs.any(|(one, two)| one & two != 0)
    }
}

/// Whether a variable is followed.
#[derive(Clone, Copy, Debug)]
enum Known {
    /// Nobody asked for it.
    Unasked,
    /// It can't be.
    Refused,
    /// It is, by this number.
    Number(usize),
}

/// The variables a walk follows, each by a number of its own.
#[derive(Debug)]
pub(crate) struct Followed {
    /// Which they are, by these numbers.
    pub vars: Vec<VarId>,
    known: Vec<Known>,
    /// Whether one may be changed by what it holds too, as `x += 4` and `x++`
    /// do.
    with_steps: bool,
}

impl Followed {
    /// Follow no variable of a tree yet.
    pub fn none(tree: &Tree) -> Self {
        Self {
            vars: Vec::new(),
            known: vec![Known::Unasked; tree.var_count()],
            with_steps: false,
        }
    }

    /// Follow every variable that a walk can.
    pub fn all(edit: &Editor<'_>) -> Self {
        Self::with_steps(edit, edit.uses.declared().iter().copied())
    }

    /// Follow those of some variables that a walk can, also where one is
    /// changed by what it holds.
    pub fn with_steps(edit: &Editor<'_>, vars: impl IntoIterator<Item = VarId>) -> Self {
        let mut found = Self::none(edit.tree);
        found.with_steps = true;
        for var in vars {
            found.follow(edit, var);
        }
        found
    }

    /// Follow a variable, where a walk can. Gives its number.
    pub fn follow(&mut self, edit: &Editor<'_>, var: VarId) -> Option<usize> {
        if matches!(self.known[var.index()], Known::Unasked) {
            self.known[var.index()] = if can_follow(edit, var, self.with_steps) {
                self.vars.push(var);
                Known::Number(self.vars.len() - 1)
            } else {
                Known::Refused
            };
        }
        self.number(var)
    }

    fn number(&self, var: VarId) -> Option<usize> {
        match self.known[var.index()] {
            Known::Number(number) => Some(number),
            Known::Unasked | Known::Refused => None,
        }
    }
}

/// Whether a walk over the statements sees all that happens to a variable: it
/// has no first value, and is only read and set, by plain assignments or
/// `with_steps` by any.
fn can_follow(edit: &Editor<'_>, var: VarId, with_steps: bool) -> bool {
    let is_seen = |place: &ExprId| {
        let Above::Expr(user) = edit.uses.above(*place) else {
            // A pass took it out of the function.
            return true;
        };
        match edit.tree[user].kind {
            ExprKind::Read(_) | ExprKind::Assign(None, ..) => true,
            ExprKind::Assign(..) | ExprKind::Step { .. } => with_steps,
            _ => false,
        }
    };
    edit.tree[var].first.is_none() && edit.uses.of_var(var).iter().all(is_seen)
}

/// What a walk notes on its way.
pub(crate) trait Notes {
    /// Begin again: a new walk knows more. It writes over what is noted by
    /// place.
    fn clear(&mut self) {}

    /// A variable is set, and `read` is read after that.
    fn set(&mut self, _write: Write, _read: &Set) {}

    /// `read` is read after a statement that holds others.
    fn pass(&mut self, _stmt: StmtId, _read: &Set) {}

    /// `read` is read from the start of a side of an `if` on.
    fn begin(&mut self, _side: BlockId, _read: &Set) {}
}

/// What is read after the places where a variable is set to one and the same.
#[derive(Clone, Debug)]
pub(crate) struct Later {
    /// The variable it is set to a copy of. None for all that is no copy.
    pub copied: Option<usize>,
    /// The variables that are read before they are set again.
    pub read: Set,
}

/// What is read after each of the followed variables is set, in the order of
/// what it is set to. The loop of an interpreter goes from each of its
/// instructions to each, so a variable may be set at tens of thousands of
/// places there, but only to some hundred others.
#[derive(Debug)]
pub(crate) struct Lives(Vec<SmallVec<[Later; 2]>>);

impl Lives {
    /// Find it for a function. None where it has a jump that cannot be
    /// followed.
    pub fn of(edit: &Editor<'_>, followed: &Followed) -> Option<Self> {
        let none = Self(vec![SmallVec::new(); followed.vars.len()]);
        let (mut lives, read) = Walk::over(edit, followed, none)?;
        // A parameter is set where the function starts.
        for param in &edit.tree.params {
            if let Some(number) = followed.number(*param) {
                lives.set(Write::other(number), &read);
            }
        }
        Some(lives)
    }

    /// What is read after a variable is set, for each thing it is set to.
    pub fn after(&self, set: usize) -> &[Later] {
        &self.0[set]
    }

    /// Have one variable be another too: where it is set, that one is.
    pub fn join(&mut self, var: usize, to: usize) {
        for later in std::mem::take(&mut self.0[var]) {
            self.note(to, later.copied, &later.read);
        }
    }

    /// A variable is set to something, and `read` is read after that.
    fn note(&mut self, var: usize, copied: Option<usize>, read: &Set) {
        let known = &mut self.0[var];
        match known.binary_search_by_key(&copied, |later| later.copied) {
            Ok(at) => _ = known[at].read.join(read),
            Err(at) => known.insert(
                at,
                Later {
                    copied,
                    read: read.clone(),
                },
            ),
        }
    }
}

impl Notes for Lives {
    fn clear(&mut self) {
        self.0.iter_mut().for_each(SmallVec::clear);
    }

    fn set(&mut self, write: Write, read: &Set) {
        self.note(write.var, write.copied, read);
    }
}

/// What is read after each statement that holds others.
pub(crate) type After = ReadAt<StmtId>;

/// What is read from the start of each side of an `if` on.
pub(crate) type Starts = ReadAt<BlockId>;

/// Which of the variables that are followed are read from some places on.
#[derive(Debug)]
pub(crate) struct ReadAt<P> {
    followed: Followed,
    read: Noted<P>,
}

/// What is read from each place on.
#[derive(Debug)]
pub(crate) struct Noted<P>(FxHashMap<P, Set>);

impl Notes for Noted<StmtId> {
    fn pass(&mut self, stmt: StmtId, read: &Set) {
        self.0.insert(stmt, read.clone());
    }
}

impl Notes for Noted<BlockId> {
    fn begin(&mut self, side: BlockId, read: &Set) {
        self.0.insert(side, read.clone());
    }
}

impl<P: Copy + Eq + Hash> ReadAt<P>
where
    Noted<P>: Notes,
{
    /// Find it for a function. None where it has a jump that cannot be
    /// followed.
    pub fn of(edit: &Editor<'_>, followed: Followed) -> Option<Self> {
        let none = Noted(FxHashMap::default());
        let (read, _) = Walk::over(edit, &followed, none)?;
        Some(Self { followed, read })
    }

    /// Whether it is known where a variable is read.
    pub fn follows(&self, var: VarId) -> bool {
        self.followed.number(var).is_some()
    }

    /// Whether a variable may be read from a place on, before it is set again.
    pub fn reads(&self, place: P, var: VarId) -> bool {
        let (read, number) = (self.read.0.get(&place), self.followed.number(var));
        read.zip(number).is_none_or(|(read, var)| read.has(var))
    }
}

/// What is read from where `break` and `continue` go on. None outside a loop.
#[derive(Default)]
struct Jumps {
    out: Option<Set>,
    again: Option<Set>,
}

/// What is read from each label on, as far as it is known.
#[derive(Default)]
struct Labels {
    known: FxHashMap<Label, Set>,
    /// Whether some jump goes back to one.
    goes_back: bool,
    /// Whether this walk found more that is read from one on.
    has_grown: bool,
}

impl Labels {
    /// `read` is read from a label on.
    fn stands(&mut self, label: Label, read: &Set) {
        if let Some(known) = self.known.get_mut(&label) {
            self.has_grown |= known.join(read);
        } else {
            self.known.insert(label, read.clone());
            self.has_grown = true;
        }
    }

    /// Make `read` what is read after a jump to a label.
    fn go(&mut self, label: Label, read: &mut Set) {
        if let Some(known) = self.known.get(&label) {
            read.clone_from(known);
        } else {
            // The label stands further up. The next walk knows it.
            self.goes_back = true;
            read.clear();
        }
    }
}

/// What is read at a place in a loop.
struct Turn<'a> {
    /// What is read after the loop.
    after: Set,
    /// What is read from the place on, as far as the walk is.
    read: &'a mut Set,
}

/// A walk back over the statements. Each part of the function is given what is
/// read after it, and makes that what is read from its start on.
struct Walk<'a, N> {
    tree: &'a Tree,
    doings: Doings,
    /// How many variables are followed.
    count: usize,
    notes: N,
    jumps: Jumps,
    labels: Labels,
    /// Whether what the next turn of each loop reads is known.
    is_sure: bool,
    /// Whether there is a jump that cannot be followed.
    is_lost: bool,
}

impl<'a, N: Notes> Walk<'a, N> {
    /// Walk over a function until all is known. Gives the notes, and what the
    /// function needs at its start. None where it has a jump that cannot be
    /// followed.
    fn over(edit: &'a Editor<'_>, followed: &Followed, notes: N) -> Option<(N, Set)> {
        let body = edit.tree.body?;
        let mut walk = Self {
            tree: edit.tree,
            doings: Doings::of(edit, followed),
            count: followed.vars.len(),
            notes,
            jumps: Jumps::default(),
            labels: Labels::default(),
            is_sure: true,
            is_lost: false,
        };
        let mut read = walk.whole(body);
        // What is read from a label on is not known yet where a jump goes back
        // to it. Each walk but the last finds one more variable that is.
        while walk.labels.goes_back && walk.labels.has_grown {
            walk.notes.clear();
            read = walk.whole(body);
        }
        (!walk.is_lost).then_some((walk.notes, read))
    }

    /// Walk over the function once, and find what it needs at its start.
    fn whole(&mut self, body: BlockId) -> Set {
        self.labels.has_grown = false;
        let mut read = Set::none(self.count);
        self.block(body, &mut read);
        read
    }

    fn block(&mut self, block: BlockId, read: &mut Set) {
        for stmt in self.tree[block].iter().rev() {
            self.stmt(*stmt, read);
        }
    }

    fn stmt(&mut self, stmt: StmtId, read: &mut Set) {
        match self.tree[stmt].kind {
            StmtKind::Expr(value) => self.value(value, read),
            StmtKind::Local(var) => self.given(self.tree[var].first, read),
            StmtKind::Return(value) => {
                read.clear();
                self.given(value, read);
            }
            StmtKind::If(test, then, other) => {
                self.pass(stmt, read);
                let mut fails = read.clone();
                self.side(then, read);
                self.side(other, &mut fails);
                self.test(test, read, fails);
            }
            StmtKind::Switch(by, ways) => self.switch(by, ways, read),
            StmtKind::While(..) | StmtKind::Do(..) | StmtKind::For { .. } => {
                self.turns(stmt, read);
            }
            StmtKind::Comment(_) => {}
            _ => self.jump(stmt, read),
        }
    }

    /// A side of an `if`.
    fn side(&mut self, side: BlockId, read: &mut Set) {
        self.block(side, read);
        if self.is_sure {
            self.notes.begin(side, read);
        }
    }

    /// Note what is read after a statement, once that is known.
    fn pass(&mut self, stmt: StmtId, read: &Set) {
        if self.is_sure {
            self.notes.pass(stmt, read);
        }
    }

    /// A jump, or a label that one goes to.
    fn jump(&mut self, stmt: StmtId, read: &mut Set) {
        let to = match self.tree[stmt].kind {
            StmtKind::Label(label) => return self.labels.stands(label, read),
            StmtKind::Goto(label) => return self.labels.go(label, read),
            StmtKind::Break => self.jumps.out.as_ref(),
            StmtKind::Continue => self.jumps.again.as_ref(),
            _ => None,
        };
        match to {
            Some(to) => read.clone_from(to),
            None => self.is_lost = true,
        }
    }

    /// A `switch`. An arm that does not end in a jump goes on into the next,
    /// and the last into the default.
    fn switch(&mut self, by: ExprId, ways: SwitchId, read: &mut Set) {
        let ways = &self.tree[ways];
        let outer = self.jumps.out.replace(read.clone());
        self.block(ways.default, read);
        let mut starts = read.clone();
        for arm in ways.arms.iter().rev() {
            self.block(arm.body, read);
            starts.join(read);
        }
        self.jumps.out = outer;
        *read = starts;
        self.value(by, read);
    }

    /// A loop. One walk over it finds what it needs at its start, as if no
    /// turn came after it: a way that comes back to the start needs nothing
    /// there that the rest of it does not need by itself. A second walk then
    /// knows what the next turn reads. So what stands in one loop is walked
    /// over twice, what stands in two is three times, and so on.
    fn turns(&mut self, stmt: StmtId, read: &mut Set) {
        self.pass(stmt, read);
        let after = read.clone();
        read.clear();
        let mut turn = Turn { after, read };
        if self.is_sure {
            self.is_sure = false;
            self.turn(stmt, &mut turn);
            self.is_sure = true;
        }
        self.turn(stmt, &mut turn);
        self.begun(stmt, read);
    }

    /// One turn of a loop.
    fn turn(&mut self, stmt: StmtId, turn: &mut Turn<'_>) {
        match self.tree[stmt].kind {
            StmtKind::Do(body, test) => {
                self.way_on(Some(test), turn);
                self.body(body, turn);
            }
            StmtKind::While(test, body) => {
                self.body(body, turn);
                self.way_on(Some(test), turn);
            }
            StmtKind::For {
                test, step, body, ..
            } => {
                self.given(step, turn.read);
                self.body(body, turn);
                self.way_on(test, turn);
            }
            _ => {}
        }
    }

    /// What a `for` does first.
    fn begun(&mut self, stmt: StmtId, read: &mut Set) {
        if let StmtKind::For { first, .. } = self.tree[stmt].kind
            && let Some(first) = first
        {
            self.stmt(first, read);
        }
    }

    /// Whether to go round again. A loop without a test, or whose test is a
    /// number other than 0, is left by `break` alone.
    fn way_on(&mut self, test: Option<ExprId>, turn: &mut Turn<'_>) {
        if let Some(test) = test
            && matches!(self.tree.number_of(test), None | Some(0))
        {
            self.test(test, turn.read, turn.after.clone());
        }
    }

    /// The statements of a loop.
    fn body(&mut self, body: BlockId, turn: &mut Turn<'_>) {
        let jumps = Jumps {
            out: Some(turn.after.clone()),
            again: Some(turn.read.clone()),
        };
        let outer = std::mem::replace(&mut self.jumps, jumps);
        self.block(body, turn.read);
        self.jumps = outer;
    }

    fn given(&mut self, value: Option<ExprId>, read: &mut Set) {
        if let Some(value) = value {
            self.value(value, read);
        }
    }

    /// A test, with what is read where it holds and where it `fails`. What
    /// the right side of a `&&` sets is set wherever the whole holds.
    fn test(&mut self, test: ExprId, read: &mut Set, mut fails: Set) {
        match self.tree[test].kind {
            _ if self.doings.last_of(test).is_none() => {
                read.join(&fails);
            }
            ExprKind::Binary(Operator::Both, left, right) => {
                self.test(right, read, fails.clone());
                self.test(left, read, fails);
            }
            ExprKind::Binary(Operator::Either, left, right) => {
                let mut second = read.clone();
                self.test(right, &mut second, fails);
                self.test(left, read, second);
            }
            ExprKind::Choose(by, then, other) => {
                let mut second = read.clone();
                self.test(then, read, fails.clone());
                self.test(other, &mut second, fails);
                self.test(by, read, second);
            }
            ExprKind::Unary(Prefix::IsFalse, inner) => {
                std::mem::swap(read, &mut fails);
                self.test(inner, read, fails);
            }
            _ => {
                read.join(&fails);
                self.value(test, read);
            }
        }
    }

    /// An expression, by the list of what it does.
    fn value(&mut self, value: ExprId, read: &mut Set) {
        let mut last = self.doings.last_of(value);
        while let Some((does, before)) = self.doings.at(last) {
            self.done(does, read);
            last = before;
        }
    }

    /// One thing that an expression does.
    fn done(&mut self, does: Does, read: &mut Set) {
        match does {
            Does::Reads(var) => read.insert(var),
            Does::Sets(write) => {
                if self.is_sure {
                    self.notes.set(write, read);
                }
                read.remove(write.var);
            }
            Does::Decides(operator) => {
                let fails = read.clone();
                self.test(operator, read, fails);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::small::Small;
    use crate::tree::Arm;
    use crate::ty::Ty;
    use StmtKind::{Break, Continue, Do, Expr, Goto, If, While};

    /// Which variables are read after the first one is set, all of them being
    /// followed.
    fn after_first(
        mut small: Small,
        stmts: impl IntoIterator<Item = StmtKind>,
    ) -> Option<Vec<usize>> {
        small.run(stmts);
        let edit = Editor::new(&mut small.tree);
        let mut followed = Followed::none(edit.tree);
        for var in &small.vars {
            followed.follow(&edit, *var)?;
        }
        let lives = Lives::of(&edit, &followed)?;
        let is_read = |var: &usize| lives.after(0).iter().any(|later| later.read.has(*var));
        Some((0..small.vars.len()).filter(is_read).collect())
    }

    #[test]
    fn only_what_every_walk_sees_is_followed() {
        let mut small = Small::new(4);
        let place = small.tree.var(small.vars[0]);
        let address = small.tree.address(place);
        let (step, more) = (small.set(1, 3), small.read(2));
        if let ExprKind::Assign(op, ..) = &mut small.tree[step].kind {
            *op = Some(Operator::Add);
        }
        small.run([address, step, more].map(Expr));
        small.tree[small.vars[2]].first = Some(small.number(5));
        let edit = Editor::new(&mut small.tree);
        let mut followed = Followed::none(edit.tree);
        let numbers = small.vars.iter().map(|var| followed.follow(&edit, *var));
        assert_eq!(numbers.collect::<Vec<_>>(), [None, None, None, Some(0)]);
    }

    #[test]
    fn a_parameter_is_set_at_the_start() {
        let mut small = Small::new(3);
        small.tree.params.push(small.vars[0]);
        let line = [small.read(1), small.set(2, 1), small.read(2)].map(Expr);
        assert_eq!(after_first(small, line), Some(vec![1]));
    }

    #[test]
    fn what_is_set_to_the_same_is_noted_once() {
        // `0 = 1; 2; 0 = 3; 0 = 1; 4; 0 = 3;`
        let mut small = Small::new(5);
        let first = [small.set(0, 1), small.read(2), small.set(0, 3)];
        let next = [small.set(0, 1), small.read(4), small.set(0, 3)];
        small.run(first.into_iter().chain(next).map(Expr));
        let edit = Editor::new(&mut small.tree);
        let lives = Lives::of(&edit, &Followed::all(&edit)).unwrap();
        let noted = lives.after(0).iter().map(|later| {
            let read = (0..5).filter(|var| later.read.has(*var));
            (later.copied, read.collect())
        });
        let (one, three) = ((Some(1), vec![1, 2, 3, 4]), (Some(3), vec![1, 3, 4]));
        assert_eq!(noted.collect::<Vec<_>>(), [one, three]);
    }

    #[test]
    fn a_loop_needs_what_its_next_turn_reads() {
        // `while (3) { 1; 0 = 2; }`
        let mut small = Small::new(4);
        let turn = [small.read(1), small.set(0, 2)].map(Expr);
        let (test, turn) = (small.read(3), small.block(turn));
        assert_eq!(after_first(small, [While(test, turn)]), Some(vec![1, 2, 3]));
        // `do { 0 = 0; } while (0); 1;`
        let mut small = Small::new(2);
        let turn = Expr(small.set(0, 0));
        let looped = Do(small.block([turn]), small.number(0));
        let after = Expr(small.read(1));
        assert_eq!(after_first(small, [looped, after]), Some(vec![0, 1]));
    }

    #[test]
    fn a_for_sets_before_it_tests_and_steps_after_a_turn() {
        // `0 = 0; for (1 = 2; 3; 1 = 4) { 1; }`
        let mut small = Small::new(5);
        let (set, start) = (Expr(small.set(0, 0)), Expr(small.set(1, 2)));
        let turn = Expr(small.read(1));
        let looped = StmtKind::For {
            first: Some(small.tree.stmt(start)),
            test: Some(small.read(3)),
            step: Some(small.set(1, 4)),
            body: small.block([turn]),
        };
        assert_eq!(after_first(small, [set, looped]), Some(vec![2, 3, 4]));
    }

    /// Whether a side of `if (<test>)` that reads 2 can find it as it was
    /// before the test: the first side, and the other.
    fn finds_old(test: impl Fn(&mut Small) -> ExprId) -> [bool; 2] {
        [true, false].map(|holds| {
            let mut small = Small::new(4);
            let (first, test) = (Expr(small.set(0, 0)), test(&mut small));
            let read = Expr(small.read(2));
            let (one, two) = (small.block([read]), small.block([]));
            let (then, other) = if holds { (one, two) } else { (two, one) };
            let read = after_first(small, [first, If(test, then, other)]);
            read.is_some_and(|read| read.contains(&2))
        })
    }

    /// `1 && (2 = 3)`, or with `||`.
    fn joined(small: &mut Small, op: Operator) -> ExprId {
        let (left, right) = (small.read(1), small.set(2, 3));
        small.tree.binary(op, left, right, Ty::BOOL)
    }

    #[test]
    fn a_test_sets_only_where_it_got_that_far() {
        let and = finds_old(|small| joined(small, Operator::Both));
        let or = finds_old(|small| joined(small, Operator::Either));
        let not = finds_old(|small| {
            let test = joined(small, Operator::Both);
            small.tree.unary(Prefix::IsFalse, test)
        });
        assert_eq!(
            [and, or, not],
            [[false, true], [true, false], [true, false]]
        );
    }

    #[test]
    fn a_choice_sets_only_what_every_way_does() {
        // `(2 = 3) ? 1 : 1`, and `1 ? (2 = 3) : 1`.
        let chosen = |small: &mut Small, is_first: bool| {
            let (one, two) = (small.read(1), small.set(2, 3));
            let (by, then) = if is_first { (two, one) } else { (one, two) };
            let other = small.read(1);
            small.tree.expr(ExprKind::Choose(by, then, other), Ty::INT)
        };
        assert_eq!(finds_old(|small| chosen(small, true)), [false, false]);
        assert_eq!(finds_old(|small| chosen(small, false)), [true, true]);
    }

    #[test]
    fn what_is_turned_round_is_read() {
        // `0 = 0; if (!1) {}`
        let mut small = Small::new(2);
        let (set, read) = (Expr(small.set(0, 0)), small.read(1));
        let test = small.tree.unary(Prefix::IsFalse, read);
        let (then, other) = (small.block([]), small.block([]));
        assert_eq!(
            after_first(small, [set, If(test, then, other)]),
            Some(vec![1])
        );
    }

    #[test]
    fn a_choice_within_an_expression_is_made_once() {
        // `3 = 1 && (0 = 2); 1;`
        let mut small = Small::new(4);
        let (left, right) = (small.read(1), small.set(0, 2));
        let value = small.tree.binary(Operator::Both, left, right, Ty::INT);
        let place = small.tree.var(small.vars[3]);
        let line = [small.tree.assign(place, value), small.read(1)].map(Expr);
        assert_eq!(after_first(small, line), Some(vec![1]));
    }

    /// `switch (3) { <arms> default: 2; }`
    fn chosen(small: &mut Small, arms: [Vec<StmtKind>; 2]) -> StmtKind {
        let arms = arms.map(|stmts| Arm {
            numbers: SmallVec::new(),
            body: small.block(stmts),
        });
        let default = Expr(small.read(2));
        let default = small.block([default]);
        let ways = small.tree.switch(arms.into(), default);
        StmtKind::Switch(small.read(3), ways)
    }

    #[test]
    fn an_arm_goes_on_into_the_next() {
        let mut small = Small::new(5);
        let (one, two) = (Expr(small.set(0, 0)), Expr(small.read(1)));
        let chosen = chosen(&mut small, [vec![one], vec![two, Break]]);
        let after = Expr(small.read(4));
        assert_eq!(after_first(small, [chosen, after]), Some(vec![1, 4]));
    }

    #[test]
    fn a_switch_needs_what_any_arm_reads() {
        let mut small = Small::new(5);
        let (set, one) = (Expr(small.set(0, 0)), Expr(small.read(1)));
        let two = Expr(small.read(4));
        let chosen = chosen(&mut small, [vec![one, Break], vec![two, Break]]);
        assert_eq!(after_first(small, [set, chosen]), Some(vec![1, 2, 3, 4]));
    }

    #[test]
    fn a_break_leaves_the_loop_it_stands_in() {
        // `while (1) { 0 = 0; break; <inner> 2; } 1;`
        let mut small = Small::new(5);
        let nothing = small.block([]);
        let inner = [
            chosen(&mut small, [vec![], vec![]]),
            While(small.read(4), nothing),
        ];
        for inner in inner {
            let mut small = Small {
                tree: small.tree.clone(),
                vars: small.vars.clone(),
            };
            let (set, last) = (Expr(small.set(0, 0)), Expr(small.read(2)));
            let turn = small.block([set, Break, inner, last]);
            let looped = While(small.number(1), turn);
            let after = Expr(small.read(1));
            assert_eq!(after_first(small, [looped, after]), Some(vec![1]));
        }
    }

    #[test]
    fn jumps_go_where_they_say() {
        // `do { 0 = 0; <jump>; 1; } while (2); 3; L: 4;`
        let read_after = |jump: StmtKind, label: Label| {
            let mut small = Small::new(5);
            let (set, skipped) = (Expr(small.set(0, 0)), Expr(small.read(1)));
            let turn = small.block([set, jump, skipped]);
            let looped = Do(turn, small.read(2));
            let (left, last) = (Expr(small.read(3)), Expr(small.read(4)));
            after_first(small, [looped, left, StmtKind::Label(label), last])
        };
        let label = Label(1);
        assert_eq!(read_after(Break, label), Some(vec![3, 4]));
        assert_eq!(read_after(Continue, label), Some(vec![0, 2, 3, 4]));
        assert_eq!(read_after(Goto(label), label), Some(vec![4]));
        assert_eq!(read_after(StmtKind::Return(None), label), Some(vec![]));
        // A `break` that nothing holds goes nowhere.
        assert_eq!(after_first(Small::new(1), [Break]), None);
    }

    #[test]
    fn a_goto_may_go_back() {
        // `1: 1; 1 = 2; 0 = 2; goto 1;`
        let mut small = Small::new(3);
        let line = [small.read(1), small.set(1, 2), small.set(0, 2)].map(Expr);
        let (start, back) = (StmtKind::Label(Label(1)), Goto(Label(1)));
        let stmts = [start].into_iter().chain(line).chain([back]);
        assert_eq!(after_first(small, stmts), Some(vec![1, 2]));
    }

    #[test]
    fn a_goto_may_go_back_to_where_another_does() {
        // `1: 1; 2: 2; if (3) { goto 1; } 0 = 2; goto 2;`
        let mut small = Small::new(4);
        let [one, two, set] = [small.read(1), small.read(2), small.set(0, 2)].map(Expr);
        let (then, other) = (small.block([Goto(Label(1))]), small.block([]));
        let branch = If(small.read(3), then, other);
        let [first, second] = [1, 2].map(|at| StmtKind::Label(Label(at)));
        let stmts = [first, one, second, two, branch, set, Goto(Label(2))];
        assert_eq!(after_first(small, stmts), Some(vec![1, 2, 3]));
    }
}
