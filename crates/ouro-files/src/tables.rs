//! Links by tables of functions: what a class can do, and lists of functions
//! that are called by number.

use crate::Facts;
use crate::data::{Use, by_address};
use crate::links::{DOWN_TABLE, Found, OWN_TABLE, TABLE, UP_TABLE};
use crate::order::Order;
use crate::starts::Starts;

/// How far into a table a function is looked for.
const LONGEST: u64 = 1024;

/// The tables of a program: each address of the data that holds the start of a
/// function, and the place of that function.
pub(crate) struct Tables {
    /// How many bytes an address has.
    word: u64,
    pub slots: Vec<Use>,
}

impl Tables {
    pub fn of(facts: &Facts<'_>, starts: &Starts<'_>, order: &Order) -> Self {
        let is_narrow = facts.program.language().split(':').nth(2) == Some("32");
        let word = if is_narrow { 4 } else { 8 };
        let slot =
            |(slot, target): (u64, u64)| Some((slot, order.place_of(starts.number_at(target)?)?));
        let pointers = facts.program.pointers();
        // A program that always has the same place in memory needs no help of
        // the loader: its pointers are plain numbers.
        let slots = if pointers.len() * 100 < facts.starts.len() {
            numbers(facts, word).filter_map(slot).collect()
        } else {
            pointers.iter().copied().filter_map(slot).collect()
        };
        Self {
            word: word as u64,
            slots,
        }
    }

    /// Link the functions that follow each other in a table, the last one of a
    /// table and the first of the next, and each to who uses the table.
    pub fn join(&self, uses: &[Use], found: &mut Found) {
        for slots in self.slots.windows(2) {
            let ((slot, one), (next, other)) = (slots[0], slots[1]);
            let row = match next - slot {
                apart if apart <= self.word => TABLE,
                apart if apart >= 50 * self.word => continue,
                _ if one < other => UP_TABLE,
                _ => DOWN_TABLE,
            };
            found.join(row, one, other);
        }
        self.join_users(uses, found);
    }

    fn join_users(&self, uses: &[Use], found: &mut Found) {
        let mut tables = by_address(uses).peekable();
        let mut table: &[Use] = &[];
        for (slot, place) in &self.slots {
            while let Some(next) = tables.next_if(|next| next[0].0 <= *slot) {
                table = next;
            }
            if let Some(user) = nearest_user(table, *slot, *place) {
                found.join(OWN_TABLE, user, *place);
            }
        }
    }
}

/// Of those who use the table that a slot is in, the one nearest to the
/// function of the slot.
fn nearest_user(table: &[Use], slot: u64, place: u32) -> Option<u32> {
    let is_near = slot - table.first()?.0 < LONGEST && table.len() <= 30;
    let users = table.iter().map(|(_, user)| *user);
    let others = users.filter(|user| is_near && *user != place);
    others.min_by_key(|user| user.abs_diff(place))
}

/// All numbers in the data that are as wide as an address, and where they are.
fn numbers(facts: &Facts<'_>, word: usize) -> impl Iterator<Item = (u64, u64)> {
    let segments = facts.program.segments().iter();
    let data = segments.filter(|segment| !segment.executable);
    data.flat_map(move |segment| {
        let odd = segment.start.wrapping_neg() as usize % word;
        let words = segment
            .bytes
            .get(odd..)
            .unwrap_or_default()
            .chunks_exact(word);
        words.enumerate().map(move |(at, bytes)| {
            let slot = segment.start.wrapping_add((odd + at * word) as u64);
            let from_high = bytes.iter().rev();
            (
                slot,
                from_high.fold(0, |number, byte| number << 8 | u64::from(*byte)),
            )
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::{CONSTANTS, CORPUS, made, starts};
    use ouro_program::Program;

    /// The links of a program with these words among its constants: each the
    /// start of a function, or none. These functions use the first address.
    fn links(words: &[Option<usize>], users: &[u32]) -> Vec<(u32, u32, usize)> {
        let sorted = starts(100);
        let words = words.iter().map(|word| word.map_or(1, |word| sorted[word]));
        let constants: Vec<u8> = words.flat_map(u64::to_le_bytes).collect();
        let bytes = made(100, &constants);
        let uses: Vec<Use> = users.iter().map(|user| (CONSTANTS, *user)).collect();
        let mut found = Found::new(100);
        tables(&bytes, &sorted).join(&uses, &mut found);
        found.told()
    }

    fn tables(file: &[u8], sorted: &[u64]) -> Tables {
        let facts = Facts {
            program: &Program::read(file).unwrap(),
            starts: sorted,
            calls: &[],
            refers: &[],
        };
        let starts = Starts::new(sorted);
        Tables::of(&facts, &starts, &Order::of(&facts, &starts))
    }

    #[test]
    fn functions_of_a_table_are_linked_to_each_other_and_to_its_user() {
        let mut words = vec![Some(3), Some(4), None, Some(9), None, Some(2)];
        let wanted = [
            (3, 4, TABLE),
            (4, 9, UP_TABLE),
            (2, 9, DOWN_TABLE),
            (3, 7, OWN_TABLE),
            (4, 7, OWN_TABLE),
            (7, 9, OWN_TABLE),
            (2, 7, OWN_TABLE),
        ];
        assert_eq!(links(&words, &[7]), wanted);
        // Too far away to have to do with the others, and with the user.
        words.extend([None; 122]);
        words.push(Some(8));
        assert_eq!(links(&words, &[7]), wanted);
        // As far as it goes.
        words.extend([None; 48]);
        words.push(Some(5));
        assert_eq!(links(&words, &[7])[3], (5, 8, DOWN_TABLE));
    }

    #[test]
    fn a_function_that_uses_its_own_table_is_linked_to_another_that_does() {
        assert_eq!(links(&[Some(7)], &[7, 20]), [(7, 20, OWN_TABLE)]);
        // What so many use says nothing of one of them.
        let users: Vec<u32> = (10..41).collect();
        assert_eq!(links(&[Some(7)], &users[1..]), [(7, 11, OWN_TABLE)]);
        assert_eq!(links(&[Some(7)], &users), []);
    }

    #[test]
    fn the_loader_puts_functions_into_tables_too() {
        let bytes = std::fs::read(format!("{CORPUS}/elf-x86_64/data.O2")).unwrap();
        let program = Program::read(&bytes).unwrap();
        let sorted = program.functions().iter().map(|start| start.address);
        let sorted: Vec<u64> = sorted.collect();
        let tables = tables(&bytes, &sorted);
        // What runs before `main`, and after it.
        let slots = tables.slots.iter();
        let names = slots.map(|(slot, _)| program.pointers().binary_search_by_key(slot, |p| p.0));
        let targets = names.map(|at| program.name_at(program.pointers()[at.unwrap()].1).unwrap());
        assert_eq!(
            targets.collect::<Vec<_>>(),
            ["frame_dummy", "__do_global_dtors_aux"]
        );
        assert_eq!(tables.word, 8);
    }

    #[test]
    fn an_address_can_have_four_bytes() {
        let bytes = std::fs::read(format!("{CORPUS}/elf-i386/stubs.O1")).unwrap();
        assert_eq!(tables(&bytes, &[]).word, 4);
    }

    #[test]
    fn numbers_are_read_where_an_address_can_be() {
        let bytes = made(1, &[1, 0, 0, 0, 2, 0, 0, 0, 3]);
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &[],
            calls: &[],
            refers: &[],
        };
        let read = |word| numbers(&facts, word).collect::<Vec<_>>();
        assert_eq!(read(4), [(CONSTANTS, 1), (CONSTANTS + 4, 2)]);
        assert_eq!(read(8), [(CONSTANTS, 2 << 32 | 1)]);
    }
}
