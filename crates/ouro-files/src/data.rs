//! Links by the data that functions use.
//!
//! Two functions that use the same address have to do with each other. And a
//! compiler puts the data of a file into it in the order in which the
//! functions use it, so data that follows each other is of functions that do.

use ouro_program::Segment;

use crate::Facts;
use crate::links::{CONSTANT, DATA, DOWN, Found, UP};
use crate::order::Order;

/// An address that a function uses, and the place of that function.
pub(crate) type Use = (u64, u32);

/// All that functions use, from low to high.
pub(crate) fn uses(facts: &Facts<'_>, order: &Order) -> Vec<Use> {
    let refers = facts.refers.iter();
    let uses =
        refers.filter_map(|(function, address)| Some((*address, order.place_of(*function)?)));
    let mut uses: Vec<Use> = uses.collect();
    uses.sort_unstable();
    uses
}

/// The users of each address.
pub(crate) fn by_address(uses: &[Use]) -> impl Iterator<Item = &[Use]> {
    uses.chunk_by(|one, other| one.0 == other.0)
}

/// What kind of data an address has. Constants and tables of jumps stand in
/// the same memory, but a compiler puts each of the two in a row of its own.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Debug)]
enum Kind {
    Code,
    /// Data that the loader changes, and then nobody.
    Sealed,
    Data,
    /// Data that is zero at first: the file has no bytes for it.
    Zero,
    Constant,
    Jumps,
}

impl Kind {
    fn of(segment: &Segment<'_>) -> Self {
        match segment {
            segment if segment.executable => Self::Code,
            segment if segment.sealed => Self::Sealed,
            segment if !segment.writable => Self::Constant,
            segment if segment.bytes.is_empty() => Self::Zero,
            _ => Self::Data,
        }
    }

    /// The row for data of this kind behind data of the other.
    const fn after(self, before: Self) -> usize {
        match (before, self) {
            (Self::Jumps, Self::Constant) => 6,
            (Self::Constant, Self::Jumps) => 7,
            _ => self as usize,
        }
    }
}

/// An address that few functions use, all of them near each other.
struct Item<'a> {
    segment: &'a Segment<'a>,
    kind: Kind,
    first: u32,
    last: u32,
}

/// The data of a program, seen by the functions that use it.
pub(crate) struct Data<'a> {
    pub facts: &'a Facts<'a>,
    pub order: &'a Order,
}

impl<'a> Data<'a> {
    /// Link the functions that use the same data, and those whose data follows
    /// each other.
    pub fn join(&self, uses: &[Use], found: &mut Found) {
        let mut before: Option<Item<'_>> = None;
        for users in by_address(uses) {
            let Some(segment) = self.facts.program.segment_at(users[0].0) else {
                continue;
            };
            let is_constant = Kind::of(segment) == Kind::Constant;
            let row = if is_constant { CONSTANT } else { DATA };
            found.share(row, users.len(), users.iter().map(|(_, place)| *place));
            let Some(item) = self.item(segment, users) else {
                continue;
            };
            if let Some(before) = before {
                item.follow(&before, found);
            }
            before = Some(item);
        }
    }

    fn item(&self, segment: &'a Segment<'a>, users: &[Use]) -> Option<Item<'a>> {
        let (first, last) = (users.first()?.1, users.last()?.1);
        if users.len() > 8 || last - first > 60 {
            return None;
        }
        let mut kind = Kind::of(segment);
        if kind == Kind::Constant
            && users
                .iter()
                .any(|(at, user)| self.is_jumps(segment, *at, *user))
        {
            kind = Kind::Jumps;
        }
        Some(Item {
            segment,
            kind,
            first,
            last,
        })
    }

    /// Whether the numbers at an address lead from there into the function that
    /// uses them. Two are enough to know.
    fn is_jumps(&self, segment: &Segment<'_>, address: u64, user: u32) -> bool {
        let function = self.order.functions[user as usize] as usize;
        let starts = self.facts.starts;
        let end = starts.get(function + 1).copied().unwrap_or(u64::MAX);
        let bytes = segment.bytes.get((address - segment.start) as usize..);
        let numbers = bytes.and_then(|bytes| bytes.first_chunk::<8>());
        numbers.is_some_and(|numbers| {
            let mut numbers = numbers
                .as_chunks::<4>()
                .0
                .iter()
                .copied()
                .map(i32::from_le_bytes);
            numbers.all(|far| {
                (starts[function]..end).contains(&address.wrapping_add_signed(far.into()))
            })
        })
    }
}

impl Item<'_> {
    /// Link the functions of this and of the item before it.
    fn follow(&self, before: &Self, found: &mut Found) {
        if self.segment.start != before.segment.start {
            return;
        }
        let row = self.kind.after(before.kind);
        if before.last < self.first {
            found.join(UP + row, before.last, self.first);
        } else {
            found.join(DOWN + row, self.first, before.last);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::starts::Starts;
    use crate::tests::{CODE, CONSTANTS, SIZE, made, starts};
    use ouro_program::Program;

    /// The links of a program of 100 functions with these constants, which use
    /// data so far into them.
    fn links(constants: &[u8], refers: &[(u32, u64)]) -> Vec<(u32, u32, usize)> {
        let bytes = made(100, constants);
        let refers = refers.iter().map(|(user, at)| (*user, CONSTANTS + at));
        let mut refers: Vec<_> = refers.collect();
        refers.sort_unstable();
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &starts(100),
            calls: &[],
            refers: &refers,
        };
        let order = Order::of(&facts, &Starts::new(facts.starts));
        let data = Data {
            facts: &facts,
            order: &order,
        };
        let mut found = Found::new(100);
        data.join(&uses(&facts, &order), &mut found);
        found.told()
    }

    #[test]
    fn users_of_the_same_data_are_linked() {
        let refers = [(1, 64), (9, 64), (4, 64), (90, 80)];
        let wanted = [(1, 4, CONSTANT + 1), (4, 9, CONSTANT + 1), (9, 90, UP + 4)];
        assert_eq!(links(&[0; 128], &refers), wanted);
    }

    #[test]
    fn data_shows_which_functions_follow_each_other() {
        // The address at 24 has users that are far from each other.
        let refers = [(2, 0), (5, 16), (24, 24), (85, 24), (3, 32), (3, 40)];
        let wanted = [(2, 5, UP + 4), (24, 85, CONSTANT), (3, 5, DOWN + 4)];
        assert_eq!(links(&[0; 128], &refers), wanted);
        let many = (0..9).map(|user| (user, 8));
        let many: Vec<_> = many.chain([(20, 0), (30, 16)]).collect();
        assert_eq!(links(&[0; 128], &many).last(), Some(&(20, 30, UP + 4)));
    }

    #[test]
    fn data_of_two_segments_says_nothing_of_the_order() {
        let bytes = made(100, &[0; 64]);
        let program = Program::read(&bytes).unwrap();
        let item = |segment, place| Item {
            segment,
            kind: Kind::Constant,
            first: place,
            last: place,
        };
        let [code, constants] = program.segments() else {
            panic!("two segments");
        };
        let mut found = Found::new(100);
        item(constants, 3).follow(&item(code, 2), &mut found);
        assert_eq!(found.told(), []);
        item(constants, 3).follow(&item(constants, 2), &mut found);
        assert_eq!(found.told(), [(2, 3, UP + 4)]);
    }

    #[test]
    fn a_table_of_jumps_is_no_common_constant() {
        // Two numbers that lead from their address into a function: to its
        // start, and so far behind it.
        let table = |at: u64, function: u64, far: u32| {
            let start = CODE + function * SIZE;
            let first = start.wrapping_sub(CONSTANTS + at) as u32;
            [first, first + far].map(u32::to_le_bytes).concat()
        };
        let row = |constants: [Vec<u8>; 2]| links(&constants.concat(), &[(2, 0), (12, 8)])[0].2;
        let none = vec![0; 8];
        assert_eq!(row([table(0, 2, 15), none.clone()]), UP + 6);
        assert_eq!(row([none, table(8, 12, 15)]), UP + 7);
        assert_eq!(row([table(0, 2, 15), table(8, 12, 15)]), UP + 5);
        assert_eq!(row([table(0, 2, 16), table(8, 12, 16)]), UP + 4);
    }

    #[test]
    fn each_kind_of_memory_has_its_row() {
        let kind = |letters: &str| {
            let is = |letter| letters.contains(letter);
            let kind = Kind::of(&Segment {
                name: "".into(),
                start: 0,
                size: 8,
                bytes: if is('b') { &[1; 8] } else { &[] },
                readable: true,
                writable: is('w'),
                sealed: is('s'),
                executable: is('x'),
            });
            kind.after(kind)
        };
        let kinds = ["xb", "wsb", "wb", "w", "b", ""].map(kind);
        assert_eq!(kinds, [0, 1, 2, 3, 4, 4]);
    }
}
