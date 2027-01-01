//! How many arguments each function has at most, and which it was given.
//!
//! A function that hands a register on to another takes something in it, by
//! its code. But the other may be the kernel, which looks at the register only
//! for some of the things it can be asked for, or nobody knows how many
//! arguments the other has. Its callers tell. Where many of them leave in the
//! register whatever the last call left there, it is no argument: the others
//! have used it for something of their own. Where more write something there
//! that they read nowhere else, it is one, whether the function reads it or not.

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
    /// The same, where only those count as setting it that do so for the
    /// function. Who does it for something else counts against that.
    meant: [i32; MOST_ARGUMENTS],
    /// The registers of which anybody says something.
    told: u8,
}

impl Tally {
    /// Take in what one caller says. Of the registers in `unclear` nobody knows
    /// whether what it set is for the function, if they are not in `meant`.
    fn add(&mut self, set: u8, unset: u8, meant: u8, unclear: u8) {
        self.told |= set | unset;
        let other = !(unset | meant | unclear);
        for index in 0..MOST_ARGUMENTS {
            let one = |registers: u8| i32::from(registers >> index & 1);
            self.more[index] += one(set) - WEIGHT * one(unset);
            self.meant[index] += one(meant) - one(other) - WEIGHT * one(unset);
        }
    }

    /// The registers that too many of the callers do not set.
    fn unset(&self) -> u8 {
        those(&self.more, |more| more < 0)
    }

    /// Those that hold something for the function.
    fn given(&self) -> u8 {
        those(&self.meant, |more| more > 0)
    }
}

/// The registers with such a count.
fn those(counts: &[i32; MOST_ARGUMENTS], is_one: impl Fn(i32) -> bool) -> u8 {
    let counts = counts.iter().enumerate();
    let those = counts.filter(|(_, count)| is_one(**count));
    those.fold(0, |all, (index, _)| all | 1 << index)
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
        let given_here = own.given() | self.calls.reads[caller];
        for (callee, made) in self.calls.of_one(caller) {
            if callee == caller {
                continue;
            }
            let unset = made.unset & !self.relayed(caller, callee, made);
            let handed = made.handed & !unset;
            let set = !unset & (!handed | set_here);
            let unset = unset | handed & unset_here;
            let meant = made.meant | made.passed_on & given_here;
            // Who calls a function of an object has often looked at the object for that.
            self.tallies[callee].add(set, unset, meant, made.passed_on | 1);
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
    /// For each function, how many arguments it has at most, and the registers
    /// that its callers give it something in, if any of them tells. `pairs` says who
    /// gives a result in two registers.
    pub fn arguments(
        &self,
        order: &Order,
        pairs: &[bool],
        passing: &Passing,
    ) -> (Vec<u8>, Vec<Option<u8>>) {
        let mut most = vec![MOST_ARGUMENTS as u8; self.lists.len()];
        let mut given = vec![None; self.lists.len()];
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
            let tally = &count.tallies[index];
            let something = tally.given();
            given[index] = (tally.told | something != 0).then_some(something);
            count.hear(index);
        }
        (most, given)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::reach::Passed;

    /// A function that reads these arguments itself and jumps to others, each
    /// with the registers that it leaves unset and that it found. It writes the
    /// others for that.
    fn calling(reads: u8, calls: &[(u64, u8, u8)]) -> Passed {
        let made = |(callee, unset, handed): &(u64, u8, u8)| {
            let made = Use {
                unset: *unset,
                handed: *handed,
                meant: !(unset | handed),
                passed_on: *handed,
                ..Use::default()
            };
            (*callee, made)
        };
        Passed {
            calls: calls.iter().map(made).collect(),
            reads,
            ..Passed::default()
        }
    }

    /// How many arguments these functions have at most, where the upper half of
    /// a result comes in the register for the third.
    fn most(all: Vec<Passed>, pairs: &[bool]) -> Vec<u8> {
        let calls = Calls::by(all);
        let passing = Passing::with(0xFF, 0b100);
        calls.arguments(&Order::of(&calls.lists), pairs, &passing).0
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
        let (most, _) = calls.arguments(&order, &[false; 2], &Passing::with(0b11, 0));
        assert_eq!(most[1], 2);
    }

    /// The registers that these functions are given something in.
    fn given(all: Vec<Passed>) -> Vec<Option<u8>> {
        let calls = Calls::by(all);
        let pairs = vec![false; calls.lists.len()];
        let order = Order::of(&calls.lists);
        calls.arguments(&order, &pairs, &Passing::with(0xFF, 0)).1
    }

    #[test]
    fn what_is_written_for_a_function_is_given_to_it() {
        let mut first = calling(0, &[(1, 0b1111_1000, 0)]);
        // It has read what is in the third, which may be there for something else.
        first.calls[0].1.meant = 0b11;
        assert_eq!(given(vec![first, calling(0, &[])]), [None, Some(0b11)]);
        // Most of these write the second for it, and one of them the third. Of the first
        // no one says that it is none.
        let mut all = vec![calling(0, &[(3, 0, 0)]); 3];
        all.push(calling(0, &[]));
        all[0].calls[0].1.meant = 0b111;
        all[1].calls[0].1.meant = 0b10;
        all[2].calls[0].1.meant = 0;
        assert_eq!(given(all)[3], Some(0b11));
        // One caller does not set the second register, and so many do.
        let taken = |setting: usize| {
            let last = setting as u64 + 1;
            let mut all = vec![calling(0, &[(last, 0b1111_1100, 0)]); setting + 1];
            all[0] = calling(0, &[(last, 0b1111_1110, 0)]);
            all.push(calling(0, &[]));
            given(all)[last as usize]
        };
        assert_eq!([7, 8].map(taken), [Some(0b1), Some(0b11)]);
    }

    #[test]
    fn what_is_given_to_a_function_it_gives_to_others() {
        // The second hands on all, but was given the first register alone.
        let mut all = vec![
            calling(0, &[(1, 0b1111_1110, 0)]),
            calling(0, &[(2, 0, 0xFF)]),
            calling(0, &[]),
        ];
        assert_eq!(given(all.clone()), [None, Some(0b1), Some(0b1)]);
        // What it only has not touched yet it need not give to anybody.
        all[1].calls[0].1.passed_on = 0;
        assert_eq!(given(all), [None, Some(0b1), Some(0)]);
        // Nobody calls the one that hands them on, but it reads one itself.
        let all = vec![calling(0b100, &[(1, 0, 0xFF)]), calling(0, &[])];
        assert_eq!(given(all), [None, Some(0b100)]);
        // That says nothing against what another one writes.
        let all = vec![
            calling(0, &[(2, 0b1111_1100, 0)]),
            calling(0, &[(2, 0, 0xFF)]),
            calling(0, &[]),
        ];
        assert_eq!(given(all), [None, None, Some(0b11)]);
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
