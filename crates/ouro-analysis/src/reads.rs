//! What a place holds: a constant, a register, some bytes of memory, or what
//! is read through an address.

use std::collections::BTreeSet;
use std::rc::Rc;

use ouro_sleigh::pcode::{CONST_SPACE, Varnode};

use crate::Stop;
use crate::state::{Key, State};
use crate::value_set::{EXACT, Plain, ValueSet, WIDEST, bits_of, fits};
use crate::vsa::{Program, ValueSets};

fn plain(set: Plain) -> Rc<ValueSet> {
    Rc::new(ValueSet::Plain(set))
}

impl<P: Program> ValueSets<'_, P> {
    /// What `varnode` can hold in `state`, where that is known.
    pub(crate) fn value(
        &mut self,
        state: &State,
        varnode: &Varnode,
    ) -> Result<Option<Rc<ValueSet>>, Stop> {
        if varnode.space == CONST_SPACE {
            let bits = bits_of(varnode.size);
            let one = bits.and_then(|bits| Plain::one(varnode.offset.into(), bits));
            return Ok(one.map(plain));
        }
        let key = Key::of(varnode);
        if let Some(found) = state.values.get(&key) {
            return Ok(Some(Rc::clone(found)));
        }
        if varnode.space == self.told.ram {
            return self.fixed(varnode.offset, varnode.size);
        }
        Ok(self.low_part(state, &key).map(plain))
    }

    /// What `key` holds as the low part of a wider place that holds small
    /// numbers. The first such place in the state's order is the one read.
    fn low_part(&self, state: &State, key: &Key) -> Option<Plain> {
        if *self.told.bigendian.get(key.space as usize)? {
            return None;
        }
        let bits = bits_of(key.size)?;
        let wide = state.values.iter().find_map(|(other, wide)| {
            let over = other.space == key.space && other.offset == key.offset;
            match &**wide {
                ValueSet::Plain(wide) if over && other.size > key.size => {
                    fits(wide.high, bits).then_some(wide)
                }
                _ => None,
            }
        });
        let wide = wide?;
        match &wide.members {
            Some(members) => Plain::of(members.to_vec(), bits),
            None => Plain::span(bits, wide.stride, Some(wide.low), Some(wide.high)),
        }
    }

    /// The number the program's file fixes for the `size` bytes at
    /// `address`, as a set. The program is asked once of a place, and never
    /// for a number there is no room for.
    fn fixed(&mut self, address: u64, size: u32) -> Result<Option<Rc<ValueSet>>, Stop> {
        let Some(bits) = bits_of(size).filter(|bits| *bits <= WIDEST) else {
            return Ok(None);
        };
        if let Some(known) = self.fixed.get(&(address, size)) {
            return Ok(known.clone());
        }
        let number = self.program.fixed(address, size)?;
        let found = number
            .and_then(|number| Plain::one(number, bits))
            .map(plain);
        self.fixed.insert((address, size), found.clone());
        Ok(found)
    }

    /// What `size` bytes read through `address` can hold.
    pub(crate) fn load(
        &mut self,
        state: &State,
        address: &ValueSet,
        size: u32,
    ) -> Result<Option<Rc<ValueSet>>, Stop> {
        if let ValueSet::Stack(stack) = address {
            let slot = stack.single().and_then(|offset| Key::slot(offset, size));
            return Ok(slot.and_then(|slot| state.values.get(&slot).cloned()));
        }
        let place = |at: &u128| Key::memory(self.told.ram, *at, size);
        let places = address
            .listed()
            .and_then(|all| all.iter().map(place).collect::<Option<Vec<_>>>());
        let Some(places) = places else {
            return Ok(None);
        };
        let found = self.numbers_in(state, places)?;
        let all = found.and_then(|found| Plain::of(found, bits_of(size)?));
        Ok(all.map(plain))
    }

    /// Every number that one of these places in memory can hold, where each
    /// lists its own and they are not too many together.
    fn numbers_in(&mut self, state: &State, places: Vec<Key>) -> Result<Option<Vec<u128>>, Stop> {
        let mut found = BTreeSet::new();
        for place in places {
            let one = match state.values.get(&place) {
                Some(one) => Some(Rc::clone(one)),
                // The key holds an address, so 64 bits do.
                None => self.fixed(place.offset as u64, place.size)?,
            };
            let Some(listed) = one.as_deref().and_then(ValueSet::listed) else {
                return Ok(None);
            };
            found.extend(listed.iter().copied());
            if found.len() > EXACT {
                return Ok(None);
            }
        }
        Ok(Some(found.into_iter().collect()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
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
        assert_eq!(sets.value(&State::default(), &constant(7, 17)), Ok(None));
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
    fn the_file_is_not_asked_for_a_number_there_is_no_room_for() {
        let (told, mut table) = (told(), Table::default());
        table.fixed.insert((0x1000, 16), Some(u128::MAX));
        table.fixed.insert((0x1000, 17), Some(0));
        let mut sets = sets(&told, &mut table);
        let read = sets.value(&State::default(), &memory(0x1000, 16));
        assert_eq!(read, Ok(Some(numbers(&[u128::MAX], 128))));
        for size in [17, 32, u32::MAX] {
            let read = sets.value(&State::default(), &memory(0x1000, size));
            assert_eq!(read, Ok(None));
        }
        assert_eq!(table.asked, [(0x1000, 16)]);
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
        // Nor of a space the language does not have, whose byte order
        // nobody can say.
        let mut nowhere = register(0, 4);
        nowhere.space = 99;
        let mut whole = register(0, 8);
        whole.space = 99;
        let state = state_of(&[(whole, numbers(&[1], 64))]);
        assert_eq!(sets.value(&state, &nowhere), Ok(None));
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
        assert_eq!(sets.load(&state, &far, 4), Ok(None));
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
    fn a_load_from_an_address_out_of_reach_is_not_known() {
        let (told, mut table) = (told(), Table::default());
        let mut sets = sets(&told, &mut table);
        let through = numbers(&[0x1000, u128::from(u64::MAX) + 1], 128);
        let state = state_of(&[(memory(0x1000, 4), numbers(&[1], 32))]);
        assert_eq!(sets.load(&state, &through, 4), Ok(None));
        // Nor is one wider than a number.
        let state = state_of(&[(memory(0x1000, 32), numbers(&[1], 64))]);
        assert_eq!(sets.load(&state, &numbers(&[0x1000], 64), 32), Ok(None));
    }
}
