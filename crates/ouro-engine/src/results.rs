//! Whose results are read.
//!
//! The code of a function does not say whether it gives something: it leaves
//! the registers for results as they happen to be, and so does one that gives
//! nothing. Its callers tell. One reads the register after the call, or hands
//! on what is in it as its own result, which is followed up to somebody who
//! reads it.
//!
//! Some of them seem to read what is only left over, where the program copies
//! something it has not set. Such a read says little: many callers have to do
//! it before the function counts as one that gives a result.

use crate::calls::Calls;
use crate::reach::{FIRST, SECOND};

/// One caller of how many has to read a result that need not be one, for it to
/// count. Nearly every function that gives something gives it in the first
/// register, and few use the second too.
const fn one_of(which: u8) -> u32 {
    if which == FIRST { 64 } else { 2 }
}

/// The search for the functions whose result somebody reads.
struct Search<'a> {
    calls: &'a Calls,
    /// Which result it is about.
    which: u8,
    /// How many functions call each.
    callers: Vec<u32>,
    /// How many of them may read its result.
    may: Vec<u32>,
    /// For each function, whether its result is read.
    read: Vec<bool>,
    /// The functions whose result is read and that were not followed yet.
    work: Vec<usize>,
}

impl<'a> Search<'a> {
    fn of(calls: &'a Calls, which: u8) -> Self {
        let count = calls.lists.len();
        let mut search = Self {
            calls,
            which,
            callers: vec![0; count],
            may: vec![0; count],
            read: vec![false; count],
            work: Vec::new(),
        };
        for index in 0..count {
            for (callee, _) in calls.of_one(index) {
                search.callers[callee] += 1;
            }
        }
        search
    }

    fn is_read(&mut self, index: usize) {
        if !std::mem::replace(&mut self.read[index], true) {
            self.work.push(index);
        }
    }

    /// One more caller may read the result of a function.
    fn may_be_read(&mut self, index: usize) {
        self.may[index] += 1;
        if self.may[index] * one_of(self.which) >= self.callers[index] {
            self.is_read(index);
        }
    }

    /// Take in the results of a function that one caller reads, and those that
    /// it only may read.
    fn note(&mut self, index: usize, reads: u8, may_read: u8) {
        if reads & self.which != 0 {
            self.is_read(index);
        } else if may_read & self.which != 0 {
            self.may_be_read(index);
        }
    }

    /// See what the functions read themselves.
    fn begin(&mut self) {
        for index in 0..self.read.len() {
            for (callee, made) in self.calls.of_one(index) {
                self.note(callee, made.reads, made.may_read);
            }
        }
    }

    /// Follow what is handed on, up to all that is read because of it.
    fn follow(&mut self) {
        while let Some(index) = self.work.pop() {
            for (callee, made) in self.calls.of_one(index) {
                self.note(callee, made.hands_on, made.may_hand_on & !made.may_read);
            }
        }
    }
}

impl Calls {
    /// For each function, whether somebody reads its result.
    /// `is_called_unseen` says of whom not all callers are seen.
    pub fn read(&self, is_called_unseen: impl Fn(usize) -> bool) -> Vec<bool> {
        let mut search = Search::of(self, FIRST);
        let unseen = (0..self.lists.len()).filter(|index| is_called_unseen(*index));
        unseen.for_each(|index| search.is_read(index));
        search.begin();
        search.follow();
        search.read
    }

    /// For each function, whether somebody reads the upper half of its result
    /// in a register of its own. `second` is that register, if it is one for
    /// arguments too, and `needed` says which of these each function needs.
    pub fn pairs(&self, needed: &[u8], second: u8) -> Vec<bool> {
        let mut search = Search::of(self, SECOND);
        search.begin();
        let relays = self
            .relays
            .iter()
            .map(|relay| relay.map(|one| one as usize));
        for [_, giver, _] in relays.filter(|relay| needed[relay[2]] & second != 0) {
            search.may_be_read(giver);
        }
        search.follow();
        search.read
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::order::Order;
    use crate::reach::{Passed, Use};

    const ON: Use = Use {
        hands_on: FIRST | SECOND,
        ..NOTHING
    };
    const NOTHING: Use = Use {
        reads: 0,
        may_read: 0,
        hands_on: 0,
        may_hand_on: 0,
        unset: 0,
        handed: 0,
    };

    fn calling(calls: &[(u64, Use)]) -> Passed {
        Passed {
            calls: calls.to_vec(),
            ..Passed::default()
        }
    }

    /// The numbers of those for which something holds.
    fn numbers(holds: &[bool]) -> Vec<usize> {
        (0..holds.len()).filter(|index| holds[*index]).collect()
    }

    #[test]
    fn what_is_handed_on_is_followed() {
        let seen = Use {
            reads: FIRST,
            ..NOTHING
        };
        let upper = Use {
            reads: SECOND,
            hands_on: SECOND,
            ..NOTHING
        };
        let calls = Calls::by(vec![
            calling(&[(2, ON), (3, NOTHING)]),
            calling(&[(4, upper)]),
            calling(&[(5, ON)]),
            calling(&[(6, seen)]),
            calling(&[(4, ON), (7, ON)]),
            calling(&[]),
            calling(&[(8, ON)]),
            calling(&[]),
            calling(&[]),
        ]);
        // Not all who call the first two are seen.
        let read = calls.read(|index| index < 2);
        assert_eq!(numbers(&read), [0, 1, 2, 5, 6, 8]);
        let order = Order::of(&calls.lists);
        assert_eq!(numbers(&calls.pairs(&calls.needed(&order), 0)), [4, 7]);
    }

    /// The results of the last function that are read, where so many others
    /// call it and one of them does this.
    fn read_by_one(callers: u64, made: Use) -> u8 {
        let mut all = vec![calling(&[(callers, NOTHING)]); callers as usize];
        all[0] = calling(&[(callers, made)]);
        all.push(calling(&[]));
        let calls = Calls::by(all);
        let order = Order::of(&calls.lists);
        let last = callers as usize;
        let first = calls.read(|index| index == 0)[last];
        let second = calls.pairs(&calls.needed(&order), 0)[last];
        (u8::from(first) * FIRST) | (u8::from(second) * SECOND)
    }

    #[test]
    fn what_may_be_left_over_counts_where_many_read_it() {
        let both = FIRST | SECOND;
        let may = Use {
            may_read: both,
            ..NOTHING
        };
        assert_eq!(
            [2, 3, 64, 65].map(|callers| read_by_one(callers, may)),
            [3, 1, 1, 0]
        );
        let sure = Use {
            reads: both,
            ..NOTHING
        };
        assert_eq!(read_by_one(65, sure), both);
        // The one who calls it so is itself asked for a result, but for no
        // wide one.
        let on = Use {
            may_hand_on: both,
            ..NOTHING
        };
        assert_eq!([64, 65].map(|callers| read_by_one(callers, on)), [1, 0]);
    }

    #[test]
    fn the_upper_half_is_read_by_a_call_that_needs_it() {
        let relaying = |to| Passed {
            relays: vec![(2, to)],
            ..calling(&[(2, NOTHING), (to, NOTHING)])
        };
        let needing = |reads| Passed {
            reads,
            ..Passed::default()
        };
        let pairs = |reads, second| {
            let all = vec![relaying(1), needing(reads), needing(0)];
            let calls = Calls::by(all);
            let needed = calls.needed(&Order::of(&calls.lists));
            numbers(&calls.pairs(&needed, second))
        };
        assert_eq!(pairs(2, 2), [2]);
        assert!(pairs(1, 2).is_empty());
        assert!(pairs(2, 0).is_empty());
    }
}
