//! All that speaks for borders between files, and against them.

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
        let callers = callers(facts, order);
        let pointers = Pointers::of(facts);
        let mut uses = uses(facts, order);
        let known = known(facts, order, &uses);
        let said = said(facts, &pointers, &mut uses);
        let tables = Tables::of(&pointers, starts, order);
        let mut found = Found::new(order.count);
        calls::join(&callers, &mut found);
        Data { facts, order }.join(&uses, &mut found);
        tables.join(&uses, &mut found);
        said::join(&said, &mut found);
        origins::join(&known, &mut found);

        let taken = taken(&uses, starts, order);
        let pointed = taken.chain(tables.slots.iter().map(|(_, place)| *place));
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
fn callers(facts: &Facts<'_>, order: &Order) -> Groups<u32> {
    let calls = facts.calls.iter();
    let calls = calls
        .filter_map(|(caller, called)| Some((order.place_of(*called)?, order.place_of(*caller)?)));
    Groups::of(order.count, calls).sorted()
}

/// The functions whose address another one takes.
fn taken(uses: &[Use], starts: &Starts<'_>, order: &Order) -> impl Iterator<Item = u32> {
    let addresses = uses.iter().map(|(address, _)| *address);
    addresses.filter_map(|address| order.place_of(starts.number_at(address)?))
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
    use crate::links::{CONSTANT, DISTANCES, LATER, TABLE};
    use crate::tests::{CONSTANTS, Chance, made, starts};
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
        let few = [1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0];
        assert_eq!(evidence.ready, ready(&few));
        // Those in the table are only known by pointers, and so is the one
        // whose address is taken.
        assert_eq!(evidence.costs[6..8], [COST - GAPS[1][1]; 2]);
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
