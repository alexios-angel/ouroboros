//! The clause search: `sat.py`, step for step.
//!
//! Variables are positive numbers and a literal is a variable or its negation.
//! The search is deterministic: it decides the free variable met most in
//! recent conflicts, the lowest number among equals, and gives it the value it
//! last had, false at first. The same clauses give the same answer, the same
//! values and the same count of steps on every run, and the same as the
//! Python gives.
//!
//! The method is the usual one. Deciding a variable opens a *level*; what
//! follows from the decisions is worked out by *propagation* over the clauses
//! that *watch* each literal; and a clause that comes out all false is a
//! *conflict*, from which a new clause is *learnt* that keeps the search from
//! going that way again.

mod queue;

use std::cmp::Reverse;

use self::queue::Queue;
use crate::Lit;

/// In `reason`: no clause forced the literal. It was decided, or learnt alone.
const NO_CLAUSE: u32 = u32::MAX;
/// How much more a conflict counts than the one before it.
const GROWTH: f64 = 1.05;
/// When a conflict counts for more than `TOO_MUCH`, every activity is
/// multiplied by `SCALE_DOWN`, so that none grows out of a float's range. The
/// Python multiplies by this same number; dividing would round differently.
const TOO_MUCH: f64 = 1e100;
const SCALE_DOWN: f64 = 1e-100;
/// Conflicts before the first restart. The wait grows by half each time.
const FIRST_RESTART: u64 = 100;

/// How a search ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Found {
    /// No values make every clause true.
    Nothing,
    /// Values that do were found; [`Sat::is_true`] reads them.
    Model,
    /// The budget of steps ran out first.
    Spent,
}

/// What a clause does when one of the two literals it watches becomes false.
enum Watch {
    /// It watches another literal instead, and is this literal's no longer.
    Moved,
    /// Its other watched literal is true, so it holds whatever the rest is.
    Kept,
    /// Every other literal is false, so the one left must be true.
    Forces(Lit),
    /// Every literal is false.
    Conflict,
}

/// Every clause, back to back in one array.
#[derive(Clone)]
struct Clauses {
    lits: Vec<Lit>,
    /// Clause `n` is `lits[starts[n]..starts[n + 1]]`, so this has one entry
    /// more than there are clauses.
    starts: Vec<u32>,
}

impl Default for Clauses {
    fn default() -> Self {
        Self {
            lits: Vec::new(),
            starts: vec![0],
        }
    }
}

impl Clauses {
    fn clear(&mut self) {
        self.lits.clear();
        self.starts.truncate(1);
    }

    fn len(&self) -> usize {
        self.starts.len() - 1
    }

    /// Where the literals of clause `number` begin and end in `lits`.
    #[inline]
    fn bounds(&self, number: usize) -> (usize, usize) {
        (
            self.starts[number] as usize,
            self.starts[number + 1] as usize,
        )
    }

    /// The literals pushed onto `lits` since the last clause ended are a
    /// clause. Gives its number.
    #[inline]
    fn close(&mut self) -> u32 {
        self.starts.push(self.lits.len() as u32);
        (self.len() - 1) as u32
    }
}

/// Where a literal's watchers are kept in `Sat::watches`.
#[inline]
fn slot(literal: Lit) -> usize {
    2 * variable(literal) + usize::from(literal < 0)
}

/// The variable a literal is of.
#[inline]
fn variable(literal: Lit) -> usize {
    literal.unsigned_abs() as usize
}

/// Make `list` hold `size` copies of `fill`, in the memory it has.
fn refill<T: Clone>(list: &mut Vec<T>, size: usize, fill: T) {
    list.clear();
    list.resize(size, fill);
}

/// How much a [`Sat`] holds at one moment: what is added after it can be
/// dropped again with [`Sat::cut_back`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Extent {
    clauses: usize,
    literals: usize,
    variables: usize,
    empty: bool,
}

/// Clauses, and the search over them.
#[derive(Default)]
pub(crate) struct Sat {
    /// Every clause as it was added. A search changes none of them, so when
    /// the latest are dropped the rest are what they were when they were added.
    clauses: Clauses,
    /// What a search works on: a copy of `clauses`, in which it moves the
    /// literals a clause watches to the front, and to which it adds what it
    /// learns.
    searched: Clauses,
    /// How many variables there are. They are numbered from 1.
    count: usize,
    /// A clause with no literal was added, which nothing makes true.
    empty: bool,
    /// Clauses looked at by the last `solve`, which is what its budget counts.
    steps: u64,

    // What a search works with. After `solve` gives `Model`, `value` holds it.
    /// By variable: 1 true, -1 false, 0 free.
    value: Vec<i8>,
    /// By variable: the level it got its value at. Level 0 is before any decision.
    level: Vec<u32>,
    /// By variable: the clause that forced its value, or `NO_CLAUSE`.
    reason: Vec<u32>,
    /// The literals made true, in the order they were.
    trail: Vec<Lit>,
    /// Where each level starts on the trail.
    marks: Vec<usize>,
    /// How far along the trail the consequences have been followed.
    head: usize,
    /// By literal (see `slot`): the clauses that watch it.
    watches: Vec<Vec<u32>>,
    /// By variable: how much recent conflicts rested on it.
    activity: Vec<f64>,
    /// What the next conflict adds to an activity.
    bump: f64,
    /// By variable: whether it was true when it last had a value.
    phase: Vec<bool>,
    /// The free variables, in the order they are to be decided.
    order: Queue,
    /// The conflicts this search has met.
    conflicts: u64,
    /// The count of conflicts at which the search next starts over.
    restart_at: u64,

    // What working out one conflict needs.
    /// By variable: whether the conflict was found to rest on it.
    seen: Vec<bool>,
    /// The variables marked in `seen`.
    seen_list: Vec<u32>,
    /// The literals of earlier levels that the conflict rests on.
    learnt: Vec<Lit>,
}

impl Sat {
    /// Drop every clause and variable.
    pub(crate) fn reset(&mut self) {
        self.clauses.clear();
        self.count = 0;
        self.empty = false;
        self.steps = 0;
    }

    /// How much there is now.
    pub(crate) fn extent(&self) -> Extent {
        Extent {
            clauses: self.clauses.len(),
            literals: self.clauses.lits.len(),
            variables: self.count,
            empty: self.empty,
        }
    }

    /// Drop every clause and variable added since there was `extent`. What is
    /// left has not been searched.
    pub(crate) fn cut_back(&mut self, extent: Extent) {
        self.clauses.lits.truncate(extent.literals);
        self.clauses.starts.truncate(extent.clauses + 1);
        self.count = extent.variables;
        self.empty = extent.empty;
        self.steps = 0;
    }

    /// Every clause as it was added, where each begins, and how many
    /// variables there are: all that a search is made of.
    #[cfg(test)]
    pub(crate) fn added(&self) -> (&[Lit], &[u32], usize) {
        (&self.clauses.lits, &self.clauses.starts, self.count)
    }

    /// A new variable.
    pub(crate) fn fresh(&mut self) -> Lit {
        self.count += 1;
        self.count as Lit
    }

    /// Clauses looked at by the last `solve`.
    pub(crate) fn steps(&self) -> u64 {
        self.steps
    }

    /// Whether `literal` is true in the values the last `solve` found.
    pub(crate) fn is_true(&self, literal: Lit) -> bool {
        self.holds(literal) > 0
    }

    /// Add a clause. One with a literal and its negation is dropped.
    pub(crate) fn add(&mut self, clause: &[Lit]) {
        let lits = &mut self.clauses.lits;
        let begin = lits.len();
        for &literal in clause {
            if !lits[begin..].contains(&literal) {
                lits.push(literal);
            }
        }
        let made = &mut lits[begin..];
        if (1..made.len()).any(|at| made[..at].contains(&-made[at])) {
            lits.truncate(begin);
            return;
        }
        if made.is_empty() {
            self.empty = true;
        }
        // No two literals of one clause share a variable, so this order is the only one.
        made.sort_unstable_by_key(|literal| literal.abs());
        self.clauses.close();
    }

    /// Add a clause that is known to need no check: its literals are of
    /// different variables and already in the order of their numbers.
    #[inline]
    pub(crate) fn put(&mut self, clause: &[Lit]) {
        self.clauses.lits.extend_from_slice(clause);
        self.clauses.close();
    }

    /// Search for values that make every clause true, looking at `budget`
    /// clauses at most.
    pub(crate) fn solve(&mut self, budget: u64) -> Found {
        self.steps = 0;
        if self.empty {
            return Found::Nothing;
        }
        self.searched.clone_from(&self.clauses);
        self.forget_the_last_search();
        if !self.watch_every_clause() {
            return Found::Nothing;
        }
        self.order.refill(&self.activity, &self.value);
        loop {
            let conflict = self.propagate();
            if self.steps > budget {
                return Found::Spent;
            }
            if let Some(clause) = conflict {
                if self.marks.is_empty() {
                    // Nothing was decided, so there is nothing to take back.
                    return Found::Nothing;
                }
                self.learn_from(clause);
                continue;
            }
            self.restart_if_due();
            let Some(chosen) = self.order.take(&self.activity, &self.value) else {
                if self.value[1..].contains(&0) {
                    self.order.refill(&self.activity, &self.value);
                    continue;
                }
                return Found::Model;
            };
            self.decide(chosen);
        }
    }

    /// What `literal` is worth now: 1 true, -1 false, 0 not known yet.
    #[inline]
    fn holds(&self, literal: Lit) -> i8 {
        let state = self.value[variable(literal)];
        if literal > 0 { state } else { -state }
    }

    /// Make `literal` true, for the reason `why`: a clause, or `NO_CLAUSE`.
    #[inline]
    fn assign(&mut self, literal: Lit, why: u32) {
        let variable = variable(literal);
        self.value[variable] = if literal > 0 { 1 } else { -1 };
        self.level[variable] = self.marks.len() as u32;
        self.reason[variable] = why;
        self.trail.push(literal);
    }

    /// Take back every value given from `start` of the trail on. Each variable
    /// remembers what it was, and waits to be decided again.
    fn release(&mut self, start: usize) {
        for &literal in &self.trail[start..] {
            let variable = variable(literal);
            self.phase[variable] = literal > 0;
            self.value[variable] = 0;
            self.order.put(&self.activity, variable);
        }
        self.trail.truncate(start);
    }

    /// Before a search: nothing has a value, nothing is watched, and no
    /// conflict has been met.
    fn forget_the_last_search(&mut self) {
        let variables = self.count + 1;
        refill(&mut self.value, variables, 0);
        refill(&mut self.level, variables, 0);
        refill(&mut self.reason, variables, NO_CLAUSE);
        refill(&mut self.activity, variables, 0.0);
        refill(&mut self.phase, variables, false);
        refill(&mut self.seen, variables, false);
        self.trail.clear();
        self.marks.clear();
        self.head = 0;
        if self.watches.len() < 2 * variables {
            self.watches.resize_with(2 * variables, Vec::new);
        }
        for watching in &mut self.watches[..2 * variables] {
            watching.clear();
        }
        self.bump = 1.0;
        self.conflicts = 0;
        self.restart_at = FIRST_RESTART;
    }

    /// A clause of one literal makes it true, and any other is watched by its
    /// first two literals. Gives false when two clauses of one literal disagree.
    fn watch_every_clause(&mut self) -> bool {
        for number in 0..self.searched.len() {
            let (begin, end) = self.searched.bounds(number);
            if end - begin == 1 {
                let only = self.searched.lits[begin];
                match self.holds(only) {
                    0 => self.assign(only, number as u32),
                    state if state < 0 => return false,
                    _ => {}
                }
            } else {
                self.watches[slot(self.searched.lits[begin])].push(number as u32);
                self.watches[slot(self.searched.lits[begin + 1])].push(number as u32);
            }
        }
        true
    }

    /// Follow every value not followed yet to what it forces. Gives the clause
    /// that came out all false, when one did.
    fn propagate(&mut self) -> Option<u32> {
        while self.head < self.trail.len() {
            let falsified = -self.trail[self.head];
            self.head += 1;
            let conflict = self.visit_watchers(falsified);
            if conflict.is_some() {
                return conflict;
            }
        }
        None
    }

    /// `falsified` has become false: ask every clause that watches it what it
    /// does now. Each clause asked is one step.
    fn visit_watchers(&mut self, falsified: Lit) -> Option<u32> {
        let here = slot(falsified);
        // No watcher is added for a false literal, so this list is not touched meanwhile.
        let mut watching = std::mem::take(&mut self.watches[here]);
        let mut conflict = None;
        // The clauses read so far, and how many of them go on watching this literal.
        let (mut read, mut kept) = (0, 0);
        while read < watching.len() {
            let number = watching[read];
            read += 1;
            let outcome = self.rewatch(number, falsified);
            if matches!(outcome, Watch::Moved) {
                continue;
            }
            watching[kept] = number;
            kept += 1;
            match outcome {
                Watch::Forces(literal) => self.assign(literal, number),
                Watch::Conflict => {
                    // The clauses not read stay as they are.
                    watching.copy_within(read.., kept);
                    kept += watching.len() - read;
                    conflict = Some(number);
                    break;
                }
                Watch::Kept | Watch::Moved => {}
            }
        }
        self.steps += read as u64;
        watching.truncate(kept);
        self.watches[here] = watching;
        conflict
    }

    /// What clause `number` does now that `falsified`, which it watches, is false.
    #[inline]
    fn rewatch(&mut self, number: u32, falsified: Lit) -> Watch {
        let (begin, end) = self.searched.bounds(number as usize);
        // The two watched literals are the first two. The false one goes second.
        if self.searched.lits[begin] == falsified {
            self.searched.lits.swap(begin, begin + 1);
        }
        let first = self.searched.lits[begin];
        if self.holds(first) > 0 {
            return Watch::Kept;
        }
        for at in begin + 2..end {
            if self.holds(self.searched.lits[at]) >= 0 {
                self.searched.lits.swap(begin + 1, at);
                self.watches[slot(self.searched.lits[begin + 1])].push(number);
                return Watch::Moved;
            }
        }
        if self.holds(first) < 0 {
            Watch::Conflict
        } else {
            Watch::Forces(first)
        }
    }

    /// A clause came out all false. Learn the clause that would have kept the
    /// search from here, go back to where that clause forces a literal, and
    /// make the literal true.
    fn learn_from(&mut self, conflict: u32) {
        let pivot = self.resolve(conflict);
        self.count_the_conflict();
        let back = self
            .learnt
            .first()
            .map_or(0, |&literal| self.level[variable(literal)] as usize);
        while self.marks.len() > back {
            let start = self.marks.pop().expect("a level above `back` is open");
            self.release(start);
        }
        self.head = self.trail.len();
        // The clause learnt is the literal that must now hold, then the rest.
        let must = -pivot;
        let why = self.keep_the_learnt_clause(must);
        self.assign(must, why);
    }

    /// Resolve the conflict back to the first point every path to it passes
    /// through. Leaves in `learnt` the literals of earlier levels that the
    /// conflict rests on, the latest level first, and gives the one literal of
    /// this level that it rests on.
    fn resolve(&mut self, conflict: u32) -> Lit {
        self.learnt.clear();
        self.seen_list.clear();
        let here = self.marks.len() as u32;
        // Literals of this level that were met and are not resolved away yet.
        let mut open_here = 0_i64;
        let mut clause = conflict as usize;
        let mut at = self.trail.len();
        let mut pivot: Lit = 0;
        loop {
            let (begin, end) = self.searched.bounds(clause);
            for &literal in &self.searched.lits[begin..end] {
                let variable = variable(literal);
                if literal == pivot || self.seen[variable] || self.level[variable] == 0 {
                    continue;
                }
                self.seen[variable] = true;
                self.seen_list.push(variable as u32);
                if self.level[variable] == here {
                    open_here += 1;
                } else {
                    self.learnt.push(literal);
                }
            }
            // The latest literal on the trail that the conflict rests on.
            at -= 1;
            while !self.seen[variable(self.trail[at])] {
                at -= 1;
            }
            pivot = self.trail[at];
            open_here -= 1;
            if open_here == 0 {
                break;
            }
            clause = self.reason[variable(pivot)] as usize;
        }
        self.learnt.sort_unstable_by_key(|&literal| {
            (Reverse(self.level[variable(literal)]), variable(literal))
        });
        pivot
    }

    /// Every variable the conflict rested on matters more from now on, and the
    /// next conflict will count for more than this one.
    fn count_the_conflict(&mut self) {
        for &variable in &self.seen_list {
            let variable = variable as usize;
            self.activity[variable] += self.bump;
            self.seen[variable] = false;
            self.order.grew(&self.activity, variable);
        }
        self.bump *= GROWTH;
        if self.bump > TOO_MUCH {
            for amount in &mut self.activity {
                *amount *= SCALE_DOWN;
            }
            self.bump *= SCALE_DOWN;
            self.order.refill(&self.activity, &self.value);
        }
        self.conflicts += 1;
    }

    /// Keep the clause learnt, when it is more than the one literal `must`.
    /// Gives the reason `must` is true: the clause, or none.
    fn keep_the_learnt_clause(&mut self, must: Lit) -> u32 {
        let Some(&next) = self.learnt.first() else {
            return NO_CLAUSE;
        };
        self.searched.lits.push(must);
        self.searched.lits.extend_from_slice(&self.learnt);
        let number = self.searched.close();
        self.watches[slot(must)].push(number);
        self.watches[slot(next)].push(number);
        number
    }

    /// After enough conflicts, start over from the top with what was learnt.
    /// The wait grows each time.
    fn restart_if_due(&mut self) {
        if self.conflicts < self.restart_at || self.marks.is_empty() {
            return;
        }
        self.restart_at = self.conflicts + (self.restart_at * 3) / 2;
        self.release(self.marks[0]);
        self.marks.clear();
        self.head = self.trail.len();
    }

    /// Open a level and give `chosen` the value it last had, false at first.
    fn decide(&mut self, chosen: usize) {
        self.marks.push(self.trail.len());
        let literal = if self.phase[chosen] {
            chosen as Lit
        } else {
            -(chosen as Lit)
        };
        self.assign(literal, NO_CLAUSE);
    }
}

#[cfg(test)]
mod tests {
    use super::{Found, Sat};
    use crate::Lit;
    use crate::testing::Dice;

    fn sat_of(variables: usize, clauses: &[Vec<Lit>]) -> Sat {
        let mut sat = Sat::default();
        for _ in 0..variables {
            sat.fresh();
        }
        for clause in clauses {
            sat.add(clause);
        }
        sat
    }

    /// Whether some values make every clause true, found by trying them all.
    fn satisfiable(variables: usize, clauses: &[Vec<Lit>]) -> bool {
        let is_true = |values: u32, literal: Lit| {
            (values >> (literal.unsigned_abs() - 1) & 1 == 1) == (literal > 0)
        };
        (0..1_u32 << variables).any(|values| {
            clauses
                .iter()
                .all(|clause| clause.iter().any(|&literal| is_true(values, literal)))
        })
    }

    /// More pigeons than holes, each pigeon in a hole and no two in one: there
    /// are no such values, and a search has to work to find that out.
    fn pigeons(pigeons: usize, holes: usize) -> Vec<Vec<Lit>> {
        let sits = |pigeon: usize, hole: usize| (pigeon * holes + hole + 1) as Lit;
        let mut clauses: Vec<Vec<Lit>> = (0..pigeons)
            .map(|pigeon| (0..holes).map(|hole| sits(pigeon, hole)).collect())
            .collect();
        for hole in 0..holes {
            for one in 0..pigeons {
                for other in one + 1..pigeons {
                    clauses.push(vec![-sits(one, hole), -sits(other, hole)]);
                }
            }
        }
        clauses
    }

    #[test]
    fn the_search_agrees_with_trying_every_value() {
        let mut dice = Dice::new(7);
        let (mut with_values, mut without) = (0, 0);
        for case in 0..400 {
            let variables = 3 + dice.roll(8);
            let literal = |dice: &mut Dice| {
                let variable = 1 + dice.roll(variables) as Lit;
                if dice.roll(2) == 0 {
                    variable
                } else {
                    -variable
                }
            };
            let clauses: Vec<Vec<Lit>> = (0..dice.roll(6 * variables))
                .map(|_| (0..=dice.roll(3)).map(|_| literal(&mut dice)).collect())
                .collect();
            let mut sat = sat_of(variables, &clauses);
            match sat.solve(u64::MAX) {
                Found::Model => {
                    with_values += 1;
                    for clause in &clauses {
                        assert!(
                            clause.iter().any(|&literal| sat.is_true(literal)),
                            "case {case}: {clause:?} is false"
                        );
                    }
                }
                Found::Nothing => {
                    without += 1;
                    assert!(
                        !satisfiable(variables, &clauses),
                        "case {case}: there are values, and none was found"
                    );
                }
                Found::Spent => panic!("case {case}: a search with no limit ran out of budget"),
            }
        }
        assert!(
            with_values > 50 && without > 50,
            "{with_values} with values, {without} without: one kind is hardly tried"
        );
    }

    #[test]
    fn a_clause_that_says_nothing_is_dropped_and_an_empty_one_ends_it() {
        let mut sat = sat_of(2, &[vec![1, -1], vec![2, 2, 2]]);
        assert_eq!(
            sat.clauses.len(),
            1,
            "a literal with its negation is always true"
        );
        assert_eq!(sat.clauses.lits, [2], "a literal said twice is said once");
        assert_eq!(sat.solve(u64::MAX), Found::Model);
        assert!(sat.is_true(2));
        sat.add(&[]);
        assert_eq!(sat.solve(u64::MAX), Found::Nothing);
    }

    #[test]
    fn two_clauses_of_one_literal_that_disagree_need_no_search() {
        let mut sat = sat_of(1, &[vec![1], vec![-1]]);
        assert_eq!(sat.solve(u64::MAX), Found::Nothing);
        assert_eq!(sat.steps(), 0);
    }

    /// Long enough for the search to start over many times and to scale its
    /// activities down, and the count of steps is the same on every run.
    #[test]
    fn a_long_search_ends_the_same_way_each_time_and_stops_when_its_budget_is_spent() {
        let clauses = pigeons(8, 7);
        let mut sat = sat_of(56, &clauses);
        assert_eq!(sat.solve(u64::MAX), Found::Nothing);
        let steps = sat.steps();
        // What `solver/sat.py` counts for the same clauses: the two are twins.
        assert_eq!(steps, 4_646_756);
        assert!(
            sat.conflicts > 4720,
            "only {} conflicts: the activities were never scaled down",
            sat.conflicts
        );

        let mut again = sat_of(56, &clauses);
        assert_eq!(again.solve(u64::MAX), Found::Nothing);
        assert_eq!(again.steps(), steps);

        let mut short = sat_of(56, &clauses);
        assert_eq!(short.solve(steps / 2), Found::Spent);
        assert!(short.steps() > steps / 2 && short.steps() < steps);

        // A budget of exactly the steps needed is enough, and one less is not.
        assert_eq!(sat_of(56, &clauses).solve(steps), Found::Nothing);
        assert_eq!(sat_of(56, &clauses).solve(steps - 1), Found::Spent);
    }

    #[test]
    fn a_new_start_forgets_the_clauses() {
        let mut sat = sat_of(1, &[vec![1], vec![-1]]);
        sat.reset();
        assert_eq!(sat.fresh(), 1);
        sat.add(&[-1]);
        assert_eq!(sat.solve(u64::MAX), Found::Model);
        assert!(sat.is_true(-1));
    }

    #[test]
    fn a_search_leaves_the_clauses_as_they_were_added() {
        let mut sat = sat_of(30, &pigeons(6, 5));
        let added = sat.clauses.lits.clone();
        assert_eq!(sat.solve(u64::MAX), Found::Nothing);
        let steps = sat.steps();
        assert!(
            sat.searched.len() > sat.clauses.len(),
            "the search learnt nothing"
        );
        assert_ne!(
            sat.searched.lits[..added.len()],
            added[..],
            "the search moved no literal"
        );
        assert_eq!(sat.clauses.lits, added);
        // So the same search can be made again, and is the same search.
        assert_eq!(sat.solve(u64::MAX), Found::Nothing);
        assert_eq!(sat.steps(), steps);
    }

    #[test]
    fn what_was_added_after_an_extent_is_dropped_by_cutting_back() {
        // The second variable must be true.
        let mut sat = sat_of(2, &[vec![1, 2], vec![-1, 2]]);
        let extent = sat.extent();
        let before = (sat.clauses.lits.clone(), sat.clauses.starts.clone());

        // And with these it must be false as well.
        let third = sat.fresh();
        sat.add(&[-2, third]);
        sat.add(&[-third]);
        assert_eq!(sat.solve(u64::MAX), Found::Nothing);
        assert!(sat.steps() > 0);

        sat.cut_back(extent);
        assert_eq!(sat.extent(), extent);
        assert_eq!(
            (sat.clauses.lits.clone(), sat.clauses.starts.clone()),
            before
        );
        assert_eq!(sat.steps(), 0, "what is left has not been searched");
        assert_eq!(sat.solve(u64::MAX), Found::Model);
        assert!(sat.is_true(2));
        assert_eq!(
            sat.fresh(),
            third,
            "the variable dropped is the next one made"
        );

        // A clause that nothing makes true is dropped like any other.
        sat.add(&[]);
        assert_eq!(sat.solve(u64::MAX), Found::Nothing);
        sat.cut_back(extent);
        assert_eq!(sat.solve(u64::MAX), Found::Model);
    }
}
