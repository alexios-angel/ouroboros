//! In which order the object files stand in a program, and where one surely
//! begins.
//!
//! A linker may put the code of one object file at several places: what runs
//! seldom goes to the front. The table that tells how to leave each function
//! has the entries of an object file in one piece, so its order is the better
//! one. But a linker may sort that table by what the entries share. Then the
//! memory has the order of the files.

use ouro_program::{Program, Sources};
use rustc_hash::FxHashMap;

use crate::Facts;
use crate::starts::Starts;

/// The functions in the order of the object files, and then the stubs.
pub(crate) struct Order {
    /// The number of the function at each place.
    pub functions: Vec<u32>,
    /// The place of each function.
    places: Vec<u32>,
    /// How many functions are no stubs.
    pub count: usize,
    /// Whether an object file surely begins at each place.
    pub begins: Vec<bool>,
    /// The places of those that the system calls when the program starts or
    /// ends, from low to high.
    pub starters: Vec<u32>,
}

/// An entry of the table that tells how to leave each function.
struct Entry {
    function: u32,
    shared: usize,
    last: bool,
}

/// The rank of the stubs: they stand after all others.
const STUB: u32 = u32::MAX;

impl Order {
    pub fn of(facts: &Facts<'_>, starts: &Starts<'_>) -> Self {
        let stubs = said_by(Sources::STUB, facts.program, starts);
        let mut entries = entries(facts.program, starts);
        entries.retain(|entry| stubs.binary_search(&entry.function).is_err());
        let mut ranks = ranks(&entries, facts.starts.len());
        for stub in &stubs {
            ranks[*stub as usize] = STUB;
        }
        let mut order = Self::by(&ranks);
        order.mark(&entries);
        let starters = said_by(Sources::STARTER, facts.program, starts).into_iter();
        order.starters = starters
            .filter_map(|starter| order.place_of(starter))
            .collect();
        order.starters.sort_unstable();
        order
    }

    /// The place of a function, where that is no stub.
    pub fn place_of(&self, function: u32) -> Option<u32> {
        let place = self.places[function as usize];
        ((place as usize) < self.count).then_some(place)
    }

    /// Sort the functions by their ranks.
    fn by(ranks: &[u32]) -> Self {
        let mut functions: Vec<u32> = (0..ranks.len() as u32).collect();
        functions.sort_by_key(|function| ranks[*function as usize]);
        let mut places = vec![0; ranks.len()];
        for (place, function) in (0..).zip(&functions) {
            places[*function as usize] = place;
        }
        Self {
            functions,
            places,
            count: ranks.iter().filter(|rank| **rank != STUB).count(),
            begins: vec![false; ranks.len()],
            starters: Vec::new(),
        }
    }

    /// Mark where an object file begins: after the last entry of another, and
    /// where the stubs do.
    fn mark(&mut self, entries: &[Entry]) {
        let last = entries.iter().filter(|entry| entry.last);
        let next = last.map(|entry| self.places[entry.function as usize] as usize + 1);
        for place in next.chain([self.count]) {
            if let Some(begins) = self.begins.get_mut(place) {
                *begins = true;
            }
        }
    }
}

/// The functions that a program has from this source.
fn said_by(source: Sources, program: &Program<'_>, starts: &Starts<'_>) -> Vec<u32> {
    let functions = program.functions().iter();
    let said = functions.filter(|start| start.said_by.has(source));
    said.filter_map(|start| starts.number_at(start.address))
        .collect()
}

fn entries(program: &Program<'_>, starts: &Starts<'_>) -> Vec<Entry> {
    let mut entries: Vec<Entry> = Vec::new();
    for entry in program.unwound() {
        if let Some(function) = starts.number_at(entry.start) {
            entries.push(Entry {
                function,
                shared: entry.shared,
                last: entry.last,
            });
        } else if let Some(before) = entries.last_mut() {
            // A part of a function comes after it, and can be the last of its
            // object file.
            before.last |= entry.last;
        }
    }
    entries
}

/// What the functions are sorted by: their places in the table. One that is
/// not in it stays behind the one before it in memory.
fn ranks(entries: &[Entry], functions: usize) -> Vec<u32> {
    let mut ranks = vec![0; functions];
    if is_sorted(entries) {
        return ranks;
    }
    for (rank, entry) in (1..).zip(entries) {
        ranks[entry.function as usize] = rank;
    }
    let mut before = 0;
    for rank in &mut ranks {
        if *rank == 0 {
            *rank = before;
        }
        before = *rank;
    }
    ranks
}

/// Whether a linker sorted the table: then nearly all entries that share a
/// part go upwards in memory.
fn is_sorted(entries: &[Entry]) -> bool {
    let mut before = FxHashMap::default();
    let down = entries.iter().filter(|entry| {
        let before = before.insert(entry.shared, entry.function);
        before.is_some_and(|before| entry.function < before)
    });
    down.count() * 100 < entries.len()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::CORPUS;

    /// A table with these functions, each with the part it shares.
    fn table(entries: &[(u32, usize)]) -> Vec<Entry> {
        let entry = |(function, shared): &(u32, usize)| Entry {
            function: *function,
            shared: *shared,
            last: function.is_multiple_of(2),
        };
        entries.iter().map(entry).collect()
    }

    #[test]
    fn functions_stand_as_in_the_table() {
        // The third and the last are not in it.
        let table = table(&[(3, 0), (0, 0), (4, 0), (1, 0)]);
        let mut order = Order::by(&ranks(&table, 6));
        assert_eq!(order.functions, [3, 0, 4, 5, 1, 2]);
        assert_eq!(order.places, [1, 4, 5, 0, 2, 3]);
        order.mark(&table);
        assert_eq!(order.begins, [false, false, true, true, false, false]);
    }

    #[test]
    fn a_table_that_was_sorted_says_nothing_of_the_order() {
        let table = table(&[(0, 7), (2, 7), (5, 7), (1, 3), (3, 3), (4, 3)]);
        assert_eq!(ranks(&table, 6), [0; 6]);
    }

    #[test]
    fn a_part_that_is_last_ends_the_file_of_its_function() {
        let bytes = std::fs::read(format!("{CORPUS}/elf-x86_64/basic.static")).unwrap();
        let program = Program::read(&bytes).unwrap();
        let functions = program.functions().iter().map(|start| start.address);
        let mut functions: Vec<u64> = functions.collect();
        let all = entries(&program, &Starts::new(&functions));
        let is_end = |two: &[Entry]| !two[0].last && two[1].last;
        let before = all.windows(2).position(is_end).unwrap();
        functions.remove(all[before + 1].function as usize);
        let fewer = entries(&program, &Starts::new(&functions));
        assert!(fewer[before].last && fewer.len() == all.len() - 1);
    }

    #[test]
    fn stubs_stand_at_the_end_and_begin_a_file() {
        let mut order = Order::by(&[0, STUB, 0, STUB, 0]);
        order.mark(&[]);
        assert_eq!(
            (&order.functions[..], order.count),
            (&[0, 2, 4, 1, 3][..], 3)
        );
        assert_eq!(order.begins, [false, false, false, true, false]);
        assert_eq!((order.place_of(4), order.place_of(1)), (Some(2), None));
    }
}
