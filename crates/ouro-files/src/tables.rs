//! Links by tables of functions: what a class can do, and lists of functions
//! that are called by number.

use crate::data::{Use, by_address};
use crate::links::{DOWN_TABLE, Found, OTHER_NAME, OWN_TABLE, TABLE, UP_TABLE};
use crate::order::Order;
use crate::pointers::Pointers;
use crate::starts::Starts;

/// How far into a table a function is looked for.
const LONGEST: u64 = 1024;

/// The tables of a program: each address of the data that holds the start of a
/// function, and the place of that function.
pub(crate) struct Tables {
    /// How many bytes an address has.
    word: u64,
    pub slots: Vec<Use>,
    /// The places of those that the system calls, from low to high.
    starters: Vec<u32>,
}

impl Tables {
    pub fn of(pointers: &Pointers<'_>, starts: &Starts<'_>, order: &Order) -> Self {
        let slots = pointers.list.iter().filter_map(|(slot, target)| {
            let place = order.place_of(starts.number_at(*target)?)?;
            Some((*slot, place))
        });
        Self {
            word: pointers.word as u64,
            slots: slots.collect(),
            starters: order.starters.clone(),
        }
    }

    /// Link the functions that follow each other in a table, the last one of a
    /// table and the first of the next, and each to who uses one of its tables.
    pub fn join(&self, uses: &[Use], found: &mut Found) {
        for slots in self.slots.windows(2) {
            let ((slot, one), (next, other)) = (slots[0], slots[1]);
            let row = match next - slot {
                _ if self.start_two_files(one, other) => OTHER_NAME,
                apart if apart <= self.word => TABLE,
                apart if apart >= 50 * self.word => continue,
                _ if one < other => UP_TABLE,
                _ => DOWN_TABLE,
            };
            found.join(row, one, other);
        }
        self.join_users(uses, found);
    }

    /// Whether these functions run before `main`, each for a file of its own. A
    /// compiler makes one such function for all that a file has to do then. Only
    /// the file that is a part of every program has two, next to each other.
    fn start_two_files(&self, one: u32, other: u32) -> bool {
        let is_starter = |place| self.starters.binary_search(&place).is_ok();
        one.abs_diff(other) > 1 && is_starter(one) && is_starter(other)
    }

    /// Link each function to the nearest user of all tables that it is in. The
    /// table of a class also has what the class takes over from others, so a
    /// function can be in many. A link for each of them would say one thing
    /// many times, and hold the files of a whole family of classes together.
    fn join_users(&self, uses: &[Use], found: &mut Found) {
        let mut tables = by_address(uses).peekable();
        let mut table: &[Use] = &[];
        let mut nearest = vec![None; found.few.len()];
        for (slot, place) in &self.slots {
            while let Some(next) = tables.next_if(|next| next[0].0 <= *slot) {
                table = next;
            }
            let known = &mut nearest[*place as usize];
            let users = [*known, nearest_user(table, *slot, *place)].into_iter();
            *known = users.flatten().min_by_key(|user| user.abs_diff(*place));
        }
        for (_, place) in &self.slots {
            if let Some(user) = nearest[*place as usize].take() {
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Facts;
    use crate::tests::{CONSTANTS, CORPUS, made, starts};
    use ouro_program::Program;

    /// The links of a program with these words among its constants: each the
    /// start of a function, or none. These functions use the first address.
    fn links(words: &[Option<usize>], users: &[u32]) -> Vec<(u32, u32, usize)> {
        let uses: Vec<Use> = users.iter().map(|user| (CONSTANTS, *user)).collect();
        links_of(words, &uses)
    }

    /// The same, for functions that use any of the addresses.
    fn links_of(words: &[Option<usize>], uses: &[Use]) -> Vec<(u32, u32, usize)> {
        let sorted = starts(100);
        let words = words.iter().map(|word| word.map_or(1, |word| sorted[word]));
        let constants: Vec<u8> = words.flat_map(u64::to_le_bytes).collect();
        let bytes = made(100, &constants);
        let mut found = Found::new(100);
        tables(&bytes, &sorted).join(uses, &mut found);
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
        let order = Order::of(&facts, &starts);
        Tables::of(&Pointers::of(&facts), &starts, &order)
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
    fn a_function_of_many_tables_is_linked_to_one_user_only() {
        let tables = [Some(50), None, Some(50)];
        for users in [[40, 53], [53, 40]] {
            let uses = [(CONSTANTS, users[0]), (CONSTANTS + 16, users[1])];
            assert_eq!(links_of(&tables, &uses), [(50, 53, OWN_TABLE)]);
        }
    }

    #[test]
    fn functions_that_run_before_main_are_of_two_files() {
        let tables = Tables {
            word: 8,
            slots: vec![(0, 4), (8, 3), (16, 9), (24, 20), (32, 30)],
            starters: vec![3, 4, 9, 20],
        };
        let mut found = Found::new(100);
        tables.join(&[], &mut found);
        let wanted = [
            // Every program has these two.
            (3, 4, TABLE),
            (3, 9, OTHER_NAME),
            (9, 20, OTHER_NAME),
            (20, 30, TABLE),
        ];
        assert_eq!(found.told(), wanted);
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
        // The system calls both.
        let is_starter = |(_, place): &Use| tables.starters.contains(place);
        assert!(tables.slots.iter().all(is_starter));
    }
}
