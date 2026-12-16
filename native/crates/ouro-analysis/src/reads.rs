//! What a place holds: `value`, `_fixed` and `_load` of `analysis/vsa.py`.

use std::collections::BTreeSet;
use std::rc::Rc;

use ouro_sleigh::pcode::{CONST_SPACE, Varnode};

use crate::Stop;
use crate::state::{Key, State};
use crate::value_set::{EXACT, Plain, ValueSet, bits_of, fits};
use crate::vsa::{Program, ValueSets};

/// The Python fails when it looks up the byte order of such a space.
const NO_SUCH_SPACE: Stop = Stop("a place in a space the language does not have");

fn plain(set: Plain) -> Rc<ValueSet> {
    Rc::new(ValueSet::Plain(set))
}

impl<P: Program> ValueSets<'_, P> {
    /// What `varnode` can hold in `state`, where that is known: `value`.
    pub(crate) fn value(
        &mut self,
        state: &State,
        varnode: &Varnode,
    ) -> Result<Option<Rc<ValueSet>>, Stop> {
        let bits = bits_of(varnode.size)?;
        if varnode.space == CONST_SPACE {
            return Plain::one(u128::from(varnode.offset), bits).map(|one| Some(plain(one)));
        }
        let key = Key::of(varnode);
        if let Some(found) = state.values.get(&key) {
            return Ok(Some(Rc::clone(found)));
        }
        if varnode.space == self.told.ram {
            return self.fixed(varnode.offset, varnode.size);
        }
        if state.values.is_empty() {
            return Ok(None);
        }
        let big = self.told.bigendian.get(varnode.space as usize);
        let little = !*big.ok_or(NO_SUCH_SPACE)?;
        // The low part of a wider place that holds small numbers.
        for (other, wide) in &state.values {
            let ValueSet::Plain(wide) = &**wide else {
                continue;
            };
            let over = other.space == key.space && other.offset == key.offset;
            if over && other.size > key.size && little && fits(wide.high, bits) {
                let low = match &wide.members {
                    Some(members) => Some(Plain::of(members.to_vec(), bits)?),
                    None => Plain::span(bits, wide.stride, Some(wide.low), Some(wide.high))?,
                };
                return Ok(low.map(plain));
            }
        }
        Ok(None)
    }

    /// The number the program's file fixes for the `size` bytes at
    /// `address`, as a set: `_fixed`. The program is asked once of a place.
    fn fixed(&mut self, address: u64, size: u32) -> Result<Option<Rc<ValueSet>>, Stop> {
        if let Some(known) = self.fixed.get(&(address, size)) {
            return Ok(known.clone());
        }
        let found = match self.program.fixed(address, size)? {
            Some(number) => Some(plain(Plain::one(number, bits_of(size)?)?)),
            None => None,
        };
        self.fixed.insert((address, size), found.clone());
        Ok(found)
    }

    /// What `size` bytes read through `address` can hold: `_load`.
    pub(crate) fn load(
        &mut self,
        state: &State,
        address: &ValueSet,
        size: u32,
    ) -> Result<Option<Rc<ValueSet>>, Stop> {
        let places = match address {
            ValueSet::Stack(stack) => {
                let Some(offset) = stack.single() else {
                    return Ok(None);
                };
                return Ok(state.values.get(&Key::slot(offset, size)?).cloned());
            }
            ValueSet::Plain(plain) => match &plain.members {
                Some(places) => places,
                None => return Ok(None),
            },
        };
        let mut found = BTreeSet::new();
        for &place in places.iter() {
            let key = Key::memory(self.told.ram, place, size)?;
            let one = match state.values.get(&key) {
                Some(one) => Some(Rc::clone(one)),
                // The key holds the address, so 64 bits do.
                None => self.fixed(place as u64, size)?,
            };
            let Some(ValueSet::Plain(one)) = one.as_deref() else {
                return Ok(None);
            };
            let Some(members) = &one.members else {
                return Ok(None);
            };
            found.extend(members.iter().copied());
            if found.len() > EXACT {
                return Ok(None);
            }
        }
        let all = Plain::of(found.into_iter().collect(), bits_of(size)?)?;
        Ok(Some(plain(all)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::TOO_WIDE;
    use crate::state::FAR;
    use crate::testing::{
        Table, constant, interval, memory, numbers, offsets, register, sets, told, wide_register,
    };

    fn state_of(held: &[(Varnode, Rc<ValueSet>)]) -> State {
        let mut state = State::default();
        for (varnode, set) in held {
            state.set(Key::of(varnode), Some(Rc::clone(set)));
        }
        state
    }

    #[test]
    fn a_constant_holds_its_number_at_its_width() {
        let (told, mut table) = (told(), Table::default());
        let mut sets = sets(&told, &mut table);
        let read = sets.value(&State::default(), &constant(7, 4));
        assert_eq!(read, Ok(Some(numbers(&[7], 32))));
        assert_eq!(
            sets.value(&State::default(), &constant(7, 17)),
            Err(TOO_WIDE)
        );
    }

    #[test]
    fn a_place_holds_what_the_state_says_before_what_the_file_does() {
        let (told, mut table) = (told(), Table::default());
        table.fixed.insert((0x1000, 4), Some(9));
        let mut sets = sets(&told, &mut table);
        let cell = memory(0x1000, 4);
        let state = state_of(&[(cell, numbers(&[1, 2], 32))]);
        assert_eq!(sets.value(&state, &cell), Ok(Some(numbers(&[1, 2], 32))));
        assert_eq!(
            sets.value(&State::default(), &cell),
            Ok(Some(numbers(&[9], 32)))
        );
        assert_eq!(sets.value(&State::default(), &memory(0x2000, 4)), Ok(None));
        // A register is no place of the file's.
        assert_eq!(
            sets.value(&State::default(), &register(0x1000, 4)),
            Ok(None)
        );
        assert_eq!(table.asked, [(0x1000, 4), (0x2000, 4)]);
    }

    #[test]
    fn the_file_is_asked_once_of_a_place() {
        let (told, mut table) = (told(), Table::default());
        table.fixed.insert((0x1000, 4), Some(9));
        let mut sets = sets(&told, &mut table);
        for _ in 0..3 {
            let nothing = State::default();
            assert_eq!(
                sets.value(&nothing, &memory(0x1000, 4)),
                Ok(Some(numbers(&[9], 32)))
            );
            assert_eq!(sets.value(&nothing, &memory(0x2000, 4)), Ok(None));
            assert_eq!(sets.value(&nothing, &memory(0x1000, 8)), Ok(None));
        }
        assert_eq!(table.asked, [(0x1000, 4), (0x2000, 4), (0x1000, 8)]);
    }

    #[test]
    fn what_the_file_fixes_must_be_a_number_the_twin_holds() {
        let (told, mut table) = (told(), Table::default());
        table.fixed.insert((0x1000, 32), Some(0));
        table.fixed.insert((0x2000, 32), None);
        let mut sets = sets(&told, &mut table);
        assert_eq!(
            sets.value(&State::default(), &memory(0x1000, 32)),
            Err(TOO_WIDE)
        );
        assert_eq!(sets.value(&State::default(), &memory(0x2000, 32)), Ok(None));
    }

    #[test]
    fn the_low_part_of_a_wider_place_that_holds_small_numbers() {
        let (told, mut table) = (told(), Table::default());
        let mut sets = sets(&told, &mut table);
        let state = state_of(&[
            (register(8, 8), numbers(&[1], 64)),
            (register(0, 8), numbers(&[3, 300], 64)),
        ]);
        // 300 does not fit one byte, and fits two.
        assert_eq!(sets.value(&state, &register(0, 1)), Ok(None));
        assert_eq!(
            sets.value(&state, &register(0, 2)),
            Ok(Some(numbers(&[3, 300], 16)))
        );
        // Nothing is known of a part that starts elsewhere, or of a wider place.
        assert_eq!(sets.value(&state, &register(1, 2)), Ok(None));
        assert_eq!(sets.value(&state, &register(8, 16)), Ok(None));
        let state = state_of(&[(register(0, 8), interval(64, 4, 0, 8000))]);
        assert_eq!(
            sets.value(&state, &register(0, 4)),
            Ok(Some(interval(32, 4, 0, 8000)))
        );
        assert_eq!(sets.value(&state, &register(0, 1)), Ok(None));
    }

    #[test]
    fn the_first_wider_place_is_the_one_whose_low_part_is_read() {
        let (told, mut table) = (told(), Table::default());
        let mut sets = sets(&told, &mut table);
        // Two places over one another cannot both be written through
        // `set`, which spoils the other; a narrowing can leave them so.
        let mut state = State::default();
        state
            .values
            .insert(Key::of(&register(0, 16)), numbers(&[5], 128));
        state
            .values
            .insert(Key::of(&register(0, 8)), numbers(&[6], 64));
        assert_eq!(
            sets.value(&state, &register(0, 4)),
            Ok(Some(numbers(&[5], 32)))
        );
        state.values.swap_indices(0, 1);
        assert_eq!(
            sets.value(&state, &register(0, 4)),
            Ok(Some(numbers(&[6], 32)))
        );
    }

    #[test]
    fn no_low_part_is_read_of_a_stack_address_or_with_the_high_byte_first() {
        let (told, mut table) = (told(), Table::default());
        let mut sets = sets(&told, &mut table);
        let state = state_of(&[(register(0, 8), offsets(&[0]))]);
        assert_eq!(sets.value(&state, &register(0, 4)), Ok(None));
        let state = state_of(&[(wide_register(0, 8), numbers(&[1], 64))]);
        assert_eq!(sets.value(&state, &wide_register(0, 4)), Ok(None));
        // The byte order of a space the language does not have cannot be
        // asked, and is asked only once there is a place to look at.
        let mut nowhere = register(0, 4);
        nowhere.space = 99;
        assert_eq!(sets.value(&state, &nowhere), Err(NO_SUCH_SPACE));
        assert_eq!(sets.value(&State::default(), &nowhere), Ok(None));
    }

    #[test]
    fn a_load_through_one_stack_address_reads_its_slot() {
        let (told, mut table) = (told(), Table::default());
        let mut sets = sets(&told, &mut table);
        let mut state = State::default();
        state.set(Key::slot(-8, 4).expect("a slot"), Some(numbers(&[5], 32)));
        assert_eq!(
            sets.load(&state, &offsets(&[-8]), 4),
            Ok(Some(numbers(&[5], 32)))
        );
        assert_eq!(sets.load(&state, &offsets(&[-8]), 8), Ok(None));
        assert_eq!(sets.load(&state, &offsets(&[-16]), 4), Ok(None));
        assert_eq!(sets.load(&state, &offsets(&[-8, -16]), 4), Ok(None));
        // Nor is the first of two addresses read when it is the one with a slot.
        assert_eq!(sets.load(&state, &offsets(&[-8, 0]), 4), Ok(None));
        let far = offsets(&[i128::from(i64::MAX) + 1]);
        assert_eq!(sets.load(&state, &far, 4), Err(FAR));
    }

    #[test]
    fn a_load_through_listed_addresses_reads_them_all() {
        let (told, mut table) = (told(), Table::default());
        table.fixed.insert((0x1000, 4), Some(9));
        table.fixed.insert((0x1004, 4), Some(7));
        let mut sets = sets(&told, &mut table);
        let state = state_of(&[(memory(0x1008, 4), numbers(&[1, 9], 32))]);
        let through = numbers(&[0x1000, 0x1004, 0x1008], 64);
        assert_eq!(
            sets.load(&state, &through, 4),
            Ok(Some(numbers(&[1, 7, 9], 32)))
        );
        // One place nothing is known of, and nothing is known of the load.
        let further = numbers(&[0x1000, 0x100C], 64);
        assert_eq!(sets.load(&state, &further, 4), Ok(None));
        assert_eq!(
            sets.load(&state, &interval(64, 4, 0x1000, 0x9000), 4),
            Ok(None)
        );
    }

    #[test]
    fn a_load_of_an_interval_or_a_stack_address_or_too_many_is_not_known() {
        let (told, mut table) = (told(), Table::default());
        let mut sets = sets(&told, &mut table);
        let through = numbers(&[0x1000, 0x1008], 64);
        let held = |set: Rc<ValueSet>| {
            state_of(&[
                (memory(0x1000, 4), numbers(&[1], 32)),
                (memory(0x1008, 4), set),
            ])
        };
        let state = held(interval(32, 1, 0, 5000));
        assert_eq!(sets.load(&state, &through, 4), Ok(None));
        let state = held(offsets(&[0]));
        assert_eq!(sets.load(&state, &through, 4), Ok(None));
        let most: Vec<u128> = (1..=1024).collect();
        let state = held(numbers(&most, 32));
        assert!(sets.load(&state, &through, 4).expect("no stop").is_some());
        let more: Vec<u128> = (2..=1025).collect();
        let state = held(numbers(&more, 32));
        assert_eq!(sets.load(&state, &through, 4), Ok(None));
    }

    #[test]
    fn a_load_from_an_address_out_of_reach_stops_once_it_is_reached() {
        let (told, mut table) = (told(), Table::default());
        let mut sets = sets(&told, &mut table);
        let through = numbers(&[0x1000, u128::from(u64::MAX) + 1], 128);
        // The first place is not known, so the second is never looked at.
        assert_eq!(sets.load(&State::default(), &through, 4), Ok(None));
        let state = state_of(&[(memory(0x1000, 4), numbers(&[1], 32))]);
        assert_eq!(sets.load(&state, &through, 4), Err(FAR));
        // A load wider than the twin's numbers stops when its set would be made.
        let state = state_of(&[(memory(0x1000, 32), numbers(&[1], 64))]);
        assert_eq!(
            sets.load(&state, &numbers(&[0x1000], 64), 32),
            Err(TOO_WIDE)
        );
    }
}
