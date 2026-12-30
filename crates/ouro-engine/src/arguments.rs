//! How many arguments each function has at most.
//!
//! A function that hands a register on to another takes something in it, by
//! its code. But the other may be the kernel, which looks at the register only
//! for some of the things it can be asked for, or nobody knows how many
//! arguments the other has. Its callers tell. Where many of them leave in the
//! register whatever the last call left there, it is no argument: the others
//! have used it for something of their own.

use crate::calls::Calls;
use crate::order::Order;
use crate::passing::{MOST_ARGUMENTS, Passing};
use crate::reach::Use;

/// One caller that does not set a register weighs as much as so many that do.
const WEIGHT: i32 = 7;

/// What the callers of a function say of the registers for arguments: for each
/// how many more of them set it than do not, by weight.
#[derive(Clone, Copy, Default)]
struct Tally {
    more: [i32; MOST_ARGUMENTS],
    /// The registers of which anybody says something.
    told: u8,
}

impl Tally {
    fn add(&mut self, set: u8, unset: u8) {
        self.told |= set | unset;
        for (index, more) in self.more.iter_mut().enumerate() {
            let one = |registers: u8| i32::from(registers >> index & 1);
            *more += one(set) - WEIGHT * one(unset);
        }
    }

    /// The registers that too many of the callers do not set.
    fn unset(&self) -> u8 {
        let less = self.more.iter().enumerate().filter(|(_, more)| **more < 0);
        less.fold(0, |all, (index, _)| all | 1 << index)
    }
}

/// The count of what the callers of all functions say.
struct Count<'a> {
    calls: &'a Calls,
    /// For each function, whether it gives a result in two registers.
    pairs: &'a [bool],
    passing: &'a Passing,
    tallies: Vec<Tally>,
}

impl Count<'_> {
    /// Have a function say of those it calls what it gives them.
    fn hear(&mut self, caller: usize) {
        let own = self.tallies[caller];
        let unset_here = own.unset();
        let set_here = own.told & !unset_here;
        for (callee, made) in self.calls.of_one(caller) {
            if callee == caller {
                continue;
            }
            let unset = made.unset & !self.relayed(caller, callee, made);
            let handed = made.handed & !unset;
            let set = !unset & (!handed | set_here);
            self.tallies[callee].add(set, unset | handed & unset_here);
        }
    }

    /// The register for the upper half of a result, if that goes straight into
    /// this call.
    fn relayed(&self, caller: usize, callee: usize, made: Use) -> u8 {
        let second = self.passing.second();
        if made.unset & second == 0 {
            return 0;
        }
        let relays = &self.calls.relays;
        let first = relays.partition_point(|relay| relay[0] < caller as u32);
        let mut here = relays[first..]
            .iter()
            .take_while(|relay| relay[0] == caller as u32);
        let is_pair = |relay: &[u32; 3]| relay[2] == callee as u32 && self.pairs[relay[1] as usize];
        if here.any(is_pair) { second } else { 0 }
    }
}

impl Calls {
    /// For each function, how many arguments it has at most. `pairs` says who
    /// gives a result in two registers.
    pub fn most_arguments(&self, order: &Order, pairs: &[bool], passing: &Passing) -> Vec<u8> {
        let mut most = vec![MOST_ARGUMENTS as u8; self.lists.len()];
        let mut count = Count {
            calls: self,
            pairs,
            passing,
            tallies: vec![Tally::default(); self.lists.len()],
        };
        // Who does not see all callers cannot tell what most of them do.
        let callers_first = order.callees_first.iter().rev().filter(|_| self.is_whole());
        for index in callers_first.map(|index| *index as usize) {
            let taken = self.reads[index] | !count.tallies[index].unset();
            let taken = taken & passing.arguments as u8;
            most[index] = (u8::BITS - taken.leading_zeros()) as u8;
            count.hear(index);
        }
        most
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::reach::Passed;

    /// A function that reads these arguments itself and calls others, each
    /// with the registers that it leaves unset and that it found.
    fn calling(reads: u8, calls: &[(u64, u8, u8)]) -> Passed {
        let made = |(callee, unset, handed): &(u64, u8, u8)| {
            let made = Use {
                unset: *unset,
                handed: *handed,
                ..Use::default()
            };
            (*callee, made)
        };
        Passed {
            calls: calls.iter().map(made).collect(),
            reads,
            relays: Vec::new(),
        }
    }

    /// How many arguments these functions have at most, where the upper half of
    /// a result comes in the register for the third.
    fn most(all: Vec<Passed>, pairs: &[bool]) -> Vec<u8> {
        let calls = Calls::by(all);
        let passing = Passing::with(0xFF, 0b100);
        calls.most_arguments(&Order::of(&calls.lists), pairs, &passing)
    }

    #[test]
    fn what_many_callers_do_not_set_is_no_argument() {
        // One caller does not set the second register, and so many do.
        let taken = |setting: usize| {
            let last = setting as u64 + 1;
            let mut all = vec![calling(0, &[(last, 0b1111_1100, 0)]); setting + 1];
            all[0] = calling(0, &[(last, 0b1111_1110, 0)]);
            all.push(calling(0, &[]));
            most(all, &vec![false; setting + 2])
        };
        // Nobody calls the others, so nobody says anything of them.
        assert_eq!(taken(6), [8, 8, 8, 8, 8, 8, 8, 1]);
        assert_eq!(taken(7), [8, 8, 8, 8, 8, 8, 8, 8, 2]);
    }

    #[test]
    fn what_a_function_reads_itself_it_takes() {
        let first = calling(0, &[(1, 0b1111_1110, 0)]);
        assert_eq!(
            most(vec![first, calling(0b1_0000, &[])], &[false; 2]),
            [8, 5]
        );
    }

    #[test]
    fn a_register_that_is_for_no_argument_does_not_count() {
        let calls = Calls::by(vec![calling(0, &[(1, 0, 0)]), calling(0, &[])]);
        let order = Order::of(&calls.lists);
        let most = calls.most_arguments(&order, &[false; 2], &Passing::with(0b11, 0));
        assert_eq!(most[1], 2);
    }

    #[test]
    fn what_is_handed_on_is_as_the_callers_say() {
        // The first sets one register for the second, which hands all on.
        let all = vec![
            calling(0, &[(1, 0b1111_1110, 0)]),
            calling(0, &[(2, 0, 0xFF)]),
            calling(0, &[]),
        ];
        assert_eq!(most(all, &[false; 3]), [8, 1, 1]);
        // Nobody says what the one has that hands them on.
        let all = vec![calling(0, &[(1, 0, 0xFF)]), calling(0, &[])];
        assert_eq!(most(all, &[false; 2]), [8, 8]);
    }

    #[test]
    fn the_upper_half_of_a_result_is_set() {
        let first = Passed {
            relays: vec![(1, 2)],
            ..calling(0, &[(1, 0b1111_1100, 0), (2, 0b1111_1100, 0)])
        };
        let all = vec![first, calling(0, &[]), calling(0, &[])];
        assert_eq!(most(all.clone(), &[false, true, false]), [8, 2, 3]);
        assert_eq!(most(all, &[false; 3]), [8, 2, 2]);
    }
}
