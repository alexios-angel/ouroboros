//! Bit-blasting and clause search for `ouroboros.solver`, in Rust.
//!
//! This file repeats `src/ouroboros/solver/blast.py` and
//! `src/ouroboros/solver/sat.py`. The Python is the reference and the only place
//! where the method is decided; this is the same method, faster. A question gets
//! the same clauses in the same order, the same variable numbers, the same
//! answer, the same values and the same count of steps from both, and
//! `tests/unit/test_native_solver.py` holds the two to that. When either Python
//! file changes, change this one to match and build it again
//! (`tools/build_native.py`); until then the stale library is not loaded.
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

use std::cell::RefCell;
use std::cmp::Reverse;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};

type Lit = i32;
type Bits = Vec<Lit>;

const NONE: u32 = u32::MAX;

const UNSAT: i32 = 0;
const SAT: i32 = 1;
const UNKNOWN: i32 = 2;
/// The question is one the Python must answer itself (it raises there, or is malformed).
const REFUSED: i32 = -1;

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

/// One expression node as the Python hands it over.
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

struct Question<'a> {
    ops: &'a [u8],
    widths: &'a [u32],
    args: &'a [i32],
    values: &'a [i64],
    consts: &'a [u8],
    roots: &'a [u32],
    budget: u64,
}

/// What one question is worked out in, kept for the next.
#[derive(Default)]
struct Work {
    blaster: Blaster,
    done: Vec<Bits>,
}

thread_local! {
    static WORK: RefCell<Work> = RefCell::new(Work::default());
}

fn search(question: &Question, model: &mut [u8], steps: &mut u64) -> Result<i32, Refused> {
    WORK.with(|work| {
        let mut work = work.borrow_mut();
        let Work { blaster, done } = &mut *work;
        blaster.reset();
        done.clear();
        for pair in question.roots.chunks_exact(2) {
            let (upto, root) = (pair[0] as usize, pair[1] as usize);
            if upto > question.ops.len() {
                return Err(Refused);
            }
            while done.len() < upto {
                let at = done.len();
                let node = Node {
                    op: question.ops[at],
                    width: question.widths[at] as usize,
                    args: &question.args[3 * at..3 * at + 3],
                    value: question.values[at],
                };
                let bits = build(blaster, &node, done, question.consts)?;
                done.push(bits);
            }
            let first = *done.get(root).and_then(|bits| bits.first()).ok_or(Refused)?;
            blaster.sat.add(&[first]);
        }
        let found = blaster.sat.solve(question.budget);
        *steps = blaster.sat.steps;
        match found {
            Found::Nothing => Ok(UNSAT),
            Found::Spent => Ok(UNKNOWN),
            Found::Model => {
                // The value of each unknown, in the order the unknowns were handed over.
                let truth = &blaster.sat.value;
                let mut at = 0usize;
                for (index, &op) in question.ops.iter().enumerate() {
                    if op != VAR || index >= done.len() {
                        continue;
                    }
                    let bits = &done[index];
                    let size = (bits.len() + 7) / 8;
                    let bytes = model.get_mut(at..at + size).ok_or(Refused)?;
                    bytes.fill(0);
                    for (place, &bit) in bits.iter().enumerate() {
                        if truth[bit as usize] > 0 {
                            bytes[place / 8] |= 1 << (place % 8);
                        }
                    }
                    at += size;
                }
                Ok(SAT)
            }
        }
    })
}

/// The `length` items at `start`, or none: an empty Python buffer may have no address.
unsafe fn view<'a, T>(start: *const T, length: usize) -> &'a [T] {
    if length == 0 || start.is_null() {
        &[]
    } else {
        std::slice::from_raw_parts(start, length)
    }
}

/// Blast and search one question. Gives 0 for no, 1 for yes (with the unknowns'
/// values in `model`), 2 when the budget ran out, and -1 when the Python must
/// answer it itself.
///
/// # Safety
/// Every pointer must be valid for the length given with it: `count` entries for
/// `ops`, `widths` and `values`, three times that for `args`, and two times
/// `roots_count` for `roots`.
#[no_mangle]
pub unsafe extern "C" fn ouro_solver_search(
    count: usize,
    ops: *const u8,
    widths: *const u32,
    args: *const i32,
    values: *const i64,
    consts: *const u8,
    consts_len: usize,
    roots: *const u32,
    roots_count: usize,
    budget: u64,
    model: *mut u8,
    model_len: usize,
    steps: *mut u64,
) -> i32 {
    let question = Question {
        ops: view(ops, count),
        widths: view(widths, count),
        args: view(args, 3 * count),
        values: view(values, count),
        consts: view(consts, consts_len),
        roots: view(roots, 2 * roots_count),
        budget,
    };
    let model: &mut [u8] = if model_len == 0 || model.is_null() {
        &mut []
    } else {
        std::slice::from_raw_parts_mut(model, model_len)
    };
    let mut taken = 0u64;
    // A panic must not cross into Python: it becomes a refusal, and Python answers.
    let answered = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        search(&question, model, &mut taken)
    }));
    *steps = taken;
    match answered {
        Ok(Ok(status)) => status,
        _ => REFUSED,
    }
}

/// The layout this library was built for; the Python checks it before use.
#[no_mangle]
pub extern "C" fn ouro_solver_version() -> u32 {
    1
}
