//! Whom each function calls, and what goes to and fro between the two.

use rayon::prelude::*;

use crate::ground::Ground;
use crate::maker::Look;
use crate::order::{Lists, Order};
use crate::reach::{Open, Use};

/// The calls of all functions.
#[derive(Default)]
pub(crate) struct Calls {
    /// The functions that each calls, by their numbers.
    pub lists: Lists,
    /// For each call of the lists, one after the other.
    uses: Vec<Use>,
    /// For each function, the arguments that it reads itself: all of them
    /// where nobody looked at it, or no code was found.
    pub reads: Vec<u8>,
    /// Where the upper half of a result goes straight into another call: who
    /// makes both calls, whose result it is, and to whom it goes.
    pub relays: Vec<[u32; 3]>,
    /// The calls and jumps to what may take any number of arguments, the lowest
    /// address first.
    open: Vec<Open>,
    /// Whether all functions were looked at.
    is_whole: bool,
}

impl Calls {
    pub fn of(ground: &Ground<'_>, looks: &[Option<Look>]) -> Self {
        let all = looks.par_iter().enumerate();
        let parts = all.fold(Self::default, |mut calls, (index, look)| {
            calls.add(index, look.as_ref(), ground);
            calls
        });
        let mut calls = Self {
            is_whole: looks.iter().all(Option::is_some),
            ..parts.reduce(Self::default, Self::and)
        };
        // A part of a function can be far from it.
        calls.open.par_sort_unstable();
        calls
    }

    /// These, and then those of the functions that come after them.
    fn and(mut self, others: Self) -> Self {
        self.lists.append(&others.lists);
        self.uses.extend(others.uses);
        self.reads.extend(others.reads);
        self.relays.extend(others.relays);
        self.open.extend(others.open);
        self
    }

    fn add(&mut self, index: usize, look: Option<&Look>, ground: &Ground<'_>) {
        let number = |address| Some(ground.functions.index_of(address)? as u32);
        let read = look.filter(|look| !look.pieces.is_empty());
        self.reads
            .push(read.map_or(u8::MAX, |look| look.passed.reads));
        let passed = look.map(|look| &look.passed);

        let chosen = look.into_iter().flat_map(|look| &look.chosen);
        let chosen = chosen.filter_map(|(slot, _)| ground.choices.get(slot));
        let chosen = chosen.flatten().map(|to| (*to, Use::ANYTHING));
        let called = passed.into_iter().flat_map(|passed| passed.calls.iter());
        let called = called.copied().chain(chosen);
        let uses = &mut self.uses;
        let called = called.filter_map(|(to, made)| Some((number(to)?, made)));
        self.lists.push(called.map(|(callee, made)| {
            uses.push(made);
            callee
        }));

        let open = passed.into_iter().flat_map(|passed| &passed.open);
        self.open.extend(open);
        let relays = passed.into_iter().flat_map(|passed| &passed.relays);
        let known = |(giver, to): &(u64, u64)| Some([index as u32, number(*giver)?, number(*to)?]);
        self.relays.extend(relays.filter_map(known));
    }

    /// Whether all functions were looked at, so that no caller is unseen.
    pub const fn is_whole(&self) -> bool {
        self.is_whole
    }

    /// What is there for the call or jump at an address, if it goes to what may take
    /// any number of arguments.
    pub fn open_at(&self, address: u64) -> Option<Open> {
        let found = self
            .open
            .binary_search_by_key(&address, |open| open.address);
        Some(self.open[found.ok()?])
    }

    /// The functions that one calls, with what goes to and fro.
    pub fn of_one(&self, index: usize) -> impl Iterator<Item = (usize, Use)> {
        let uses = &self.uses[self.lists.range_of(index)];
        let callees = self.lists.of(index).iter().map(|callee| *callee as usize);
        callees.zip(uses.iter().copied())
    }

    /// For each function, the arguments that are needed: it reads them itself,
    /// or hands them on to one that needs them.
    pub fn needed(&self, order: &Order) -> Vec<u8> {
        let mut needed = self.reads.clone();
        // Once is enough but for those that call each other in a circle.
        let mut is_new = true;
        while is_new {
            is_new = false;
            for caller in order.callees_first.iter().map(|index| *index as usize) {
                let handed = self
                    .of_one(caller)
                    .map(|(to, made)| needed[to] & made.handed);
                let all = handed.fold(needed[caller], |all, one| all | one);
                is_new |= all != needed[caller];
                needed[caller] = all;
            }
        }
        needed
    }
}

#[cfg(test)]
impl Calls {
    /// The calls of a program whose functions do this. Each has its number for
    /// its address.
    pub fn by(passed: Vec<crate::reach::Passed>) -> Self {
        let mut ground = crate::testing::ground(b"");
        let numbers = (0..passed.len() as u64).collect();
        ground.functions = crate::ground::Functions::new(numbers);
        let look = |passed| {
            Some(Look {
                passed,
                pieces: std::iter::once(0..1).collect(),
                ..Look::default()
            })
        };
        let looks: Vec<_> = passed.into_iter().map(look).collect();
        Self::of(&ground, &looks)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::reach::Passed;
    use crate::testing::{CODE, ground};

    /// A function that reads some arguments itself, and calls others with some
    /// that are as it found them.
    fn handing(reads: u8, calls: &[(u64, u8)]) -> Passed {
        let made = |handed| Use {
            handed,
            ..Use::default()
        };
        Passed {
            calls: calls.iter().map(|call| (call.0, made(call.1))).collect(),
            reads,
            ..Passed::default()
        }
    }

    #[test]
    fn what_is_handed_on_is_needed_by_whoever_reads_it() {
        // The first two call each other, the second the third, and the last
        // sets what it hands on.
        let calls = Calls::by(vec![
            handing(0, &[(1, 3)]),
            handing(0, &[(0, 3), (2, 7)]),
            handing(5, &[]),
            handing(0, &[(2, 0)]),
        ]);
        let order = Order::of(&calls.lists);
        assert_eq!(calls.needed(&order), [1, 5, 5, 0]);
    }

    #[test]
    fn not_all_callers_are_seen_where_somebody_was_not_looked_at() {
        let seen = || Some(Look::default());
        let is_whole = |last| Calls::of(&ground(b""), &[seen(), last]).is_whole();
        assert!(is_whole(seen()) && !is_whole(None));
    }

    #[test]
    fn an_open_call_is_found_by_its_address() {
        // The second function lies behind the first, but for a part of it.
        let open = |addresses: [u64; 2]| Passed {
            open: addresses
                .map(|address| Open {
                    address,
                    written: 0,
                    found: address as u8,
                })
                .to_vec(),
            ..Passed::default()
        };
        let calls = Calls::by(vec![open([3, 9]), open([4, 5])]);
        let found = |address| calls.open_at(address).map(|open| open.found);
        assert_eq!([3, 4, 5, 9].map(found), [3, 4, 5, 9].map(Some));
        assert_eq!(found(8), None);
    }

    #[test]
    fn what_is_chosen_at_the_start_is_called() {
        let mut ground = ground(b"");
        ground.choices.insert(8, vec![CODE + 0x800]);
        let look = Look {
            chosen: vec![(8, CODE)],
            ..Look::default()
        };
        let calls = Calls::of(&ground, &[Some(look), Some(Look::default())]);
        let called: Vec<_> = calls.of_one(0).collect();
        assert_eq!(called, [(1, Use::ANYTHING)]);
        assert_eq!(calls.of_one(1).count(), 0);
    }
}
