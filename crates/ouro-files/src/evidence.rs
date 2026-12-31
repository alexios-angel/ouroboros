//! All that speaks for borders between files, and against them.

use ouro_program::Pointer;
use rustc_hash::FxHashMap;

use crate::data::{Data, Use, uses};
use crate::groups::Groups;
use crate::links::{Found, Link};
use crate::order::Order;
use crate::origins::{self, Known, known};
use crate::pointers::Pointers;
use crate::said::{self, Said, said};
use crate::starts::Starts;
use crate::tables::Tables;
use crate::weigh::{Rates, pairs_within, usual_pairs};
use crate::weights::GAPS;
use crate::{Facts, calls, filling, reached};

/// What speaks against each file: the more, the fewer there are.
const COST: f32 = 3.0;

/// How often the program is divided to count how many pairs are of one file.
/// More change nothing.
const ROUNDS: usize = 2;

pub(crate) struct Evidence<'a> {
    /// Whether a file surely begins at each place.
    pub begins: Vec<bool>,
    /// The links of each function to those before it.
    pub links: Groups<Link>,
    /// How much it counts that a function has no link: more for one that has
    /// many than for one that has none at all.
    pub ready: Vec<f32>,
    /// What speaks against a file that begins at each place.
    pub costs: Vec<f32>,
    /// The names of source files that functions use.
    pub said: Vec<Said<'a>>,
    /// The functions whose source file the symbols tell.
    pub known: Vec<Known>,
}

impl<'a> Evidence<'a> {
    pub fn of(facts: &Facts<'a>, starts: &Starts<'_>, order: &Order) -> Self {
        let callers = callers(facts, starts, order);
        let pointers = Pointers::of(facts);
        let mut uses = uses(facts, order);
        let known = known(facts, order, &uses);
        let taken = taken(&mut uses, starts, order);
        let said = said(facts, &pointers, &mut uses);
        let tables = Tables::of(&pointers, starts, order);
        let mut found = Found::new(order.count);
        calls::join(&callers.with(&taken), &mut found);
        Data { facts, order }.join(&uses, &mut found);
        tables.join(&uses, &mut found);
        said::join(&said, &mut found);
        origins::join(&known, &mut found);
        found.once();

        let pointed = tables.slots.iter().map(|(_, place)| *place);
        let pointed = pointed.chain(taken.iter().map(|(place, _)| *place));
        let ways = reached::ways(&callers, pointed);
        Self {
            begins: order.begins[..order.count].to_vec(),
            links: Groups::of(order.count, found.links.iter().copied()),
            ready: ready(&found.few),
            costs: costs(&ways, &filling::weights(facts, starts, order)),
            said,
            known,
        }
    }

    /// Whether a file begins at each place.
    ///
    /// What a link says depends on how many pairs of functions are of one
    /// file, and that on the files. So the program is divided several times.
    pub fn files(&self) -> Vec<bool> {
        let rates = Rates::of(&self.links, &self.begins);
        let mut same = usual_pairs(self.begins.len());
        for _ in 0..ROUNDS {
            same = pairs_within(&self.divide(&rates.weigh(&same)));
        }
        self.divide(&rates.weigh(&same))
    }
}

/// The places of the functions that call each function, in their order.
fn callers(facts: &Facts<'_>, starts: &Starts<'_>, order: &Order) -> Groups<u32> {
    let behind = behind_stubs(facts, starts, order);
    let place = |called| {
        let own = order.place_of(called);
        own.or_else(|| behind.get(&called).copied())
    };
    let calls = facts.calls.iter();
    let calls =
        calls.filter_map(|(caller, called)| Some((place(*called)?, order.place_of(*caller)?)));
    Groups::of(order.count, calls).sorted()
}

/// The place of the function that a stub leads to, where that is one of the
/// program itself. A shared library calls most of its own functions by stubs,
/// so that a program can put others in their place.
fn behind_stubs(facts: &Facts<'_>, starts: &Starts<'_>, order: &Order) -> FxHashMap<u32, u32> {
    let slots = facts.refers.iter();
    let slots = slots.filter(|(stub, _)| order.place_of(*stub).is_none());
    let behind = slots.filter_map(|(stub, slot)| {
        let Some(Pointer::Address(target)) = facts.program.pointer_at(*slot) else {
            return None;
        };
        Some((*stub, order.place_of(starts.number_at(target)?)?))
    });
    behind.collect()
}

/// The functions whose address another one takes, each with that one. They are
/// taken out of what is used: a compiler puts data in the order in which it is
/// used, but not functions. Who takes the address of one is as good as a
/// caller of it.
fn taken(uses: &mut Vec<Use>, starts: &Starts<'_>, order: &Order) -> Vec<(u32, u32)> {
    let mut taken = Vec::new();
    uses.retain(|(address, user)| {
        let number = starts.number_at(*address);
        let place = number.and_then(|number| order.place_of(number));
        taken.extend(place.map(|place| (place, *user)));
        place.is_none()
    });
    taken
}

/// What speaks against a border before each place, less what the way its
/// neighbours are reached and the filling between them say for it.
fn costs(ways: &[u8], fillings: &[f32]) -> Vec<f32> {
    let before = ways.iter().take(1).chain(ways);
    let gaps = before
        .zip(ways)
        .map(|(before, way)| GAPS[usize::from(*before)][usize::from(*way)]);
    gaps.zip(fillings)
        .map(|(gap, filling)| COST - gap - filling)
        .collect()
}

/// How ready each function is for links, by how many things it shares with few
/// others. Two functions together have the product.
fn ready(few: &[f32]) -> Vec<f32> {
    let sum: f64 = few.iter().copied().map(f64::from).sum();
    let mean = (sum / f64::from(few.len() as u32)).max(0.01) as f32;
    few.iter()
        .map(|few| (0.6 * few / mean + 0.4).sqrt())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::links::{BOTH, CONSTANT, DISTANCES, LATER, TABLE};
    use crate::tests::{CONSTANTS, CORPUS, Chance, made, starts};
    use ouro_program::Program;

    fn evidence<'a>(facts: &Facts<'a>) -> Evidence<'a> {
        let starts = Starts::new(facts.starts);
        Evidence::of(facts, &starts, &Order::of(facts, &starts))
    }

    #[test]
    fn calls_and_data_and_tables_are_asked() {
        let sorted = starts(9);
        let words = [sorted[5], sorted[6], 1, 1, 1, 1, 1, 1, 1];
        let bytes = made(9, &words.map(u64::to_le_bytes).concat());
        let own = CONSTANTS + 64;
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &sorted,
            calls: &[(0, 1)],
            refers: &[(2, own), (3, own), (8, sorted[7])],
        };
        let evidence = evidence(&facts);
        let row = |place: usize| {
            let links = evidence.links.at(place).iter();
            let rows = links.map(|link| usize::from(link.cell) / DISTANCES.len());
            rows.collect::<Vec<_>>()
        };
        assert_eq!([row(1), row(3), row(6)], [[LATER], [CONSTANT], [TABLE]]);
        let few = [1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0, 1.0];
        assert_eq!(evidence.ready, ready(&few));
        // Those in the table are only known by pointers, and so is the one
        // whose address is taken.
        assert_eq!(evidence.costs[6..8], [COST - GAPS[1][1]; 2]);
    }

    #[test]
    fn who_takes_the_address_of_a_function_is_as_good_as_a_caller() {
        let sorted = starts(5);
        let bytes = made(5, &[1; 8]);
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &sorted,
            calls: &[(1, 2)],
            refers: &[(0, sorted[4]), (1, sorted[2]), (3, sorted[4])],
        };
        let links = evidence(&facts).links;
        let rows = [2, 3, 4].map(|place| {
            let links = links.at(place).iter();
            let rows = links.map(|link| usize::from(link.cell) / DISTANCES.len());
            rows.collect::<Vec<_>>()
        });
        // Who calls it and takes its address counts once.
        assert_eq!(rows, [vec![LATER], vec![BOTH + 1], vec![LATER + 1]]);
    }

    #[test]
    fn functions_that_call_the_same_two_are_linked_once() {
        let bytes = made(4, &[1; 8]);
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &starts(4),
            calls: &[(2, 0), (3, 0), (2, 1), (3, 1)],
            refers: &[],
        };
        let links = evidence(&facts).links;
        let rows = links.at(3).iter();
        let rows = rows.map(|link| usize::from(link.cell) / DISTANCES.len());
        // Each of the two is of three functions: of its callers and itself.
        assert_eq!(rows.filter(|row| *row == BOTH + 1).count(), 1);
    }

    /// Two functions of a program, the stub for `strlen`, and its slot.
    const LENGTH: u64 = 0x11c9;
    const STOPS: u64 = 0x123d;
    const STUB: u64 = 0x10a0;
    const SLOT: u64 = 0x3fb8;

    /// That program, where the loader does not put `strlen` into the slot, but
    /// a function of the program itself.
    fn with_a_stub_to_itself() -> Vec<u8> {
        let mut bytes = std::fs::read(format!("{CORPUS}/lib-elf-x86_64/calls.O1")).unwrap();
        let entry = |kind, more| [SLOT, kind, more].map(u64::to_le_bytes).concat();
        let library = entry(4 << 32 | 7, 0);
        let at = bytes.windows(24).position(|entry| entry == library);
        bytes[at.unwrap()..][..24].copy_from_slice(&entry(8, STOPS));
        bytes
    }

    #[test]
    fn a_call_by_a_stub_is_one_of_the_function_behind_it() {
        let bytes = with_a_stub_to_itself();
        let program = Program::read(&bytes).unwrap();
        let sorted = program.functions().iter().map(|start| start.address);
        let sorted: Vec<u64> = sorted.collect();
        let starts = Starts::new(&sorted);
        let number = |address| starts.number_at(program.base() + address).unwrap();
        let facts = Facts {
            program: &program,
            starts: &sorted,
            calls: &[(number(LENGTH), number(STUB))],
            refers: &[(number(STUB), program.base() + SLOT)],
        };
        let order = Order::of(&facts, &starts);
        let place = |address| order.place_of(number(address)).unwrap();
        let callers = callers(&facts, &starts, &order);
        assert_eq!(callers.at(place(STOPS) as usize), [place(LENGTH)]);
    }

    /// What the functions of files of 200 use: each has a constant, which one
    /// of the twelve functions from it on uses too.
    fn constants_of_large_files(functions: u32) -> Vec<(u32, u64)> {
        let mut chance = Chance(5);
        let mut refers = Vec::new();
        for function in 0..functions {
            let last = function / 200 * 200 + 199;
            let other = last.min(function + chance.below(12));
            let own = CONSTANTS + u64::from(function) * 8;
            refers.extend([(function, own), (other, own)]);
        }
        refers.sort_unstable();
        refers.dedup();
        refers
    }

    #[test]
    fn large_files_are_seen_to_be_large() {
        let bytes = made(4000, &vec![0xff; 32_000]);
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &starts(4000),
            calls: &[],
            refers: &constants_of_large_files(4000),
        };
        let evidence = evidence(&facts);
        let count = |begins: &[bool]| begins.iter().filter(|begins| **begins).count();
        let rates = Rates::of(&evidence.links, &evidence.begins);
        let first = count(&evidence.divide(&rates.weigh(&usual_pairs(4000))));
        let last = count(&evidence.files());
        // There are 20.
        assert!(first > 60 && last < 40, "{first} {last}");
    }

    #[test]
    fn a_border_costs_less_where_something_speaks_for_it() {
        let wanted = [COST - GAPS[1][1], COST - GAPS[1][5] - 0.5];
        assert_eq!(costs(&[1, 5], &[0.0, 0.5]), wanted);
    }

    #[test]
    fn functions_with_more_links_are_readier() {
        assert_eq!(ready(&[0.0, 2.0, 4.0]), [0.4, 1.0, 1.6].map(f32::sqrt));
        assert_eq!(ready(&[0.0; 2]), [0.4_f32.sqrt(); 2]);
        assert_eq!(ready(&[]), []);
    }
}
