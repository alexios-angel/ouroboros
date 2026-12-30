//! A `do ... while (t)` as the `while (t)` it was, where its first test is
//! known to hold.
//!
//! A compiler that turns a loop round leaves the first test before it, as an
//! `if`, or leaves it out where it sees how the loop starts. The `if` goes, and
//! the loop asks at its top again.

use super::Loops;
use crate::editor::Editor;
use crate::liveness::After;
use crate::tree::{BlockId, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, VarId};

/// A variable that stands for another in the test of a loop: the loop ends by
/// copying it to that.
type Alias = Option<(VarId, VarId)>;

/// What stands around a loop that is tested once before it is gone into:
/// `if (!t) return v; x = k; ... do { ... } while (t); return w;`.
struct Tested {
    guard: StmtId,
    test: ExprId,
    early: Option<ExprId>,
    /// The variables that are set to numbers between the two.
    starts: Vec<(VarId, i128)>,
    late: Option<ExprId>,
}

/// What the ways to a loop do last.
#[derive(Default)]
struct WaysIn {
    /// The statements that set a variable last, one for each way.
    set: Vec<StmtId>,
    /// What comes after one of these.
    after: Vec<StmtId>,
}

impl Loops<'_> {
    /// The variable that the last statement of a `do` copies, and to which,
    /// where nothing goes on to the test past the copy.
    fn copied(&self, body: BlockId) -> Alias {
        let tree = &*self.edit.tree;
        let (place, value) = tree.assignment(*tree[body].last()?)?;
        let is_copy = matches!(tree[value].kind, ExprKind::Read(_)) && !self.goes_on(body);
        is_copy.then_some((tree.var_of(value)?, tree.var_of(place)?))
    }

    /// How the test of a loop is read for it to ask what one before the loop
    /// does: as it is, or of the variable that the loop ends by setting. That
    /// is no copy yet when the loop is come to, so the two are not one.
    fn read_as(&self, body: BlockId, asks: impl Fn(Alias) -> bool) -> Option<Alias> {
        let ways = [None, self.copied(body)];
        ways.into_iter().find(|alias| asks(*alias))
    }

    /// Write `if (!t) return v; x = k; ... do { ... } while (t); return w;` as
    /// `x = k; ... while (t) { ... } return w;`: the `while` that a compiler
    /// tests once before it goes in, where `w`, with each such `x` at its `k`,
    /// is `v`.
    pub(super) fn uninverted(&mut self, stmt: StmtId) {
        let StmtKind::Do(body, test) = self.edit.tree[stmt].kind else {
            return;
        };
        let Some(once) = self.tested_once(stmt) else {
            return;
        };
        let alias = self.read_as(body, |alias| self.are_opposite(test, once.test, alias));
        if let Some(alias) = alias
            && !self.asks_of_started(test, alias, &once.starts)
            && self.gives_back(&once)
        {
            self.edit.take_out(&[once.guard]);
            self.make_while(stmt, alias);
        }
    }

    /// What stands around a loop, where that is a [`Tested`].
    fn tested_once(&self, stmt: StmtId) -> Option<Tested> {
        let tree = &*self.edit.tree;
        let (starts, guard) = self.starts_before(stmt)?;
        let StmtKind::If(test, then, other) = tree[guard].kind else {
            return None;
        };
        let returns = [self.edit.only(then)?, self.edit.after(stmt)?];
        let [StmtKind::Return(early), StmtKind::Return(late)] = returns.map(|each| tree[each].kind)
        else {
            return None;
        };
        tree[other].is_empty().then_some(Tested {
            guard,
            test,
            early,
            starts,
            late,
        })
    }

    /// The variables that are set to numbers right before a loop, the last
    /// first, and the statement before those.
    fn starts_before(&self, stmt: StmtId) -> Option<(Vec<(VarId, i128)>, StmtId)> {
        let (block, at) = self.edit.place_of(stmt)?;
        let before = &self.edit.tree[block][..at];
        let starts = before.iter().rev();
        let starts: Vec<_> = starts.map_while(|each| self.started(*each)).collect();
        let first = at.checked_sub(starts.len() + 1)?;
        Some((starts, before[first]))
    }

    /// Whether a test reads a variable that is started, once each stands for
    /// the one it is copied to.
    fn asks_of_started(&self, test: ExprId, alias: Alias, starts: &[(VarId, i128)]) -> bool {
        let stands_for = |var| match alias {
            Some((from, to)) if from == var => to,
            _ => var,
        };
        self.edit.tree.any_under(test, &|part| {
            let read = self.edit.tree.read_var_of(part).map(stands_for);
            starts.iter().any(|(var, _)| Some(*var) == read)
        })
    }

    /// Whether `test` asks the opposite of what `tested` asks, of the same
    /// values.
    fn are_opposite(&self, test: ExprId, tested: ExprId, alias: Alias) -> bool {
        let tree = &*self.edit.tree;
        let Some((op, left, right)) = tree.compared(test) else {
            return false;
        };
        let Some((other, first, second)) = tree.compared(tested) else {
            return false;
        };
        other.opposite() == Some(op)
            && tree.same_but(left, first, alias)
            && tree.same_but(right, second, alias)
    }

    /// Whether the function gives back after a loop what it does before it,
    /// once each variable that is started holds its number.
    fn gives_back(&self, once: &Tested) -> bool {
        let tree = &*self.edit.tree;
        let (Some(value), Some(wanted)) = (once.late, once.early) else {
            return once.late.is_none() && once.early.is_none();
        };
        let start = |part| {
            let read = tree.read_var_of(part);
            once.starts.iter().find(|(var, _)| Some(*var) == read)
        };
        if let Some((_, number)) = start(value) {
            return tree.number_of(wanted) == Some(*number);
        }
        tree.same(value, wanted) && !tree.any_under(value, &|part| start(part).is_some())
    }

    /// Whether two tests ask the same of the same values, `y < x` the same as
    /// `x > y`.
    fn ask_the_same(&self, one: ExprId, two: ExprId, alias: Alias) -> bool {
        let tree = &*self.edit.tree;
        if tree.same_but(one, two, alias) {
            return true;
        }
        let Some((op, left, right)) = tree.compared(one) else {
            return false;
        };
        let Some((other, first, second)) = tree.compared(two) else {
            return false;
        };
        op.turned_around() == Some(other)
            && tree.same_but(left, second, alias)
            && tree.same_but(right, first, alias)
    }

    /// Write `if (t) { x = e; do { ... } while (t); }` as `x = e; while (t) {
    /// ... }`, where `e` can be worked out whether or not it is needed, and
    /// nothing else reads `x`.
    pub(super) fn rested(&mut self, stmt: StmtId) {
        let StmtKind::Do(body, test) = self.edit.tree[stmt].kind else {
            return;
        };
        let Some((guard, tested)) = self.guard_around(stmt) else {
            return;
        };
        let alias = self.read_as(body, |alias| self.ask_the_same(test, tested, alias));
        if let Some(alias) = alias
            && self.are_needless(stmt, guard, tested)
            && let Some(block) = self.edit.uses.block_of(stmt)
            && let Some((outer, place)) = self.edit.place_of(guard)
        {
            let inner = std::mem::take(&mut self.edit.tree[block]);
            self.edit.insert(outer, place, &inner);
            self.edit.take_out(&[guard]);
            self.make_while(stmt, alias);
        }
    }

    /// The `if` whose first side a loop ends, and what it asks, where it has no
    /// other side and does nothing but ask.
    fn guard_around(&self, stmt: StmtId) -> Option<(StmtId, ExprId)> {
        let tree = &*self.edit.tree;
        let block = self.edit.uses.block_of(stmt)?;
        let guard = self.edit.uses.holder_of(block)?;
        let StmtKind::If(tested, then, other) = tree[guard].kind else {
            return None;
        };
        let is_last = then == block && tree[block].last() == Some(&stmt);
        let is_plain = tree[other].is_empty() && tree.is_idle(tested);
        (is_last && is_plain).then_some((guard, tested))
    }

    /// Whether the statements before a loop each set a variable of their own
    /// that nothing reads after the `guard` around them or in its test, and may
    /// be done where they were not.
    fn are_needless(&self, stmt: StmtId, guard: StmtId, tested: ExprId) -> bool {
        let tree = &*self.edit.tree;
        let (Some(after), Some((block, at))) = (&self.after, self.edit.place_of(stmt)) else {
            return false;
        };
        let mut seen = Vec::new();
        tree[block][..at].iter().all(|each| {
            let set = spared(tree, after, *each, guard);
            let set = set.filter(|var| !seen.contains(var) && !tree.reads_var(tested, *var));
            seen.extend(set);
            set.is_some()
        })
    }

    /// Write `x = 0; do { ... } while (x != 7);` as `x = 0; while (x != 7) { ...
    /// }`, as the test holds of the number that the loop starts with.
    pub(super) fn entered(&mut self, stmt: StmtId) {
        if let StmtKind::Do(_, test) = self.edit.tree[stmt].kind
            && self.holds_at_first(test, stmt) == Some(true)
        {
            self.make_while(stmt, None);
            self.edit.sink_step(stmt);
        }
    }

    /// Whether what a loop asks holds of the number that its counter starts
    /// with. None where that is not known.
    fn holds_at_first(&self, test: ExprId, stmt: StmtId) -> Option<bool> {
        let tree = &*self.edit.tree;
        let ExprKind::Binary(op, left, right) = tree[test].kind else {
            return None;
        };
        let start = self.start_of(stmt, self.edit.own_read(left)?)?;
        let (_, first) = self.started(start)?;
        let last = tree.number_of(right)?;
        let is_whole = tree.whole_bits(right) > 0 && tree[left].ty == tree[right].ty;
        Some(is_whole && op.holds(first, last))
    }

    /// Write `if (t) { ...; if (v == 0) continue; x = v; } else { ...; x = 7; }
    /// do { ... } while (x != 0);` as `if (t) { ...; x = v; } else { ...; x = 7;
    /// } while (x != 0) { ... }`, where the turn of the loop around it ends
    /// there: each way in asks what the test does, or is sure of its answer.
    pub(super) fn sure(&mut self, stmt: StmtId) {
        let tree = &*self.edit.tree;
        let StmtKind::Do(_, test) = tree[stmt].kind else {
            return;
        };
        let Some((block, at)) = self.edit.place_of(stmt) else {
            return;
        };
        let Some((value, kept)) = tree.asks_zero(test, Operator::NotEqual) else {
            return;
        };
        let Some(var) = self.edit.own_read(value) else {
            return;
        };
        let mut ways = WaysIn::default();
        if !self.ways_in(&tree[block][..at], var, &mut ways) || ways.set.is_empty() {
            return;
        }
        if let Some(guards) = self.guards(&ways, stmt, kept)
            && (guards.is_empty() || self.are_spare(&ways, &guards, stmt))
        {
            let guards: Vec<_> = guards.iter().map(|(_, guard)| *guard).collect();
            self.edit.take_out(&guards);
            self.make_while(stmt, None);
            self.edit.sink_step(stmt);
        }
    }

    /// Those of the statements that set a loop's variable last which are not
    /// sure to set it to something else than 0, each with the `if` before it
    /// that asks for `kept` bits what the loop's test does. None where one has
    /// no such `if`.
    fn guards(&self, ways: &WaysIn, stmt: StmtId, kept: u32) -> Option<Vec<(StmtId, StmtId)>> {
        let tree = &*self.edit.tree;
        let mut found = Vec::new();
        for each in &ways.set {
            let (place, value) = tree.assignment(*each)?;
            let number = tree.number_of(value).unwrap_or(0);
            if number.trailing_zeros() >= kept.min(tree.whole_bits(place)) {
                found.push((*each, self.asked_before(*each, stmt, kept)?));
            }
        }
        Some(found)
    }

    /// Find the statements that set a variable last on each way through some,
    /// and what comes after one of them. Gives whether each way has one.
    fn ways_in(&self, stmts: &[StmtId], var: VarId, found: &mut WaysIn) -> bool {
        let tree = &*self.edit.tree;
        let mut each = stmts.iter();
        let last = each.rposition(|each| !tree.leaves_alone(*each, var));
        found
            .after
            .extend(&stmts[last.map_or(0, |last| last + 1)..]);
        let Some(last) = last.map(|last| stmts[last]) else {
            return false;
        };
        if tree.sets(last, var) {
            found.set.push(last);
            return true;
        }
        let StmtKind::If(_, then, other) = tree[last].kind else {
            return false;
        };
        let mut arms = [then, other].into_iter();
        arms.all(|arm| tree.goes_away(arm, None) || self.ways_in(&tree[arm], var, found))
    }

    /// The `if (v == 0) continue;` right before a statement `x = v;`, where
    /// that goes on past `whole`, the last of its turn, and asks for as many
    /// bits of `v` as `kept` and `x` hold.
    fn asked_before(&self, stmt: StmtId, whole: StmtId, kept: u32) -> Option<StmtId> {
        let tree = &*self.edit.tree;
        let guard = self.edit.before(stmt)?;
        let (leaving, (asked, bits)) = self.goes_on_at_zero(guard)?;
        let (place, value) = tree.assignment(stmt)?;
        let (value, held) = tree.kept_bits(value);
        let is_asked = bits == held.min(kept).min(tree.whole_bits(place));
        let is_so = is_asked && tree.same(asked, value) && self.ends_turn(leaving, whole);
        is_so.then_some(guard)
    }

    /// The `continue` of a statement `if (v == 0) continue;`, and the
    /// `kept_bits` of what that asks for.
    fn goes_on_at_zero(&self, guard: StmtId) -> Option<(StmtId, (ExprId, u32))> {
        let tree = &*self.edit.tree;
        let StmtKind::If(test, then, other) = tree[guard].kind else {
            return None;
        };
        let leaving = self.edit.only(then)?;
        let goes_on = tree[leaving].kind == StmtKind::Continue && tree[other].is_empty();
        let asked = tree.asks_zero(test, Operator::Equal)?;
        goes_on.then_some((leaving, asked))
    }

    /// Whether the turn that a `continue` ends also ends where `stmt` does.
    fn ends_turn(&self, leaving: StmtId, mut stmt: StmtId) -> bool {
        let uses = &self.edit.uses;
        let around = |stmt| uses.block_of(stmt).and_then(|block| uses.holder_of(block));
        let mut whole = around(leaving);
        while whole.is_some_and(|whole| !self.edit.tree.is_loop(whole)) {
            whole = whole.and_then(around);
        }
        while self.is_last(stmt)
            && let Some(outer) = around(stmt)
        {
            if Some(outer) == whole {
                return true;
            }
            if !matches!(self.edit.tree[outer].kind, StmtKind::If(..)) {
                return false;
            }
            stmt = outer;
        }
        false
    }

    /// Whether a statement is the last one of its block.
    fn is_last(&self, stmt: StmtId) -> bool {
        let block = self.edit.uses.block_of(stmt);
        block.is_some_and(|block| self.edit.tree[block].last() == Some(&stmt))
    }

    /// Whether the statements that are done now where they were not only set
    /// variables that nothing reads after a loop.
    fn are_spare(&mut self, ways: &WaysIn, guards: &[(StmtId, StmtId)], stmt: StmtId) -> bool {
        // The function has changed since `after` was found.
        let edit = Editor::new(self.edit.tree);
        let Some(after) = After::of(&edit) else {
            return false;
        };
        let mut stmts = guards.iter().map(|(set, _)| set).chain(&ways.after);
        stmts.all(|each| spared(edit.tree, &after, *each, stmt).is_some())
    }

    /// Make a `do` a `while`, whose test reads the one variable of `alias` as
    /// the other.
    fn make_while(&mut self, stmt: StmtId, alias: Alias) {
        let StmtKind::Do(body, test) = self.edit.tree[stmt].kind else {
            return;
        };
        self.edit.tree[stmt].kind = StmtKind::While(test, body);
        if let Some((from, to)) = alias {
            let edit = &self.edit;
            let is_asked = |place: &ExprId| {
                let is_read = edit.read_of(*place).is_some();
                is_read && edit.uses.stmt_of(*place) == Some(stmt)
            };
            let places = edit.uses.of_var(from).iter().copied();
            for place in places.filter(is_asked).collect::<Vec<_>>() {
                self.edit.use_instead(place, to);
            }
        }
    }
}

/// The variable that a statement sets, where nothing reads that after `whole`
/// and it may be set where it was not.
fn spared(tree: &Tree, after: &After, stmt: StmtId, whole: StmtId) -> Option<VarId> {
    let (place, value) = tree.assignment(stmt)?;
    let var = tree.var_of(place)?;
    let is_spare = after.follows(var) && !after.reads(whole, var) && tree.always_works(value);
    is_spare.then_some(var)
}

impl Tree {
    /// A comparison of whole numbers, and its two sides.
    fn compared(&self, test: ExprId) -> Option<(Operator, ExprId, ExprId)> {
        match self[test].kind {
            ExprKind::Binary(op, left, right) if !self.is_real(left) => Some((op, left, right)),
            _ => None,
        }
    }

    /// What a whole number is cast from, and how many of its low bits the
    /// casts keep: it is 0 where those are.
    fn kept_bits(&self, mut value: ExprId) -> (ExprId, u32) {
        let mut kept = self.whole_bits(value);
        while let Some(inner) = self.before_cast(value)
            && self.whole_bits(value).min(self.whole_bits(inner)) > 1
        {
            value = inner;
            kept = kept.min(self.whole_bits(value));
        }
        (value, kept)
    }

    /// The `kept_bits` of what a test compares with 0 by an operator.
    fn asks_zero(&self, test: ExprId, by: Operator) -> Option<(ExprId, u32)> {
        let ExprKind::Binary(op, value, zero) = self[test].kind else {
            return None;
        };
        let is_so = op == by && self.number_of(zero) == Some(0);
        let kept = self.kept_bits(value);
        (is_so && kept.1 > 1).then_some(kept)
    }
}
