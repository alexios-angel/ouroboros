//! Links by tables of functions: what a class can do, and lists of functions
//! that are called by number.
//!
//! The table of a class also has what the class takes over from others, so a
//! function can be in the tables of a whole family of classes. One of them is
//! its home: the table of its own class. What makes an object of a class uses
//! that table and stands in the file of the class, so the home is the table
//! whose user is the nearest.

use crate::data::{Use, by_address};
use crate::links::{DOWN_TABLE, Found, OTHER_NAME, OTHER_TABLE, OWN_TABLE, TABLE, UP_TABLE};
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

/// A function in a table.
#[derive(Clone, Copy)]
struct Member {
    slot: u64,
    place: u32,
    /// Which table of the program it is, from low to high.
    table: u32,
    /// The nearest to the function of those who use the table.
    user: Option<u32>,
}

impl Member {
    /// How far the user of the table is from the function.
    fn far(&self) -> u32 {
        self.user.map_or(u32::MAX, |user| user.abs_diff(self.place))
    }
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

    /// Add all links that the tables tell of.
    pub fn join(&self, uses: &[Use], found: &mut Found) {
        let members = self.at_home(uses, found.few.len());
        self.join_members(&members, found);
        part(members, found);
    }

    /// The functions in the tables that are their homes, by their slots. So
    /// many functions there are in all.
    fn at_home(&self, uses: &[Use], functions: usize) -> Vec<Member> {
        let mut members = self.members(uses);
        let mut homes = vec![(u32::MAX, u32::MAX); functions];
        for member in &members {
            let home = &mut homes[member.place as usize];
            *home = (*home).min((member.far(), member.table));
        }
        members.retain(|member| homes[member.place as usize].1 == member.table);
        members
    }

    /// The function of each slot, and its table. One begins behind a gap, and
    /// wherever somebody uses the address of a slot.
    fn members(&self, uses: &[Use]) -> Vec<Member> {
        let mut used = by_address(uses).peekable();
        let mut users: &[Use] = &[];
        let (mut table, mut before) = (0, 0);
        let members = self.slots.iter().map(|&(slot, place)| {
            let mut is_new = slot - before > self.word;
            while let Some(next) = used.next_if(|next| next[0].0 <= slot) {
                is_new |= next[0].0 == slot;
                users = next;
            }
            table += u32::from(is_new);
            before = slot;
            let user = nearest_user(users, slot, place);
            Member {
                slot,
                place,
                table,
                user,
            }
        });
        members.collect()
    }

    /// Link those that are at home in one table, the last one of a table and
    /// the first of the next, and each to who uses its home. A link for each
    /// of its tables would say one thing many times, and hold the files of a
    /// whole family of classes together.
    fn join_members(&self, members: &[Member], found: &mut Found) {
        for pair in members.windows(2) {
            let (one, other) = (pair[0], pair[1]);
            let row = match other.slot - one.slot {
                _ if self.start_two_files(one.place, other.place) => OTHER_NAME,
                _ if one.table == other.table => TABLE,
                apart if apart >= 50 * self.word => continue,
                _ if one.place < other.place => UP_TABLE,
                _ => DOWN_TABLE,
            };
            found.join(row, one.place, other.place);
        }
        for member in members {
            if let Some(user) = member.user {
                found.join(OWN_TABLE, user, member.place);
            }
        }
    }

    /// Whether these functions run before `main`, each for a file of its own. A
    /// compiler makes one such function for all that a file has to do then. Only
    /// the file that is a part of every program has two, next to each other.
    fn start_two_files(&self, one: u32, other: u32) -> bool {
        let is_starter = |place| self.starters.binary_search(&place).is_ok();
        one.abs_diff(other) > 1 && is_starter(one) && is_starter(other)
    }
}

/// Link the functions that follow each other in the program and are at home in
/// two tables. A class is seldom written in two files, so where one class ends
/// and another begins, a file can end too.
fn part(mut members: Vec<Member>, found: &mut Found) {
    // Where nobody uses the table, it is not sure to be the home.
    members.retain(|member| member.user.is_some());
    members.sort_unstable_by_key(|member| member.place);
    for pair in members.windows(2) {
        if pair[0].table != pair[1].table {
            found.join(OTHER_TABLE, pair[0].place, pair[1].place);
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
        let mut found = Found::new(100);
        let tables = tables_of(words);
        tables.join_members(&tables.at_home(uses, 100), &mut found);
        found.told()
    }

    fn tables_of(words: &[Option<usize>]) -> Tables {
        let sorted = starts(100);
        let words = words.iter().map(|word| word.map_or(1, |word| sorted[word]));
        let constants: Vec<u8> = words.flat_map(u64::to_le_bytes).collect();
        tables(&made(100, &constants), &sorted)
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

    /// A table that nobody uses, that of a class, and that of another which
    /// takes the function in its middle over from the first.
    const FAMILY: [Option<usize>; 9] = [
        Some(30),
        None,
        Some(10),
        Some(11),
        None,
        None,
        Some(41),
        Some(10),
        Some(43),
    ];
    const MAKERS: [Use; 2] = [(CONSTANTS + 16, 12), (CONSTANTS + 48, 42)];

    #[test]
    fn a_function_is_at_home_in_the_table_of_its_own_class() {
        let wanted = [
            (10, 30, DOWN_TABLE),
            (10, 11, TABLE),
            (11, 41, UP_TABLE),
            (41, 43, TABLE),
            (10, 12, OWN_TABLE),
            (11, 12, OWN_TABLE),
            (41, 42, OWN_TABLE),
            (42, 43, OWN_TABLE),
        ];
        assert_eq!(links_of(&FAMILY, &MAKERS), wanted);
    }

    #[test]
    fn functions_of_two_classes_are_told_apart() {
        let mut found = Found::new(100);
        tables_of(&FAMILY).join(&MAKERS, &mut found);
        let told = found.told().into_iter();
        let told = told.filter(|(.., row)| *row == OTHER_TABLE);
        // The one of the table that nobody uses is left out.
        assert_eq!(told.collect::<Vec<_>>(), [(11, 41, OTHER_TABLE)]);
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
