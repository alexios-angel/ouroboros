//! Bit-blasting and clause search for `ouroboros.solver`, in Rust.
//!
//! This file repeats `src/ouroboros/solver/blast.py` and
//! `src/ouroboros/solver/sat.py`, and with them the cheap layers of `check` in
//! `solve.py` (its guesses and `known_bits`) and `evaluate` of `expr.py`. The
//! Python is the reference and the only place where the method is decided; this
//! is the same method, faster. A question gets the same clauses in the same
//! order, the same variable numbers, the same answer, the same values and the
//! same count of steps from both, and `tests/unit/test_native_solver.py` holds
//! the two to that. When one of those Python files changes, change this one to
//! match and build it again (`tools/build_native.py`); until then the stale
//! library is not loaded.
//!
//! Where the two are laid out differently, and why the result is the same:
//!
//! - Clauses lie back to back in one array, not each in a list of its own.
//! - The Python keeps variables waiting to be decided in a heap of
//!   (activity, variable) pairs that it never cleans: a pair is skipped when it
//!   is taken out, if the variable has a value or its activity has moved on.
//!   Every free variable always has one pair with its present activity, so what
//!   the Python decides is the free variable of greatest activity, the lowest
//!   number among equals. `Queue` gives that same variable: the few whose
//!   activity is above zero from a heap that holds each once, and the rest, which
//!   are equals, by going up the numbers.
//! - Memory is kept from one question to the next and cleared, not given back.
//! - An expression node is handed over once and kept (`Store`), and a question
//!   names its conditions by their places there. The Python walks its
//!   expressions anew for every question; the walk here is the same walk.
//! - The cheap layers work on words of 128 bits. A question with a wider value
//!   is refused, and the Python answers it.

use std::cmp::Reverse;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};
use std::sync::Mutex;

type Lit = i32;
type Bits = Vec<Lit>;

const NONE: u32 = u32::MAX;

const UNSAT: i32 = 0;
const SAT: i32 = 1;
const UNKNOWN: i32 = 2;
/// The question is one the Python must answer itself (it raises there, or is malformed).
const REFUSED: i32 = -1;
/// Something went wrong in here and what was kept is gone; the Python must hand its nodes over again.
const LOST: i32 = -2;
/// What the cheap layers give when single bits rule a question out. 1 to 4 are the guesses.
const BITS: i32 = 5;

// Operations, numbered as `ouroboros/solver/native.py` numbers them.
const CONST: u8 = 0;
const VAR: u8 = 1;
const NOT: u8 = 2;
const AND: u8 = 3;
const OR: u8 = 4;
const XOR: u8 = 5;
const ADD: u8 = 6;
const SUB: u8 = 7;
const MUL: u8 = 8;
const SHL: u8 = 9;
const LSHR: u8 = 10;
const ASHR: u8 = 11;
const UDIV: u8 = 12;
const UREM: u8 = 13;
const EQ: u8 = 14;
const ULT: u8 = 15;
const SLT: u8 = 16;
const ITE: u8 = 17;
const EXTRACT: u8 = 18;
const CONCAT: u8 = 19;
const ZEXT: u8 = 20;
const SEXT: u8 = 21;

#[inline(always)]
fn holds(value: &[i8], literal: Lit) -> i8 {
    if literal > 0 {
        value[literal as usize]
    } else {
        -value[(-literal) as usize]
    }
}

/// Where a literal's watchers are kept.
#[inline(always)]
fn slot(literal: Lit) -> usize {
    if literal > 0 {
        2 * literal as usize
    } else {
        2 * (-literal) as usize + 1
    }
}

/// The variables waiting to be decided: the one of greatest activity comes out
/// first, the lowest number among equals.
///
/// A variable's activity is zero until a conflict meets it, and most stay so.
/// Those are equals and come out by number, so no heap is kept for them: `next`
/// is at or below the lowest free one. A variable whose activity is above zero
/// comes before all of them and is in `heap`, at most once, whenever it is free.
#[derive(Default)]
struct Queue {
    heap: Vec<u32>,
    // Where each variable is in `heap`, or NONE.
    place: Vec<u32>,
    next: usize,
}

impl Queue {
    #[inline(always)]
    fn before(activity: &[f64], a: u32, b: u32) -> bool {
        let (x, y) = (activity[a as usize], activity[b as usize]);
        x > y || (x == y && a < b)
    }

    fn up(&mut self, activity: &[f64], mut at: usize) {
        let moving = self.heap[at];
        while at > 0 {
            let parent = (at - 1) / 2;
            if !Queue::before(activity, moving, self.heap[parent]) {
                break;
            }
            self.heap[at] = self.heap[parent];
            self.place[self.heap[at] as usize] = at as u32;
            at = parent;
        }
        self.heap[at] = moving;
        self.place[moving as usize] = at as u32;
    }

    fn down(&mut self, activity: &[f64], mut at: usize) {
        let moving = self.heap[at];
        let size = self.heap.len();
        loop {
            let mut child = 2 * at + 1;
            if child >= size {
                break;
            }
            if child + 1 < size && Queue::before(activity, self.heap[child + 1], self.heap[child]) {
                child += 1;
            }
            if !Queue::before(activity, self.heap[child], moving) {
                break;
            }
            self.heap[at] = self.heap[child];
            self.place[self.heap[at] as usize] = at as u32;
            at = child;
        }
        self.heap[at] = moving;
        self.place[moving as usize] = at as u32;
    }

    /// Start again from the free variables alone, as the Python rebuilds its heap.
    fn refill(&mut self, activity: &[f64], value: &[i8]) {
        self.heap.clear();
        self.place.clear();
        self.place.resize(value.len(), NONE);
        self.next = 1;
        for variable in 1..value.len() {
            if value[variable] == 0 && activity[variable] > 0.0 {
                self.place[variable] = self.heap.len() as u32;
                self.heap.push(variable as u32);
            }
        }
        for at in (0..self.heap.len() / 2).rev() {
            self.down(activity, at);
        }
    }

    /// `variable` is free again.
    #[inline(always)]
    fn put(&mut self, activity: &[f64], variable: usize) {
        if activity[variable] > 0.0 {
            if self.place[variable] == NONE {
                self.heap.push(variable as u32);
                self.up(activity, self.heap.len() - 1);
            }
        } else if variable < self.next {
            self.next = variable;
        }
    }

    /// The activity of `variable` grew. It has a value then, so if it is not in
    /// the heap it is put there when it is free again.
    #[inline(always)]
    fn grew(&mut self, activity: &[f64], variable: usize) {
        if self.place[variable] != NONE {
            self.up(activity, self.place[variable] as usize);
        }
    }

    /// The free variable to decide next, or none when the queue has run out.
    fn take(&mut self, activity: &[f64], value: &[i8]) -> Option<usize> {
        while let Some(&top) = self.heap.first() {
            let last = self.heap.pop()?;
            self.place[top as usize] = NONE;
            if !self.heap.is_empty() {
                self.heap[0] = last;
                self.down(activity, 0);
            }
            if value[top as usize] == 0 {
                return Some(top as usize);
            }
        }
        while self.next < value.len() {
            if value[self.next] == 0 && activity[self.next] == 0.0 {
                return Some(self.next);
            }
            self.next += 1;
        }
        None
    }
}

#[derive(PartialEq)]
enum Found {
    Nothing,
    Model,
    Spent,
}

#[derive(Default)]
struct Sat {
    // Clause n is lits[starts[n]..starts[n + 1]].
    lits: Vec<Lit>,
    starts: Vec<u32>,
    count: usize,
    empty: bool,
    steps: u64,
    // What a search works with. After `solve` gives `Model`, `value` holds it.
    value: Vec<i8>, // 1 true, -1 false, 0 free
    level: Vec<u32>,
    reason: Vec<u32>,
    trail: Vec<Lit>,
    marks: Vec<usize>, // where each decision level starts on the trail
    watches: Vec<Vec<u32>>,
    activity: Vec<f64>,
    phase: Vec<bool>,
    seen: Vec<bool>,
    seen_list: Vec<u32>,
    learnt: Vec<Lit>,
    order: Queue,
}

impl Sat {
    fn reset(&mut self) {
        self.lits.clear();
        self.starts.clear();
        self.starts.push(0);
        self.count = 0;
        self.empty = false;
        self.steps = 0;
    }

    fn fresh(&mut self) -> Lit {
        self.count += 1;
        self.count as Lit
    }

    /// Add a clause. One with a literal and its negation is dropped.
    fn add(&mut self, clause: &[Lit]) {
        let begin = self.lits.len();
        for &literal in clause {
            if !self.lits[begin..].contains(&literal) {
                self.lits.push(literal);
            }
        }
        let made = &mut self.lits[begin..];
        for at in 1..made.len() {
            if made[..at].contains(&-made[at]) {
                self.lits.truncate(begin);
                return;
            }
        }
        if made.is_empty() {
            self.empty = true;
        }
        // No two literals of one clause share a variable, so this order is the only one.
        made.sort_unstable_by_key(|literal| literal.abs());
        self.starts.push(self.lits.len() as u32);
    }

    /// Add a clause that is known to need no check: its literals are of different
    /// variables and already in the order of their numbers.
    #[inline(always)]
    fn put(&mut self, clause: &[Lit]) {
        self.lits.extend_from_slice(clause);
        self.starts.push(self.lits.len() as u32);
    }

    fn solve(&mut self, budget: u64) -> Found {
        self.steps = 0;
        if self.empty {
            return Found::Nothing;
        }
        let count = self.count;
        let Sat {
            lits,
            starts,
            steps: taken,
            value,
            level,
            reason,
            trail,
            marks,
            watches,
            activity,
            phase,
            seen,
            seen_list,
            learnt,
            order,
            ..
        } = self;
        value.clear();
        value.resize(count + 1, 0);
        level.clear();
        level.resize(count + 1, 0);
        reason.clear();
        reason.resize(count + 1, NONE);
        trail.clear();
        marks.clear();
        if watches.len() < 2 * count + 2 {
            watches.resize_with(2 * count + 2, Vec::new);
        }
        for watching in watches[..2 * count + 2].iter_mut() {
            watching.clear();
        }

        macro_rules! assign {
            ($literal:expr, $why:expr) => {{
                let literal: Lit = $literal;
                let variable = literal.unsigned_abs() as usize;
                value[variable] = if literal > 0 { 1 } else { -1 };
                level[variable] = marks.len() as u32;
                reason[variable] = $why;
                trail.push(literal);
            }};
        }
        macro_rules! release {
            ($start:expr) => {{
                let start: usize = $start;
                for &literal in &trail[start..] {
                    let variable = literal.unsigned_abs() as usize;
                    phase[variable] = literal > 0;
                    value[variable] = 0;
                    order.put(activity, variable);
                }
                trail.truncate(start);
            }};
        }

        for index in 0..starts.len() - 1 {
            let (begin, end) = (starts[index] as usize, starts[index + 1] as usize);
            if end - begin == 1 {
                let only = lits[begin];
                let state = holds(value, only);
                if state < 0 {
                    return Found::Nothing;
                }
                if state == 0 {
                    assign!(only, index as u32);
                }
            } else {
                watches[slot(lits[begin])].push(index as u32);
                watches[slot(lits[begin + 1])].push(index as u32);
            }
        }
        let mut head = 0usize;
        let mut steps = 0u64;
        activity.clear();
        activity.resize(count + 1, 0.0);
        let mut bump = 1.0f64;
        phase.clear();
        phase.resize(count + 1, false);
        seen.clear();
        seen.resize(count + 1, false);
        order.refill(activity, value);
        let mut conflicts = 0u64;
        let mut restart_at = 100u64;
        loop {
            let mut conflict = NONE;
            while head < trail.len() && conflict == NONE {
                let falsified = -trail[head];
                head += 1;
                let here = slot(falsified);
                // No watcher is added for a false literal, so this list is not touched meanwhile.
                let mut watching = std::mem::take(&mut watches[here]);
                let total = watching.len();
                let (mut read, mut kept) = (0usize, 0usize);
                while read < total {
                    let number = watching[read];
                    read += 1;
                    steps += 1;
                    let begin = starts[number as usize] as usize;
                    let end = starts[number as usize + 1] as usize;
                    if lits[begin] == falsified {
                        lits.swap(begin, begin + 1);
                    }
                    let first = lits[begin];
                    if holds(value, first) > 0 {
                        watching[kept] = number;
                        kept += 1;
                        continue;
                    }
                    let mut moved = false;
                    for at in begin + 2..end {
                        if holds(value, lits[at]) >= 0 {
                            lits.swap(begin + 1, at);
                            watches[slot(lits[begin + 1])].push(number);
                            moved = true;
                            break;
                        }
                    }
                    if moved {
                        continue;
                    }
                    watching[kept] = number;
                    kept += 1;
                    if holds(value, first) < 0 {
                        conflict = number;
                        watching.copy_within(read..total, kept);
                        kept += total - read;
                        break;
                    }
                    assign!(first, number);
                }
                watching.truncate(kept);
                watches[here] = watching;
            }
            *taken = steps;
            if steps > budget {
                return Found::Spent;
            }
            if conflict != NONE {
                if marks.is_empty() {
                    return Found::Nothing;
                }
                // Resolve back to the first point every path to the conflict passes through.
                learnt.clear();
                seen_list.clear();
                let mut open_here = 0i64;
                let mut clause = conflict as usize;
                let mut at = trail.len() - 1;
                let mut pivot: Lit = 0;
                let here = marks.len() as u32;
                loop {
                    for &literal in &lits[starts[clause] as usize..starts[clause + 1] as usize] {
                        let variable = literal.unsigned_abs() as usize;
                        if literal == pivot || seen[variable] || level[variable] == 0 {
                            continue;
                        }
                        seen[variable] = true;
                        seen_list.push(variable as u32);
                        if level[variable] == here {
                            open_here += 1;
                        } else {
                            learnt.push(literal);
                        }
                    }
                    while !seen[trail[at].unsigned_abs() as usize] {
                        at -= 1;
                    }
                    pivot = trail[at];
                    at = at.wrapping_sub(1);
                    open_here -= 1;
                    if open_here == 0 {
                        break;
                    }
                    clause = reason[pivot.unsigned_abs() as usize] as usize;
                }
                learnt.sort_unstable_by_key(|literal| {
                    let variable = literal.unsigned_abs();
                    (Reverse(level[variable as usize]), variable)
                });
                for &variable in seen_list.iter() {
                    let variable = variable as usize;
                    activity[variable] += bump;
                    seen[variable] = false;
                    order.grew(activity, variable);
                }
                bump *= 1.05;
                if bump > 1e100 {
                    for amount in activity.iter_mut() {
                        *amount *= 1e-100;
                    }
                    bump *= 1e-100;
                    order.refill(activity, value);
                }
                conflicts += 1;
                let back = match learnt.first() {
                    Some(literal) => level[literal.unsigned_abs() as usize] as usize,
                    None => 0,
                };
                while marks.len() > back {
                    let start = marks.pop().unwrap();
                    release!(start);
                }
                head = trail.len();
                // The clause learnt is the literal that must now hold, then the rest.
                let must = -pivot;
                let mut why = NONE;
                if !learnt.is_empty() {
                    why = (starts.len() - 1) as u32;
                    lits.push(must);
                    lits.extend_from_slice(learnt);
                    starts.push(lits.len() as u32);
                    watches[slot(must)].push(why);
                    watches[slot(learnt[0])].push(why);
                }
                assign!(must, why);
                continue;
            }
            if conflicts >= restart_at && !marks.is_empty() {
                // Start over from the top with what was learnt; the wait grows each time.
                restart_at = conflicts + (restart_at * 3) / 2;
                release!(marks[0]);
                marks.clear();
                head = trail.len();
            }
            let Some(chosen) = order.take(activity, value) else {
                if value[1..].iter().any(|&state| state == 0) {
                    order.refill(activity, value);
                    continue;
                }
                return Found::Model;
            };
            marks.push(trail.len());
            let literal = if phase[chosen] { chosen as Lit } else { -(chosen as Lit) };
            assign!(literal, NONE);
        }
    }
}

/// A hash for a pair of literals packed into one word: gates are looked up for every bit.
#[derive(Default)]
struct PairHash(u64);

impl Hasher for PairHash {
    fn finish(&self) -> u64 {
        self.0
    }

    fn write(&mut self, bytes: &[u8]) {
        for &byte in bytes {
            self.write_u64(byte as u64);
        }
    }

    fn write_u64(&mut self, word: u64) {
        let mixed = (self.0 ^ word).wrapping_mul(0x9E37_79B9_7F4A_7C15);
        self.0 = mixed ^ (mixed >> 29);
    }
}

type Gates = HashMap<u64, Lit, BuildHasherDefault<PairHash>>;

#[inline(always)]
fn pair(low: Lit, high: Lit) -> u64 {
    ((low as u32 as u64) << 32) | high as u32 as u64
}

/// Builds the clauses of expressions in a `Sat`. Bit 0 of a list is the lowest.
#[derive(Default)]
struct Blaster {
    sat: Sat,
    truth: Lit,
    ands: Gates,
    xors: Gates,
    // A quotient and its remainder are one division, built once.
    divisions: HashMap<(u32, u32), (Bits, Bits)>,
}

/// A step of the Python that raises there; the question goes back to it.
struct Refused;

impl Blaster {
    fn reset(&mut self) {
        self.sat.reset();
        self.truth = self.sat.fresh();
        let truth = self.truth;
        self.sat.add(&[truth]);
        self.ands.clear();
        self.xors.clear();
        self.divisions.clear();
    }

    // Gates

    fn and2(&mut self, a: Lit, b: Lit) -> Lit {
        let t = self.truth;
        if a == -t || b == -t || a == -b {
            return -t;
        }
        if a == t || a == b {
            return b;
        }
        if b == t {
            return a;
        }
        let key = pair(a.min(b), a.max(b));
        if let Some(&out) = self.ands.get(&key) {
            return out;
        }
        // Neither is the constant and they are of different variables, and `out`
        // is new, so it is the last of each clause.
        let out = self.sat.fresh();
        self.ands.insert(key, out);
        self.sat.put(&[a, -out]);
        self.sat.put(&[b, -out]);
        if a.abs() < b.abs() {
            self.sat.put(&[-a, -b, out]);
        } else {
            self.sat.put(&[-b, -a, out]);
        }
        out
    }

    fn or2(&mut self, a: Lit, b: Lit) -> Lit {
        -self.and2(-a, -b)
    }

    fn xor2(&mut self, a: Lit, b: Lit) -> Lit {
        let t = self.truth;
        if a == t {
            return -b;
        }
        if a == -t {
            return b;
        }
        if b == t {
            return -a;
        }
        if b == -t {
            return a;
        }
        if a == b {
            return -t;
        }
        if a == -b {
            return t;
        }
        // One gate serves a pair whatever the signs: the sign moves to the output.
        let flip = (a < 0) != (b < 0);
        let (x, y) = (a.abs(), b.abs());
        let key = pair(x.min(y), x.max(y));
        let out = match self.xors.get(&key) {
            Some(&out) => out,
            None => {
                let out = self.sat.fresh();
                self.xors.insert(key, out);
                let (low, high) = (x.min(y), x.max(y));
                self.sat.put(&[low, high, -out]);
                self.sat.put(&[-low, -high, -out]);
                if x < y {
                    self.sat.put(&[-low, high, out]);
                    self.sat.put(&[low, -high, out]);
                } else {
                    self.sat.put(&[low, -high, out]);
                    self.sat.put(&[-low, high, out]);
                }
                out
            }
        };
        if flip {
            -out
        } else {
            out
        }
    }

    fn mux(&mut self, test: Lit, then: Lit, other: Lit) -> Lit {
        if then == other {
            return then;
        }
        let left = self.and2(test, then);
        let right = self.and2(-test, other);
        self.or2(left, right)
    }

    fn any_of(&mut self, bits: &[Lit]) -> Lit {
        let mut found = -self.truth;
        for &bit in bits {
            found = self.or2(found, bit);
        }
        found
    }

    // Words

    fn number(&self, value: u64, width: usize) -> Bits {
        (0..width)
            .map(|at| if at < 64 && value >> at & 1 == 1 { self.truth } else { -self.truth })
            .collect()
    }

    /// The sum of two words and a carry in, and the carry out.
    fn add(&mut self, a: &[Lit], b: &[Lit], mut carry: Lit) -> Result<(Bits, Lit), Refused> {
        if a.len() != b.len() {
            return Err(Refused);
        }
        let mut out = Vec::with_capacity(a.len());
        for (&x, &y) in a.iter().zip(b) {
            let both = self.xor2(x, y);
            out.push(self.xor2(both, carry));
            let left = self.and2(x, y);
            let right = self.and2(both, carry);
            carry = self.or2(left, right);
        }
        Ok((out, carry))
    }

    /// Whether a is below b, unsigned: subtracting b from a borrows.
    fn less(&mut self, a: &[Lit], b: &[Lit]) -> Result<Lit, Refused> {
        let flipped: Bits = b.iter().map(|&bit| -bit).collect();
        let (_, carry) = self.add(a, &flipped, self.truth)?;
        Ok(-carry)
    }

    fn mul(&mut self, a: &[Lit], b: &[Lit]) -> Result<Bits, Refused> {
        // One order for both ways round, so a product and its mirror are the same gates.
        let (a, b) = if b < a { (b, a) } else { (a, b) };
        let width = a.len();
        if b.len() > width {
            return Err(Refused);
        }
        let mut total = self.number(0, width);
        for (at, &bit) in b.iter().enumerate() {
            let mut row = self.number(0, at);
            for &x in &a[..width - at] {
                row.push(self.and2(x, bit));
            }
            total = self.add(&total, &row, -self.truth)?.0;
        }
        Ok(total)
    }

    /// A barrel shifter: one stage per bit of the amount, and zero or sign past the width.
    fn shift(&mut self, a: &[Lit], by: &[Lit], op: u8) -> Result<Bits, Refused> {
        let width = a.len();
        if width == 0 {
            return Err(Refused);
        }
        let fill = if op == ASHR { a[width - 1] } else { -self.truth };
        let mut out: Bits = a.to_vec();
        let stages = std::cmp::max(1, (usize::BITS - (width - 1).leading_zeros()) as usize);
        for stage in 0..std::cmp::min(stages, by.len()) {
            let step = 1usize << stage;
            let mut moved: Bits = Vec::with_capacity(width);
            if op == SHL {
                moved.resize(std::cmp::min(step, width), -self.truth);
                moved.extend_from_slice(&out[..width.saturating_sub(step)]);
            } else {
                moved.extend_from_slice(&out[std::cmp::min(step, width)..]);
                moved.resize(moved.len() + std::cmp::min(step, width), fill);
            }
            let mut next = Vec::with_capacity(width);
            for (&m, &o) in moved.iter().zip(&out) {
                next.push(self.mux(by[stage], m, o));
            }
            out = next;
        }
        // An amount of the width or more leaves only the fill.
        let mut over = self.any_of(&by[std::cmp::min(stages, by.len())..]);
        if (1usize << stages) > width {
            let low = &by[..std::cmp::min(stages, by.len())];
            let limit = self.number(width as u64, stages);
            let below = self.less(low, &limit)?;
            over = self.or2(over, -below);
        }
        let mut shifted = Vec::with_capacity(width);
        for &bit in &out {
            shifted.push(self.mux(over, fill, bit));
        }
        Ok(shifted)
    }

    /// Quotient and remainder, fixed by: a = q * b + r with r below b, when b is not zero.
    fn divide(&mut self, a: &[Lit], b: &[Lit]) -> Result<(Bits, Bits), Refused> {
        let width = a.len();
        let q: Bits = (0..width).map(|_| self.sat.fresh()).collect();
        let r: Bits = (0..width).map(|_| self.sat.fresh()).collect();
        let zero = -self.any_of(b);
        let pad = self.number(0, width);
        let padded = |word: &[Lit]| -> Bits { word.iter().chain(&pad).copied().collect() };
        let product = self.mul(&padded(&q), &padded(b))?;
        let (total, _) = self.add(&product, &padded(&r), -self.truth)?;
        let wanted = padded(a);
        if total.len() != wanted.len() {
            return Err(Refused);
        }
        for (&got, &want) in total.iter().zip(&wanted) {
            let differs = self.xor2(got, want);
            self.sat.add(&[zero, -differs]);
        }
        let below = self.less(&r, b)?;
        self.sat.add(&[zero, below]);
        // By zero: the quotient is all ones and the remainder is the dividend.
        for &bit in &q {
            self.sat.add(&[-zero, bit]);
        }
        for (&kept, &bit) in r.iter().zip(a) {
            let differs = self.xor2(kept, bit);
            self.sat.add(&[-zero, -differs]);
        }
        Ok((q, r))
    }
}

/// One expression node, as `build` reads it.
struct Node<'a> {
    op: u8,
    width: usize,
    args: &'a [i32],
    value: i64,
}

fn build(
    blaster: &mut Blaster,
    node: &Node,
    done: &[Bits],
    consts: &[u8],
) -> Result<Bits, Refused> {
    let arg = |at: usize| -> Result<&Bits, Refused> {
        let index = node.args[at];
        if index < 0 || index as usize >= done.len() {
            return Err(Refused);
        }
        Ok(&done[index as usize])
    };
    let width = node.width;
    let t = blaster.truth;
    let out: Bits = match node.op {
        CONST => {
            let start = node.value as usize;
            let bytes = consts.get(start..start + (width + 7) / 8).ok_or(Refused)?;
            (0..width).map(|at| if bytes[at / 8] >> (at % 8) & 1 == 1 { t } else { -t }).collect()
        }
        VAR => (0..width).map(|_| blaster.sat.fresh()).collect(),
        NOT => arg(0)?.iter().map(|&bit| -bit).collect(),
        AND | OR | XOR => {
            let (a, b) = (arg(0)?, arg(1)?);
            if a.len() != b.len() {
                return Err(Refused);
            }
            let mut out = Vec::with_capacity(a.len());
            for (&x, &y) in a.iter().zip(b) {
                out.push(match node.op {
                    AND => blaster.and2(x, y),
                    OR => blaster.or2(x, y),
                    _ => blaster.xor2(x, y),
                });
            }
            out
        }
        ADD => blaster.add(arg(0)?, arg(1)?, -t)?.0,
        SUB => {
            let flipped: Bits = arg(1)?.iter().map(|&bit| -bit).collect();
            blaster.add(arg(0)?, &flipped, t)?.0
        }
        MUL => blaster.mul(arg(0)?, arg(1)?)?,
        SHL | LSHR | ASHR => blaster.shift(arg(0)?, arg(1)?, node.op)?,
        UDIV | UREM => {
            let pair = (node.args[0] as u32, node.args[1] as u32);
            if !blaster.divisions.contains_key(&pair) {
                let made = blaster.divide(arg(0)?, arg(1)?)?;
                blaster.divisions.insert(pair, made);
            }
            let (q, r) = &blaster.divisions[&pair];
            if node.op == UREM {
                r.clone()
            } else {
                q.clone()
            }
        }
        EQ => {
            let (a, b) = (arg(0)?, arg(1)?);
            if a.len() != b.len() {
                return Err(Refused);
            }
            let mut differ = Vec::with_capacity(a.len());
            for (&x, &y) in a.iter().zip(b) {
                differ.push(blaster.xor2(x, y));
            }
            vec![-blaster.any_of(&differ)]
        }
        ULT => vec![blaster.less(arg(0)?, arg(1)?)?],
        SLT => {
            // Signed order is unsigned order with the top bits flipped.
            let (mut a, mut b) = (arg(0)?.clone(), arg(1)?.clone());
            let (top_a, top_b) = (a.len().wrapping_sub(1), b.len().wrapping_sub(1));
            *a.get_mut(top_a).ok_or(Refused)? *= -1;
            *b.get_mut(top_b).ok_or(Refused)? *= -1;
            vec![blaster.less(&a, &b)?]
        }
        ITE => {
            let test = *arg(0)?.first().ok_or(Refused)?;
            let (a, b) = (arg(1)?, arg(2)?);
            if a.len() != b.len() {
                return Err(Refused);
            }
            let mut out = Vec::with_capacity(a.len());
            for (&x, &y) in a.iter().zip(b) {
                out.push(blaster.mux(test, x, y));
            }
            out
        }
        EXTRACT => {
            let (from, low) = (arg(0)?, node.value as usize);
            let stop = std::cmp::min(low.saturating_add(width), from.len());
            from.get(low..stop).ok_or(Refused)?.to_vec()
        }
        CONCAT => arg(1)?.iter().chain(arg(0)?).copied().collect(),
        ZEXT => {
            let mut out = arg(0)?.clone();
            let more = width.checked_sub(out.len()).ok_or(Refused)?;
            out.resize(out.len() + more, -t);
            out
        }
        SEXT => {
            let mut out = arg(0)?.clone();
            let top = *out.last().ok_or(Refused)?;
            let more = width.checked_sub(out.len()).ok_or(Refused)?;
            out.resize(out.len() + more, top);
            out
        }
        _ => return Err(Refused),
    };
    if out.len() != width {
        return Err(Refused);
    }
    Ok(out)
}

/// Every expression node the Python has handed over, kept from one question to
/// the next. A node is known by its place here, and its operands lie before it.
#[derive(Default)]
struct Store {
    ops: Vec<u8>,
    widths: Vec<u32>,
    // Three places a node; -1 where it has no operand.
    args: Vec<[i32; 3]>,
    // A constant's place in `consts`, a slice's low bit.
    values: Vec<i64>,
    consts: Vec<u8>,
}

/// How many operands an operation takes, when it is one this file knows.
fn takes(op: u8) -> Option<usize> {
    match op {
        CONST | VAR => Some(0),
        NOT | EXTRACT | ZEXT | SEXT => Some(1),
        ITE => Some(3),
        _ if op <= SEXT => Some(2),
        _ => None,
    }
}

impl Store {
    fn len(&self) -> usize {
        self.ops.len()
    }

    /// Take in nodes that are to lie from `base` on. One malformed node, and none is taken.
    fn extend(
        &mut self,
        base: usize,
        ops: &[u8],
        widths: &[u32],
        args: &[i32],
        values: &[i64],
        consts: &[u8],
    ) -> Result<(), Refused> {
        if base != self.len() {
            return Err(Refused);
        }
        for (at, &op) in ops.iter().enumerate() {
            let used = takes(op).ok_or(Refused)?;
            for place in 0..3 {
                let arg = args[3 * at + place];
                let fine = if place < used { arg >= 0 && (arg as usize) < base + at } else { arg == -1 };
                if !fine {
                    return Err(Refused);
                }
            }
            let width = widths[at] as usize;
            let value = values[at];
            let fine = match op {
                CONST => value >= 0 && (value as usize).saturating_add((width + 7) / 8) <= consts.len(),
                EXTRACT => value >= 0,
                _ => true,
            };
            if width == 0 || !fine {
                return Err(Refused);
            }
        }
        let moved = self.consts.len() as i64;
        for (at, &op) in ops.iter().enumerate() {
            self.ops.push(op);
            self.widths.push(widths[at]);
            self.args.push([args[3 * at], args[3 * at + 1], args[3 * at + 2]]);
            self.values.push(if op == CONST { values[at] + moved } else { values[at] });
        }
        self.consts.extend_from_slice(consts);
        Ok(())
    }

    fn width(&self, at: usize) -> usize {
        self.widths[at] as usize
    }

    /// A constant of 128 bits at most, as a number.
    fn constant(&self, at: usize) -> u128 {
        let start = self.values[at] as usize;
        let mut bytes = [0u8; 16];
        let size = (self.width(at) + 7) / 8;
        bytes[..size].copy_from_slice(&self.consts[start..start + size]);
        u128::from_le_bytes(bytes)
    }
}

/// The widest value the cheap layers work on. A question with a wider one goes to the Python.
const WORD: usize = 128;

fn mask(width: usize) -> u128 {
    if width >= WORD {
        u128::MAX
    } else {
        (1u128 << width) - 1
    }
}

/// A value of `width` bits read as a signed number.
fn signed(value: u128, width: usize) -> i128 {
    let spare = (WORD - width) as u32;
    ((value << spare) as i128) >> spare
}

/// What `FOLD` in `expr.py` computes for a two-operand operation on values of `width` bits.
fn fold(op: u8, a: u128, b: u128, width: usize) -> u128 {
    match op {
        ADD => a.wrapping_add(b),
        SUB => a.wrapping_sub(b),
        MUL => a.wrapping_mul(b),
        AND => a & b,
        OR => a | b,
        XOR => a ^ b,
        SHL => {
            if b < width as u128 {
                a << b as u32
            } else {
                0
            }
        }
        LSHR => {
            if b < width as u128 {
                a >> b as u32
            } else {
                0
            }
        }
        ASHR => {
            let by = std::cmp::min(b, width as u128) as u32;
            let from = signed(a, width);
            let moved = if by >= WORD as u32 { from >> (WORD as u32 - 1) } else { from >> by };
            moved as u128 & mask(width)
        }
        UDIV => {
            if b == 0 {
                mask(width)
            } else {
                a / b
            }
        }
        UREM => {
            if b == 0 {
                a
            } else {
                a % b
            }
        }
        EQ => (a == b) as u128,
        ULT => (a < b) as u128,
        _ => (signed(a, width) < signed(b, width)) as u128,
    }
}

/// What an unknown is worth while the conditions are weighed.
enum Given<'a> {
    /// The four guesses of `solve.py`, in its order.
    Zero,
    Full,
    One,
    Place,
    /// The values handed over, one for each named unknown.
    Told(&'a [u128]),
}

/// The conditions now asked about, and what is kept between questions to work them out.
#[derive(Default)]
struct Work {
    blaster: Blaster,
    // The question laid out: its conditions, its named unknowns, every node under
    // the conditions in the order `Blaster.bits` builds them, and where in that
    // order each condition is complete.
    laid: bool,
    roots: Vec<u32>,
    named: Vec<u32>,
    order: Vec<u32>,
    ends: Vec<u32>,
    wide: bool,
    // By node: the walk that last met it, the question that last named it and its
    // place among that question's unknowns, and what it was built into or is worth.
    met: Vec<u32>,
    walk: u32,
    asked: Vec<u32>,
    place: Vec<u32>,
    question: u32,
    bits: Vec<Bits>,
    worth: Vec<u128>,
    known: Vec<(u128, u128)>,
    stack: Vec<(u32, bool)>,
}

#[derive(Default)]
struct State {
    store: Store,
    work: Work,
}

impl State {
    /// Lay out the question: `roots` are the conditions and `named` the unknowns under them.
    fn lay_out(&mut self, roots: &[u32], named: &[u32]) -> Result<(), Refused> {
        let (store, work) = (&self.store, &mut self.work);
        if work.laid && work.roots == roots && work.named == named {
            return Ok(());
        }
        work.laid = false;
        let count = store.len();
        if roots.iter().any(|&root| root as usize >= count) {
            return Err(Refused);
        }
        if named.iter().any(|&at| at as usize >= count || store.ops[at as usize] != VAR) {
            return Err(Refused);
        }
        if work.met.len() < count {
            work.met.resize(count, 0);
            work.asked.resize(count, 0);
            work.place.resize(count, 0);
            work.bits.resize(count, Bits::new());
            work.worth.resize(count, 0);
            work.known.resize(count, (0, 0));
        }
        if work.walk == u32::MAX || work.question == u32::MAX {
            work.met.fill(0);
            work.asked.fill(0);
            work.walk = 0;
            work.question = 0;
        }
        work.walk += 1;
        work.question += 1;
        for (place, &at) in named.iter().enumerate() {
            work.asked[at as usize] = work.question;
            work.place[at as usize] = place as u32;
        }
        work.order.clear();
        work.ends.clear();
        work.wide = false;
        work.stack.clear();
        for &root in roots {
            // The order of `post_order` in `expr.py`: a node after its operands, the last operand first.
            work.stack.push((root, false));
            while let Some((at, entered)) = work.stack.pop() {
                let node = at as usize;
                if !entered {
                    if work.met[node] != work.walk {
                        work.met[node] = work.walk;
                        work.stack.push((at, true));
                        for &arg in &store.args[node] {
                            if arg >= 0 {
                                work.stack.push((arg as u32, false));
                            }
                        }
                    }
                    continue;
                }
                // An unknown the Python did not name has a twin of the same name: its question.
                if store.ops[node] == VAR && work.asked[node] != work.question {
                    return Err(Refused);
                }
                work.wide |= store.width(node) > WORD;
                work.order.push(at);
            }
            work.ends.push(work.order.len() as u32);
        }
        work.roots.clear();
        work.roots.extend_from_slice(roots);
        work.named.clear();
        work.named.extend_from_slice(named);
        work.laid = true;
        Ok(())
    }

    /// Whether every condition is one when the unknowns are worth what `given` says.
    /// This is `evaluate` of `expr.py` over the nodes of the question.
    fn weigh(&mut self, given: &Given) -> bool {
        let (store, work) = (&self.store, &mut self.work);
        let mut from = 0usize;
        for (index, &end) in work.ends.iter().enumerate() {
            for &at in &work.order[from..end as usize] {
                let node = at as usize;
                let width = store.width(node);
                let args = &store.args[node];
                let got = |which: usize| work.worth[args[which] as usize];
                let first = |which: usize| store.width(args[which] as usize);
                let value = match store.ops[node] {
                    CONST => store.constant(node),
                    VAR => match given {
                        Given::Zero => 0,
                        Given::Full => u128::MAX,
                        Given::One => 1,
                        Given::Place => work.place[node] as u128 + 2,
                        Given::Told(values) => values[work.place[node] as usize],
                    },
                    NOT => !got(0),
                    ITE => {
                        if got(0) != 0 {
                            got(1)
                        } else {
                            got(2)
                        }
                    }
                    EXTRACT => {
                        let low = store.values[node] as u64;
                        if low >= WORD as u64 {
                            0
                        } else {
                            got(0) >> low
                        }
                    }
                    CONCAT => {
                        let low = first(1);
                        if low >= WORD {
                            got(1)
                        } else {
                            got(0) << low | got(1)
                        }
                    }
                    ZEXT => got(0),
                    SEXT => signed(got(0), first(0)) as u128,
                    op => fold(op, got(0), got(1), first(0)),
                };
                work.worth[node] = value & mask(width);
            }
            from = end as usize;
            if work.worth[work.roots[index] as usize] != 1 {
                return false;
            }
        }
        true
    }

    /// Whether the lowest bit of some condition is surely zero: `known_bits` of `solve.py`.
    fn ruled_out(&mut self) -> bool {
        let (store, work) = (&self.store, &mut self.work);
        let mut from = 0usize;
        for (index, &end) in work.ends.iter().enumerate() {
            for &at in &work.order[from..end as usize] {
                let node = at as usize;
                let width = store.width(node);
                let full = mask(width);
                let args = &store.args[node];
                let got = |which: usize| work.known[args[which] as usize];
                let first = |which: usize| store.width(args[which] as usize);
                let op = store.ops[node];
                let (zeros, ones) = match op {
                    CONST => {
                        let value = store.constant(node);
                        (!value, value)
                    }
                    AND => (got(0).0 | got(1).0, got(0).1 & got(1).1),
                    OR => (got(0).0 & got(1).0, got(0).1 | got(1).1),
                    XOR => {
                        let (a, b) = (got(0), got(1));
                        ((a.0 & b.0) | (a.1 & b.1), (a.0 & b.1) | (a.1 & b.0))
                    }
                    NOT => (got(0).1, got(0).0),
                    SHL | LSHR if store.ops[args[1] as usize] == CONST => {
                        let by = store.constant(args[1] as usize);
                        let a = got(0);
                        if by >= WORD as u128 {
                            (full, 0)
                        } else if op == SHL {
                            (a.0 << by as u32 | mask(by as usize), a.1 << by as u32)
                        } else {
                            (a.0 >> by as u32 | (full & !(full >> by as u32)), a.1 >> by as u32)
                        }
                    }
                    ADD | SUB | MUL => {
                        // The low bits that are zero in both stay zero.
                        let low = std::cmp::min((got(0).0 & got(1).0).trailing_ones() as usize, width);
                        (mask(low), 0)
                    }
                    ITE => (got(1).0 & got(2).0, got(1).1 & got(2).1),
                    EXTRACT => {
                        let low = store.values[node] as u64;
                        if low >= WORD as u64 {
                            (0, 0)
                        } else {
                            (got(0).0 >> low, got(0).1 >> low)
                        }
                    }
                    CONCAT => {
                        let low = first(1);
                        if low >= WORD {
                            got(1)
                        } else {
                            (got(0).0 << low | got(1).0, got(0).1 << low | got(1).1)
                        }
                    }
                    ZEXT => (got(0).0 | (full & !mask(first(0))), got(0).1),
                    EQ => {
                        let (a, b) = (got(0), got(1));
                        (((a.0 & b.1) | (a.1 & b.0) != 0) as u128, 0)
                    }
                    _ => (0, 0),
                };
                work.known[node] = (zeros & full, ones & full);
            }
            from = end as usize;
            if work.known[work.roots[index] as usize].0 & 1 == 1 {
                return true;
            }
        }
        false
    }

    /// The cheap layers of `check` in `solve.py`, in its order: the guess that makes
    /// every condition hold (1 to 4), else `BITS` when single bits rule the question
    /// out, else 0.
    fn cheap(&mut self) -> Result<i32, Refused> {
        if self.work.wide {
            return Err(Refused);
        }
        for (number, given) in [Given::Zero, Given::Full, Given::One, Given::Place].iter().enumerate() {
            if self.weigh(given) {
                return Ok(number as i32 + 1);
            }
        }
        Ok(if self.ruled_out() { BITS } else { 0 })
    }

    /// Whether every condition holds when the named unknowns have the values in
    /// `told`: little-endian, each as many whole bytes as its width needs.
    fn fits(&mut self, told: &[u8]) -> Result<i32, Refused> {
        if self.work.wide {
            return Err(Refused);
        }
        let mut values = Vec::with_capacity(self.work.named.len());
        let mut at = 0usize;
        for &named in &self.work.named {
            let size = (self.store.width(named as usize) + 7) / 8;
            let bytes = told.get(at..at + size).ok_or(Refused)?;
            let mut whole = [0u8; 16];
            whole[..size].copy_from_slice(bytes);
            values.push(u128::from_le_bytes(whole));
            at += size;
        }
        if at != told.len() {
            return Err(Refused);
        }
        Ok(self.weigh(&Given::Told(&values)) as i32)
    }

    /// Blast the conditions and search. With an answer of yes, `model` gets the
    /// named unknowns' values, laid out as `fits` reads them.
    fn search(&mut self, budget: u64, model: &mut [u8], steps: &mut u64) -> Result<i32, Refused> {
        let (store, work) = (&self.store, &mut self.work);
        let blaster = &mut work.blaster;
        blaster.reset();
        let mut from = 0usize;
        for (index, &end) in work.ends.iter().enumerate() {
            for &at in &work.order[from..end as usize] {
                let node = at as usize;
                let read = Node {
                    op: store.ops[node],
                    width: store.width(node),
                    args: &store.args[node],
                    value: store.values[node],
                };
                let built = build(blaster, &read, &work.bits, &store.consts)?;
                work.bits[node] = built;
            }
            from = end as usize;
            let first = *work.bits[work.roots[index] as usize].first().ok_or(Refused)?;
            blaster.sat.add(&[first]);
        }
        let found = blaster.sat.solve(budget);
        *steps = blaster.sat.steps;
        match found {
            Found::Nothing => Ok(UNSAT),
            Found::Spent => Ok(UNKNOWN),
            Found::Model => {
                let truth = &blaster.sat.value;
                let mut at = 0usize;
                for &named in &work.named {
                    let node = named as usize;
                    let size = (store.width(node) + 7) / 8;
                    let bytes = model.get_mut(at..at + size).ok_or(Refused)?;
                    bytes.fill(0);
                    // An unknown under no condition was not built, and is zero as in the Python.
                    if work.met[node] == work.walk {
                        for (place, &bit) in work.bits[node].iter().enumerate() {
                            if truth[bit as usize] > 0 {
                                bytes[place / 8] |= 1 << (place % 8);
                            }
                        }
                    }
                    at += size;
                }
                if at != model.len() {
                    return Err(Refused);
                }
                Ok(SAT)
            }
        }
    }
}

static STATE: Mutex<Option<Box<State>>> = Mutex::new(None);

/// Run `work` on what is kept. A refusal sends the question to the Python; a
/// panic must not cross into Python, so it empties what is kept and says so.
fn enter(work: impl FnOnce(&mut State) -> Result<i32, Refused>) -> i32 {
    let mut kept = STATE.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let state = kept.get_or_insert_with(Default::default);
    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| work(state))) {
        Ok(Ok(answer)) => answer,
        Ok(Err(Refused)) => REFUSED,
        Err(_) => {
            *kept = None;
            LOST
        }
    }
}

/// The `length` items at `start`, or none: an empty Python buffer may have no address.
unsafe fn view<'a, T>(start: *const T, length: usize) -> &'a [T] {
    if length == 0 || start.is_null() {
        &[]
    } else {
        std::slice::from_raw_parts(start, length)
    }
}

/// Take in `count` nodes that are to lie from `base` on. Gives 0 when they are kept.
///
/// # Safety
/// Every pointer must be valid for the length given with it: `count` entries for
/// `ops`, `widths` and `values`, and three times that for `args`.
#[no_mangle]
pub unsafe extern "C" fn ouro_solver_extend(
    base: usize,
    count: usize,
    ops: *const u8,
    widths: *const u32,
    args: *const i32,
    values: *const i64,
    consts: *const u8,
    consts_len: usize,
) -> i32 {
    let (ops, widths, args) = (view(ops, count), view(widths, count), view(args, 3 * count));
    let (values, consts) = (view(values, count), view(consts, consts_len));
    enter(|state| state.store.extend(base, ops, widths, args, values, consts).map(|()| 0))
}

/// Drop every node that is kept.
#[no_mangle]
pub extern "C" fn ouro_solver_empty() -> i32 {
    let mut kept = STATE.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    *kept = None;
    0
}

/// The cheap layers for the conditions at `roots`, whose unknowns are at `named`:
/// 1 to 4 for the guess that fits, 5 when single bits rule the question out, 0
/// when neither, and -1 when the Python must work it out.
///
/// # Safety
/// `roots` must be valid for `roots_count` entries and `named` for `named_count`.
#[no_mangle]
pub unsafe extern "C" fn ouro_solver_cheap(
    roots: *const u32,
    roots_count: usize,
    named: *const u32,
    named_count: usize,
) -> i32 {
    let (roots, named) = (view(roots, roots_count), view(named, named_count));
    enter(|state| {
        state.lay_out(roots, named)?;
        state.cheap()
    })
}

/// Whether the conditions hold with the values at `told`: 1 or 0, or -1 when the
/// Python must work it out.
///
/// # Safety
/// As `ouro_solver_cheap`, and `told` must be valid for `told_len` bytes.
#[no_mangle]
pub unsafe extern "C" fn ouro_solver_fits(
    roots: *const u32,
    roots_count: usize,
    named: *const u32,
    named_count: usize,
    told: *const u8,
    told_len: usize,
) -> i32 {
    let (roots, named, told) = (view(roots, roots_count), view(named, named_count), view(told, told_len));
    enter(|state| {
        state.lay_out(roots, named)?;
        state.fits(told)
    })
}

/// Blast and search the conditions. Gives 0 for no, 1 for yes (with the named
/// unknowns' values in `model`), 2 when the budget ran out, and -1 when the
/// Python must answer.
///
/// # Safety
/// As `ouro_solver_cheap`; `model` must be valid for `model_len` bytes and
/// `steps` for one number.
#[no_mangle]
pub unsafe extern "C" fn ouro_solver_search(
    roots: *const u32,
    roots_count: usize,
    named: *const u32,
    named_count: usize,
    budget: u64,
    model: *mut u8,
    model_len: usize,
    steps: *mut u64,
) -> i32 {
    let (roots, named) = (view(roots, roots_count), view(named, named_count));
    let model: &mut [u8] = if model_len == 0 || model.is_null() {
        &mut []
    } else {
        std::slice::from_raw_parts_mut(model, model_len)
    };
    let mut taken = 0u64;
    let answer = enter(|state| {
        state.lay_out(roots, named)?;
        state.search(budget, model, &mut taken)
    });
    *steps = taken;
    answer
}

/// The layout this library was built for; the Python checks it before use.
#[no_mangle]
pub extern "C" fn ouro_solver_version() -> u32 {
    2
}
