//! Who is worked on after whom.
//!
//! A function comes after those it calls, so that it is known what they take
//! and give. Where functions call each other in a circle that cannot be, so
//! one call of each circle is left out. Which one follows from the program
//! alone: the same program gives the same order, whatever the number of
//! threads.

use std::ops::Range;
use std::sync::atomic::{AtomicU32, Ordering};

/// Lists of numbers, one for each function, kept in one piece.
#[derive(Debug)]
pub(crate) struct Lists {
    /// Where each list starts among `held`, and at the end where the last one
    /// stops.
    starts: Vec<u32>,
    held: Vec<u32>,
}

impl Default for Lists {
    fn default() -> Self {
        Self {
            starts: vec![0],
            held: Vec::new(),
        }
    }
}

impl Lists {
    pub fn new() -> Self {
        Self::default()
    }

    /// Put other lists after these.
    pub fn append(&mut self, others: &Self) {
        let held = self.held.len() as u32;
        self.held.extend(&others.held);
        let starts = others.starts[1..].iter();
        self.starts.extend(starts.map(|start| held + start));
    }

    /// Put another list after the others.
    pub fn push(&mut self, list: impl IntoIterator<Item = u32>) {
        self.held.extend(list);
        self.starts.push(self.held.len() as u32);
    }

    /// How many lists there are.
    pub const fn len(&self) -> usize {
        self.starts.len() - 1
    }

    pub fn of(&self, index: usize) -> &[u32] {
        &self.held[self.range_of(index)]
    }

    /// Where a list is among all of them.
    pub fn range_of(&self, index: usize) -> Range<usize> {
        self.starts[index] as usize..self.starts[index + 1] as usize
    }

    /// The lists the other way round: for each number, who has it.
    fn turned(&self) -> Self {
        let mut starts = vec![0; self.len() + 1];
        for held in &self.held {
            starts[*held as usize + 1] += 1;
        }
        for index in 1..starts.len() {
            starts[index] += starts[index - 1];
        }
        let mut next = starts.clone();
        let mut held = vec![0; self.held.len()];
        for index in 0..self.len() {
            for one in self.of(index) {
                let at = &mut next[*one as usize];
                held[*at as usize] = index as u32;
                *at += 1;
            }
        }
        Self { starts, held }
    }
}

/// The order the functions are worked on in.
pub(crate) struct Order {
    /// For each function, who comes after it.
    after: Lists,
    /// For each function, how many that come before it are not done yet.
    waiting: Vec<AtomicU32>,
    /// The functions with a call that was left out.
    pub cut: Vec<u32>,
    /// All functions, each after those it calls.
    pub callees_first: Vec<u32>,
}

impl Order {
    /// The order that follows from who calls whom. No list may have a number
    /// twice.
    pub fn of(calls: &Lists) -> Self {
        let walk = Walk::over(calls);
        let mut kept = Lists::new();
        let mut cut = Vec::new();
        for index in 0..calls.len() {
            let before = kept.held.len();
            kept.push(walk.kept(index));
            if kept.held.len() - before < calls.of(index).len() {
                cut.push(index as u32);
            }
        }
        let waits = |index| AtomicU32::new(kept.of(index).len() as u32);
        Self {
            waiting: (0..kept.len()).map(waits).collect(),
            after: kept.turned(),
            cut,
            callees_first: walk.left,
        }
    }

    /// The functions that wait for nobody.
    pub fn first(&self) -> Vec<u32> {
        let is_free = |index: &u32| self.waiting[*index as usize].load(Ordering::Relaxed) == 0;
        (0..self.waiting.len() as u32).filter(is_free).collect()
    }

    /// The functions whose turn it is now that this one is done.
    pub fn done(&self, index: u32) -> impl Iterator<Item = u32> {
        let after = self.after.of(index as usize).iter().copied();
        // Whoever counts down to zero has to see what all the others found.
        after.filter(|next| self.waiting[*next as usize].fetch_sub(1, Ordering::AcqRel) == 1)
    }
}

/// How far the walk is with a function.
#[derive(Clone, Copy, PartialEq, Eq)]
enum State {
    New,
    /// The walk came into it and has not left it.
    Open,
    Done,
}

/// A walk from each function to those it calls, as deep as it goes. A call of
/// a function that the walk is in just then closes a circle.
struct Walk<'a> {
    calls: &'a Lists,
    state: Vec<State>,
    /// The functions the walk is in, each with how many of its calls it went.
    path: Vec<(u32, u32)>,
    /// For each call, whether it closes a circle.
    closes: Vec<bool>,
    /// The functions that the walk has left, in that order.
    left: Vec<u32>,
}

impl<'a> Walk<'a> {
    fn over(calls: &'a Lists) -> Self {
        let mut walk = Self {
            calls,
            state: vec![State::New; calls.len()],
            path: Vec::new(),
            closes: vec![false; calls.held.len()],
            left: Vec::new(),
        };
        for root in 0..calls.len() as u32 {
            walk.enter(root);
            while let Some((index, gone)) = walk.path.pop() {
                walk.go_on(index, gone);
            }
        }
        walk
    }

    fn enter(&mut self, index: u32) {
        let state = &mut self.state[index as usize];
        if *state == State::New {
            *state = State::Open;
            self.path.push((index, 0));
        }
    }

    /// Go the next call of a function, or leave it after the last one.
    fn go_on(&mut self, index: u32, gone: u32) {
        let place = self.calls.starts[index as usize] + gone;
        let Some(callee) = self.calls.of(index as usize).get(gone as usize) else {
            self.state[index as usize] = State::Done;
            self.left.push(index);
            return;
        };
        self.path.push((index, gone + 1));
        if self.state[*callee as usize] == State::Open {
            self.closes[place as usize] = true;
        } else {
            self.enter(*callee);
        }
    }

    /// The calls of a function that close no circle.
    fn kept(&self, index: usize) -> impl Iterator<Item = u32> {
        let closes = &self.closes[self.calls.starts[index] as usize..];
        let calls = self.calls.of(index).iter().zip(closes);
        calls
            .filter(|(_, closes)| !**closes)
            .map(|(callee, _)| *callee)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lists(calls: &[&[u32]]) -> Lists {
        let mut lists = Lists::new();
        for list in calls {
            lists.push(list.iter().copied());
        }
        lists
    }

    /// The functions in the order one thread alone works on them.
    fn worked(order: &Order) -> Vec<u32> {
        let mut ready = order.first();
        let mut worked = Vec::new();
        while let Some(index) = ready.pop() {
            worked.push(index);
            ready.extend(order.done(index));
        }
        worked
    }

    #[test]
    fn a_function_comes_after_those_it_calls() {
        // 0 calls 1 and 2, both call 3.
        let order = Order::of(&lists(&[&[1, 2], &[3], &[3], &[]]));
        assert_eq!(order.first(), [3]);
        assert_eq!(worked(&order), [3, 2, 1, 0]);
        assert_eq!(order.callees_first, [3, 1, 2, 0]);
        assert!(order.cut.is_empty());
    }

    #[test]
    fn a_circle_is_cut_once() {
        // 0 calls 1, 1 calls 2, and 2 calls 0 and itself.
        let order = Order::of(&lists(&[&[1], &[2], &[0, 2]]));
        assert_eq!(order.cut, [2]);
        assert_eq!(worked(&order), [2, 1, 0]);
    }

    #[test]
    fn every_function_has_its_turn() {
        // Numbers that repeat nothing make a graph with many circles.
        let calls: Vec<Vec<u32>> = (0..200_u32)
            .map(|index| {
                let mut list: Vec<u32> = (1..6)
                    .map(|step| (index * 37 + step * step * 11) % 200)
                    .collect();
                list.sort_unstable();
                list.dedup();
                list
            })
            .collect();
        let calls: Vec<&[u32]> = calls.iter().map(Vec::as_slice).collect();
        let order = Order::of(&lists(&calls));
        let mut worked = worked(&order);
        worked.sort_unstable();
        assert_eq!(worked, (0..200).collect::<Vec<u32>>());
        assert!(!order.cut.is_empty());
    }
}
