//! What one operation does to a state: `step`, `_node` and `_remember` of
//! `analysis/vsa.py`.

use std::rc::Rc;

use ouro_sleigh::pcode::{CONST_SPACE, PcodeOp, Varnode};
use smallvec::SmallVec;

use crate::arithmetic::{TOO_MANY, compute};
use crate::graph::Node;
use crate::opcode::{
    BOOL_AND, BOOL_NEGATE, BOOL_OR, BRANCHIND, CALL, CALLIND, CALLOTHER, CBRANCH, COPY, INT_ADD,
    INT_AND, INT_EQUAL, INT_LESS, INT_LESSEQUAL, INT_NOTEQUAL, INT_SLESS, INT_SLESSEQUAL, INT_SUB,
    INT_ZEXT, LOAD, STORE, is_named,
};
use crate::state::{Comparison, FAR, Key, Same, State, Test};
use crate::value_set::{Plain, Single, Stack, ValueSet, bits_of};
use crate::vsa::{Program, ValueSets};
use crate::{Stop, TOO_FEW};

/// The Python fails when it looks up the name of such an operation.
const UNNAMED: Stop = Stop("an operation of a number that names none");
/// The Python fails when it takes such a comparison apart.
const NOT_TWO: Stop = Stop("a comparison of other than two inputs");

/// The input of `op` at `at`, which the Python reads without asking
/// whether it is there.
pub(crate) fn input(op: &PcodeOp, at: usize) -> Result<&Varnode, Stop> {
    op.inputs.get(at).ok_or(TOO_FEW)
}

/// A constant read as a step with a sign, the way the Python reads one:
/// `offset - (1 << bits) if offset >> (bits - 1) else offset`.
pub(crate) fn signed_step(constant: &Varnode) -> i128 {
    let bits = 8 * u64::from(constant.size);
    let offset = i128::from(constant.offset);
    if bits <= 64 && constant.offset >> (bits - 1) != 0 {
        offset - (1 << bits)
    } else {
        offset
    }
}

/// The key of the place a single address names, in the frame or in memory.
/// None when the address is not one address.
fn cell(address: &ValueSet, ram: u32, size: u32) -> Result<Option<Key>, Stop> {
    match address {
        ValueSet::Stack(stack) => stack.single().map(|at| Key::slot(at, size)).transpose(),
        ValueSet::Plain(plain) => plain
            .single()
            .map(|at| Key::memory(ram, at, size))
            .transpose(),
    }
}

impl<P: Program> ValueSets<'_, P> {
    /// The state past `node`, from the state before it: `_node`.
    pub(crate) fn node(&mut self, node: &Node, state: &State) -> Result<State, Stop> {
        let mut state = state.clone();
        self.run(&mut state, &node.ops)?;
        Ok(state)
    }

    /// Take `state` through `ops`. A branch changes nothing.
    pub(crate) fn run(&mut self, state: &mut State, ops: &[PcodeOp]) -> Result<(), Stop> {
        for op in ops {
            if !matches!(op.opcode, CBRANCH | BRANCHIND) {
                self.step(state, op)?;
            }
        }
        Ok(())
    }

    /// What one operation does to `state`: `step`.
    pub(crate) fn step(&mut self, state: &mut State, op: &PcodeOp) -> Result<(), Stop> {
        match op.opcode {
            CALL | CALLIND => return self.call(state, op),
            STORE => return self.store(state, op),
            _ => {}
        }
        let Some(out) = op.output else {
            return Ok(());
        };
        let target = Key::of(&out);
        let (found, read) = match op.opcode {
            LOAD => self.loaded(state, input(op, 1)?, out.size)?,
            CALLOTHER => (None, None),
            _ => (self.computed(state, op, out.size)?, None),
        };
        state.set(target, found);
        if let Some(read) = read {
            let version = state.version(&read);
            let fact = Same {
                key: read,
                version,
                add: 0,
            };
            state.same.insert(target, fact);
        } else if !matches!(op.opcode, LOAD | CALLOTHER) {
            remember(state, op, target)?;
        }
        Ok(())
    }

    /// A call: the registers it may change are no longer known, nor is
    /// memory unless the callee is known to leave it, and the stack pointer
    /// moves by what the call pops.
    fn call(&mut self, state: &mut State, op: &PcodeOp) -> Result<(), Stop> {
        for key in &self.told.killed {
            state.set(*key, None);
        }
        let leaves = op.opcode == CALL && self.leaves_memory(input(op, 0)?)?;
        if !leaves {
            state.forget_memory(self.told.ram);
        }
        if self.told.extra_pop != 0 {
            let now = state.values.get(&self.told.sp).map(|now| &**now);
            let at = match now {
                Some(ValueSet::Stack(now)) => now.single(),
                Some(ValueSet::Plain(now)) => match now.single() {
                    Some(at) => Some(i128::try_from(at).map_err(|_| FAR)?),
                    None => None,
                },
                None => None,
            };
            let moved = match at {
                Some(at) => {
                    let to = at.checked_add(self.told.extra_pop).ok_or(FAR)?;
                    Some(Rc::new(ValueSet::Stack(Stack::one(to, self.told.pointer))))
                }
                None => None,
            };
            state.set(self.told.sp, moved);
        }
        Ok(())
    }

    /// Whether the call is of a function known not to write memory:
    /// `_leaves_memory`. The program is asked once of a function.
    fn leaves_memory(&mut self, callee: &Varnode) -> Result<bool, Stop> {
        if callee.space != self.told.ram {
            return Ok(false);
        }
        if let Some(known) = self.leaves.get(&callee.offset) {
            return Ok(*known);
        }
        let leaves = self.program.leaves_memory(callee.offset)?;
        self.leaves.insert(callee.offset, leaves);
        Ok(leaves)
    }

    /// A store: the place written holds what was stored. Written somewhere
    /// unknown, it is taken not to be the frame.
    fn store(&mut self, state: &mut State, op: &PcodeOp) -> Result<(), Stop> {
        let address = self.value(state, input(op, 1)?)?;
        let source = input(op, 2)?;
        let stored = self.value(state, source)?;
        let key = match &address {
            Some(address) => cell(address, self.told.ram, source.size)?,
            None => None,
        };
        let Some(key) = key else {
            state.forget_memory(self.told.ram);
            return Ok(());
        };
        let known = stored.is_some();
        state.set(key, stored);
        if known && source.space != CONST_SPACE {
            let from = Key::of(source);
            let fact = state.same.get(&from).copied().unwrap_or(Same {
                key: from,
                version: state.version(&from),
                add: 0,
            });
            state.same.insert(key, fact);
        }
        Ok(())
    }

    /// What a load through `pointer` reads, and the one place it reads when
    /// there is one.
    fn loaded(
        &mut self,
        state: &State,
        pointer: &Varnode,
        size: u32,
    ) -> Result<(Option<Rc<ValueSet>>, Option<Key>), Stop> {
        let Some(address) = self.value(state, pointer)? else {
            return Ok((None, None));
        };
        let found = self.load(state, &address, size)?;
        Ok((found, cell(&address, self.told.ram, size)?))
    }

    /// What a computation makes of what its inputs hold.
    fn computed(
        &mut self,
        state: &State,
        op: &PcodeOp,
        size: u32,
    ) -> Result<Option<Rc<ValueSet>>, Stop> {
        if !is_named(op.opcode) {
            return Err(UNNAMED);
        }
        match op.inputs.len() {
            0 => return Err(TOO_FEW),
            1 | 2 => {}
            _ => return Err(TOO_MANY),
        }
        let mut got: SmallVec<[Option<Rc<ValueSet>>; 2]> = SmallVec::new();
        for varnode in &op.inputs {
            got.push(self.value(state, varnode)?);
        }
        if got.iter().all(Option::is_some) {
            let known: SmallVec<[Rc<ValueSet>; 2]> = got.into_iter().flatten().collect();
            let sizes: SmallVec<[u32; 2]> = op.inputs.iter().map(|input| input.size).collect();
            return compute(op.opcode, &known, &sizes, size);
        }
        if op.opcode == INT_AND {
            // A mask bounds its result whatever the other side holds.
            if let Some(mask) = got.iter().flatten().find_map(|one| one.single()) {
                let Single::Number(mask) = mask else {
                    return Ok(None);
                };
                let bound = Plain::span(bits_of(size)?, 1, Some(0), Some(mask))?;
                return Ok(bound.map(|bound| Rc::new(ValueSet::Plain(bound))));
            }
        }
        Ok(None)
    }
}

/// The place a varnode stands for, with its version and what was added to
/// it. None for a constant.
fn subject(state: &State, varnode: &Varnode) -> Option<Same> {
    if varnode.space == CONST_SPACE {
        return None;
    }
    let key = Key::of(varnode);
    Some(state.same.get(&key).copied().unwrap_or(Same {
        key,
        version: state.version(&key),
        add: 0,
    }))
}

/// A comparison of the place `found` stands for with the constant `with`.
fn compared(name: u32, found: Same, with: &Varnode, first: bool) -> Result<Rc<Test>, Stop> {
    let number = i128::from(with.offset).checked_sub(found.add).ok_or(FAR)?;
    Ok(Test::compared(Comparison {
        name,
        key: found.key,
        version: found.version,
        number,
        subject_first: first,
        moved: found.add != 0,
    }))
}

/// Note what a result says about the places it came from: `_remember`.
fn remember(state: &mut State, op: &PcodeOp, out: Key) -> Result<(), Stop> {
    match op.opcode {
        COPY | INT_ZEXT => {
            if let Some(found) = subject(state, input(op, 0)?) {
                state.same.insert(out, found);
            }
        }
        INT_ADD | INT_SUB => {
            let by = input(op, 1)?;
            if by.space != CONST_SPACE {
                return Ok(());
            }
            if let Some(found) = subject(state, input(op, 0)?) {
                let step = signed_step(by);
                let add = if op.opcode == INT_ADD {
                    found.add.checked_add(step)
                } else {
                    found.add.checked_sub(step)
                };
                let add = add.ok_or(FAR)?;
                state.same.insert(out, Same { add, ..found });
            }
        }
        INT_EQUAL | INT_NOTEQUAL | INT_LESS | INT_LESSEQUAL | INT_SLESS | INT_SLESSEQUAL => {
            let [left, right] = op.inputs[..] else {
                return Err(NOT_TWO);
            };
            let test = if right.space == CONST_SPACE
                && let Some(found) = subject(state, &left)
            {
                Some(compared(op.opcode, found, &right, true)?)
            } else if left.space == CONST_SPACE
                && let Some(found) = subject(state, &right)
            {
                Some(compared(op.opcode, found, &left, false)?)
            } else {
                None
            };
            if let Some(test) = test {
                state.tests.insert(out, test);
            }
        }
        BOOL_NEGATE => {
            if let Some(inner) = state.tests.get(&Key::of(input(op, 0)?)) {
                let test = Test::not(inner)?;
                state.tests.insert(out, test);
            }
        }
        BOOL_AND | BOOL_OR => {
            let first = state.tests.get(&Key::of(input(op, 0)?));
            let second = state.tests.get(&Key::of(input(op, 1)?));
            if let (Some(first), Some(second)) = (first, second) {
                let test = Test::pair(op.opcode == BOOL_OR, first, second)?;
                state.tests.insert(out, test);
            }
        }
        _ => {}
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::TOO_WIDE;
    use crate::opcode::{INT_LEFT, INT_MULT, INT_OR, POPCOUNT};
    use crate::state::{Map, Tested};
    use crate::testing::{
        RAM, RESULT, SP, Table, constant, memory, numbers, offsets, op, register, sets, told,
    };

    /// Take a state that knows only the entry stack pointer through `ops`.
    fn after(table: &mut Table, ops: &[PcodeOp]) -> Result<State, Stop> {
        let told = told();
        let mut state = State::default();
        state.set(told.sp, Some(offsets(&[0])));
        sets(&told, table).run(&mut state, ops)?;
        Ok(state)
    }

    fn ran(ops: &[PcodeOp]) -> State {
        after(&mut Table::default(), ops).expect("no stop")
    }

    fn held(state: &State, varnode: &Varnode) -> Option<Rc<ValueSet>> {
        state.values.get(&Key::of(varnode)).cloned()
    }

    fn keys<V>(map: &Map<Key, V>) -> Vec<Key> {
        map.keys().copied().collect()
    }

    fn set(register_at: u64, value: u64) -> PcodeOp {
        op(COPY, Some(register(register_at, 8)), &[constant(value, 8)])
    }

    const A: u64 = 0x100;
    const B: u64 = 0x108;
    const C: u64 = 0x110;
    const D: u64 = 0x120;
    const FLAG: u64 = 0x200;

    #[test]
    fn a_computation_writes_what_it_makes_of_its_inputs() {
        let sum = op(
            INT_ADD,
            Some(register(C, 8)),
            &[register(A, 8), register(B, 8)],
        );
        let state = ran(&[set(A, 5), set(B, 7), sum.clone()]);
        assert_eq!(held(&state, &register(C, 8)), Some(numbers(&[12], 64)));
        // With an input nothing is known of, nothing is known of the result.
        let state = ran(&[set(A, 5), set(C, 1), sum]);
        assert_eq!(held(&state, &register(C, 8)), None);
        assert_eq!(state.version(&Key::of(&register(C, 8))), 2);
    }

    #[test]
    fn a_mask_bounds_its_result_whatever_the_other_side_holds() {
        let mask = |inputs: &[Varnode]| op(INT_AND, Some(register(C, 8)), inputs);
        let state = ran(&[mask(&[register(A, 8), constant(3, 8)])]);
        assert_eq!(
            held(&state, &register(C, 8)),
            Some(numbers(&[0, 1, 2, 3], 64))
        );
        let state = ran(&[mask(&[constant(3, 8), register(A, 8)])]);
        assert_eq!(
            held(&state, &register(C, 8)),
            Some(numbers(&[0, 1, 2, 3], 64))
        );
        // Neither side known, or a side that is more than one number: nothing.
        let state = ran(&[mask(&[register(A, 8), register(B, 8)])]);
        assert_eq!(held(&state, &register(C, 8)), None);
        // A stack address as the mask bounds by its offset, and by nothing below zero.
        let up = op(
            INT_ADD,
            Some(register(B, 8)),
            &[register(SP, 8), constant(16, 8)],
        );
        let state = ran(&[up, mask(&[register(A, 8), register(B, 8)])]);
        let to_sixteen: Vec<u128> = (0..=16).collect();
        assert_eq!(
            held(&state, &register(C, 8)),
            Some(numbers(&to_sixteen, 64))
        );
        let state = ran(&[mask(&[register(A, 8), register(SP, 8)])]);
        assert_eq!(held(&state, &register(C, 8)), Some(numbers(&[0], 64)));
        let down = op(
            INT_SUB,
            Some(register(B, 8)),
            &[register(SP, 8), constant(16, 8)],
        );
        let state = ran(&[down, mask(&[register(A, 8), register(B, 8)])]);
        assert_eq!(held(&state, &register(C, 8)), None);
        // Another operation with an unknown side says nothing.
        let or = op(
            INT_OR,
            Some(register(C, 8)),
            &[register(A, 8), constant(3, 8)],
        );
        assert_eq!(held(&ran(&[or]), &register(C, 8)), None);
    }

    #[test]
    fn an_operation_with_no_result_and_a_branch_change_nothing() {
        let before = ran(&[set(A, 5)]);
        let nothing = op(INT_ADD, None, &[register(A, 8), register(B, 8)]);
        let branch = op(
            CBRANCH,
            Some(register(A, 8)),
            &[memory(0x40, 8), register(FLAG, 1)],
        );
        let jump = op(BRANCHIND, Some(register(A, 8)), &[register(A, 8)]);
        let unknown = op(99, None, &[]);
        let state = ran(&[set(A, 5), nothing, branch, jump, unknown]);
        assert_eq!(state.values, before.values);
        assert_eq!(state.versions, before.versions);
    }

    #[test]
    fn a_call_forgets_what_it_may_change_and_pops() {
        let call = op(CALL, None, &[memory(0x4000, 8)]);
        let cell = memory(0x9000, 8);
        let store = op(
            STORE,
            None,
            &[constant(0, 8), constant(0x9000, 8), register(A, 8)],
        );
        let state = ran(&[set(RESULT, 1), set(A, 5), store.clone(), call.clone()]);
        assert_eq!(held(&state, &register(RESULT, 8)), None);
        assert_eq!(held(&state, &register(A, 8)), Some(numbers(&[5], 64)));
        assert_eq!(held(&state, &cell), None);
        assert_eq!(held(&state, &register(SP, 8)), Some(offsets(&[8])));
        assert_eq!(state.version(&Key::of(&register(RESULT, 8))), 2);
        // A callee known to leave memory leaves what is known of it.
        let mut table = Table::default();
        table.leaves.push(0x4000);
        let state =
            after(&mut table, &[set(A, 5), store.clone(), call.clone(), call]).expect("no stop");
        assert_eq!(held(&state, &cell), Some(numbers(&[5], 64)));
        assert_eq!(held(&state, &register(SP, 8)), Some(offsets(&[16])));
        assert_eq!(table.called, [0x4000]);
        // A call through a register, or of no place in memory, is not asked about.
        let mut table = Table::default();
        table.leaves.push(0x4000);
        let through = op(CALLIND, None, &[memory(0x4000, 8)]);
        let elsewhere = op(CALL, None, &[register(0x4000, 8)]);
        for call in [through, elsewhere] {
            let state = after(&mut table, &[set(A, 5), store.clone(), call]).expect("no stop");
            assert_eq!(held(&state, &cell), None);
        }
        assert!(table.called.is_empty());
    }

    #[test]
    fn a_call_moves_a_stack_pointer_that_is_one_address_and_forgets_another() {
        let call = op(CALL, None, &[memory(0x4000, 8)]);
        let plain = set(SP, 0x7000);
        let state = ran(&[plain, call.clone()]);
        assert_eq!(held(&state, &register(SP, 8)), Some(offsets(&[0x7008])));
        let lost = op(COPY, Some(register(SP, 8)), &[register(A, 8)]);
        let state = ran(&[lost, call.clone()]);
        assert_eq!(held(&state, &register(SP, 8)), None);
        assert_eq!(state.version(&Key::of(&register(SP, 8))), 3);
        // A language whose calls pop nothing leaves the stack pointer alone.
        let mut told = told();
        told.extra_pop = 0;
        let mut state = State::default();
        state.set(told.sp, Some(offsets(&[0])));
        let mut table = Table::default();
        sets(&told, &mut table)
            .run(&mut state, &[call])
            .expect("no stop");
        assert_eq!(held(&state, &register(SP, 8)), Some(offsets(&[0])));
        assert_eq!(state.version(&told.sp), 1);
    }

    #[test]
    fn a_store_writes_the_one_place_its_address_names() {
        let slot = op(
            STORE,
            None,
            &[constant(0, 8), register(SP, 8), register(A, 4)],
        );
        let state = ran(&[op(COPY, Some(register(A, 4)), &[constant(5, 4)]), slot]);
        let key = Key::slot(0, 4).expect("a slot");
        assert_eq!(state.values.get(&key), Some(&numbers(&[5], 32)));
        // The slot is known to hold what the register does.
        let source = Key::of(&register(A, 4));
        let expected = Same {
            key: source,
            version: 1,
            add: 0,
        };
        assert_eq!(state.same.get(&key), Some(&expected));
        // A constant stored, or a value nothing is known of, is no such fact.
        let fixed = op(
            STORE,
            None,
            &[constant(0, 8), register(SP, 8), constant(5, 4)],
        );
        let state = ran(&[fixed]);
        assert_eq!(state.values.get(&key), Some(&numbers(&[5], 32)));
        assert!(state.same.is_empty());
        let unknown = op(
            STORE,
            None,
            &[constant(0, 8), register(SP, 8), register(A, 4)],
        );
        let state = ran(&[unknown]);
        assert_eq!(state.values.get(&key), None);
        assert!(state.same.is_empty());
        assert_eq!(state.version(&key), 1);
    }

    #[test]
    fn a_store_hands_on_what_its_source_is_known_to_be() {
        // A is B plus eight, so the slot A is stored to is B plus eight too.
        let moved = op(
            INT_ADD,
            Some(register(A, 8)),
            &[register(B, 8), constant(8, 8)],
        );
        let slot = op(
            STORE,
            None,
            &[constant(0, 8), register(SP, 8), register(A, 8)],
        );
        let state = ran(&[set(B, 1), moved, slot]);
        let expected = Same {
            key: Key::of(&register(B, 8)),
            version: 1,
            add: 8,
        };
        assert_eq!(
            state.same.get(&Key::slot(0, 8).expect("a slot")),
            Some(&expected)
        );
    }

    #[test]
    fn a_store_to_an_unknown_place_forgets_memory_and_keeps_the_frame() {
        let slot = op(
            STORE,
            None,
            &[constant(0, 8), register(SP, 8), constant(5, 8)],
        );
        let cell = op(
            STORE,
            None,
            &[constant(0, 8), constant(0x9000, 8), constant(6, 8)],
        );
        let wild = op(
            STORE,
            None,
            &[constant(0, 8), register(A, 8), constant(7, 8)],
        );
        let state = ran(&[slot.clone(), cell.clone(), wild]);
        assert_eq!(
            keys(&state.values),
            [told().sp, Key::slot(0, 8).expect("a slot")]
        );
        // So does one whose address is more than one place.
        let either = op(
            INT_AND,
            Some(register(A, 8)),
            &[register(B, 8), constant(8, 8)],
        );
        let wild = op(
            STORE,
            None,
            &[constant(0, 8), register(A, 8), constant(7, 8)],
        );
        let state = ran(&[slot, cell, either, wild]);
        assert_eq!(state.values.len(), 3);
        assert!(state.values.keys().all(|key| key.space != RAM));
    }

    #[test]
    fn a_load_reads_the_place_and_notes_which_it_read() {
        let slot = op(
            STORE,
            None,
            &[constant(0, 8), register(SP, 8), constant(5, 8)],
        );
        let read = op(
            LOAD,
            Some(register(A, 8)),
            &[constant(0, 8), register(SP, 8)],
        );
        let state = ran(&[slot, read.clone()]);
        assert_eq!(held(&state, &register(A, 8)), Some(numbers(&[5], 64)));
        let key = Key::slot(0, 8).expect("a slot");
        let expected = Same {
            key,
            version: 1,
            add: 0,
        };
        assert_eq!(state.same.get(&Key::of(&register(A, 8))), Some(&expected));
        // A slot never written is read all the same, at version nought.
        let state = ran(&[read]);
        assert_eq!(held(&state, &register(A, 8)), None);
        let expected = Same {
            version: 0,
            ..expected
        };
        assert_eq!(state.same.get(&Key::of(&register(A, 8))), Some(&expected));
        // Through an address nothing is known of, nothing is noted.
        let wild = op(
            LOAD,
            Some(register(A, 8)),
            &[constant(0, 8), register(B, 8)],
        );
        let state = ran(&[set(A, 1), wild]);
        assert_eq!(held(&state, &register(A, 8)), None);
        assert!(state.same.is_empty());
        assert_eq!(state.version(&Key::of(&register(A, 8))), 2);
    }

    #[test]
    fn a_load_from_the_file_reads_what_it_fixes() {
        let mut table = Table::default();
        table.fixed.insert((0x9000, 4), Some(0x1234));
        let read = op(
            LOAD,
            Some(register(A, 4)),
            &[constant(0, 8), constant(0x9000, 8)],
        );
        let state = after(&mut table, &[read]).expect("no stop");
        assert_eq!(held(&state, &register(A, 4)), Some(numbers(&[0x1234], 32)));
        let expected = Same {
            key: Key::memory(RAM, 0x9000, 4).expect("a cell"),
            version: 0,
            add: 0,
        };
        assert_eq!(state.same.get(&Key::of(&register(A, 4))), Some(&expected));
    }

    #[test]
    fn a_copy_and_a_sum_note_the_place_they_came_from() {
        let copy = op(COPY, Some(register(B, 8)), &[register(A, 8)]);
        let wider = op(INT_ZEXT, Some(register(C, 16)), &[register(B, 8)]);
        let state = ran(&[set(A, 1), copy.clone(), wider]);
        let from = |add| Same {
            key: Key::of(&register(A, 8)),
            version: 1,
            add,
        };
        assert_eq!(state.same.get(&Key::of(&register(B, 8))), Some(&from(0)));
        assert_eq!(state.same.get(&Key::of(&register(C, 16))), Some(&from(0)));
        // Steps add up, each with the sign of its own width.
        let up = op(
            INT_ADD,
            Some(register(C, 8)),
            &[register(B, 8), constant(0xF8, 1)],
        );
        let down = op(
            INT_SUB,
            Some(register(D, 8)),
            &[register(C, 8), constant(3, 8)],
        );
        let state = ran(&[set(A, 1), copy.clone(), up.clone()]);
        assert_eq!(state.same.get(&Key::of(&register(C, 8))), Some(&from(-8)));
        let state = ran(&[set(A, 1), copy.clone(), up.clone(), down]);
        assert_eq!(state.same.get(&Key::of(&register(D, 8))), Some(&from(-11)));
        // A place moved in place is the place as it now is, plus the step.
        let in_place = op(
            INT_SUB,
            Some(register(C, 8)),
            &[register(C, 8), constant(3, 8)],
        );
        let state = ran(&[set(A, 1), copy.clone(), up, in_place]);
        let itself = Same {
            key: Key::of(&register(C, 8)),
            version: 2,
            add: -3,
        };
        assert_eq!(state.same.get(&Key::of(&register(C, 8))), Some(&itself));
        // A sum with a place, or a product, says nothing of where it came from.
        let sum = op(
            INT_ADD,
            Some(register(C, 8)),
            &[register(B, 8), register(A, 8)],
        );
        let product = op(
            INT_MULT,
            Some(register(C, 8)),
            &[register(B, 8), constant(2, 8)],
        );
        for other in [sum, product] {
            let state = ran(&[set(A, 1), copy.clone(), other]);
            assert_eq!(state.same.get(&Key::of(&register(C, 8))), None);
        }
        // Nor does a copy of a constant.
        assert!(ran(&[set(A, 1)]).same.is_empty());
    }

    #[test]
    fn a_write_to_a_place_drops_what_was_noted_of_it_but_not_what_others_note() {
        let copy = op(COPY, Some(register(B, 8)), &[register(A, 8)]);
        let state = ran(&[set(A, 1), copy, set(A, 2)]);
        // B is still noted as A at version one, which A no longer is at.
        let stale = Same {
            key: Key::of(&register(A, 8)),
            version: 1,
            add: 0,
        };
        assert_eq!(state.same.get(&Key::of(&register(B, 8))), Some(&stale));
        assert_eq!(state.version(&Key::of(&register(A, 8))), 2);
    }

    fn tested(state: &State, flag: &Varnode) -> Option<Comparison> {
        match &state.tests.get(&Key::of(flag))?.what {
            Tested::Compared(comparison) => Some(*comparison),
            _ => None,
        }
    }

    #[test]
    fn a_comparison_with_a_constant_is_noted_on_either_side() {
        let flag = register(FLAG, 1);
        let less = op(INT_LESS, Some(flag), &[register(A, 8), constant(10, 8)]);
        let expected = Comparison {
            name: INT_LESS,
            key: Key::of(&register(A, 8)),
            version: 1,
            number: 10,
            subject_first: true,
            moved: false,
        };
        assert_eq!(tested(&ran(&[set(A, 1), less]), &flag), Some(expected));
        let more = op(
            INT_SLESSEQUAL,
            Some(flag),
            &[constant(10, 8), register(A, 8)],
        );
        let expected = Comparison {
            name: INT_SLESSEQUAL,
            subject_first: false,
            version: 0,
            ..expected
        };
        assert_eq!(tested(&ran(&[more]), &flag), Some(expected));
        // Two places compared, or two constants, are no such test.
        let places = op(INT_EQUAL, Some(flag), &[register(A, 8), register(B, 8)]);
        assert!(ran(&[places]).tests.is_empty());
        let constants = op(INT_EQUAL, Some(flag), &[constant(1, 8), constant(2, 8)]);
        assert!(ran(&[constants]).tests.is_empty());
    }

    #[test]
    fn a_comparison_of_a_moved_place_is_of_the_place_it_came_from() {
        let flag = register(FLAG, 1);
        let moved = op(
            INT_SUB,
            Some(register(B, 8)),
            &[register(A, 8), constant(3, 8)],
        );
        let equal = op(INT_NOTEQUAL, Some(flag), &[register(B, 8), constant(10, 8)]);
        let expected = Comparison {
            name: INT_NOTEQUAL,
            key: Key::of(&register(A, 8)),
            version: 0,
            number: 13,
            subject_first: true,
            moved: true,
        };
        assert_eq!(tested(&ran(&[moved, equal]), &flag), Some(expected));
    }

    #[test]
    fn truth_values_are_noted_as_what_they_were_computed_from() {
        let (p, q, r) = (
            register(FLAG, 1),
            register(FLAG + 1, 1),
            register(FLAG + 2, 1),
        );
        let first = op(INT_LESS, Some(p), &[register(A, 8), constant(10, 8)]);
        let second = op(INT_EQUAL, Some(q), &[register(B, 8), constant(0, 8)]);
        let not = op(BOOL_NEGATE, Some(r), &[p]);
        let state = ran(&[first.clone(), not]);
        let inner = state.tests.get(&Key::of(&p)).expect("a test");
        let outer = state.tests.get(&Key::of(&r)).expect("a test");
        assert_eq!(outer.what, Tested::Not(Rc::clone(inner)));
        for (code, either) in [(BOOL_AND, false), (BOOL_OR, true)] {
            let pair = op(code, Some(r), &[p, q]);
            let state = ran(&[first.clone(), second.clone(), pair]);
            let one = state.tests.get(&Key::of(&p)).expect("a test");
            let other = state.tests.get(&Key::of(&q)).expect("a test");
            let expected = Test::pair(either, one, other).expect("two deep");
            assert_eq!(state.tests.get(&Key::of(&r)), Some(&expected));
        }
        // With a side that is no test, there is none.
        let pair = op(BOOL_AND, Some(r), &[p, q]);
        assert_eq!(keys(&ran(&[first, pair]).tests), [Key::of(&p)]);
        let not = op(BOOL_NEGATE, Some(r), &[p]);
        assert!(ran(&[not]).tests.is_empty());
    }

    #[test]
    fn a_step_reads_a_constant_with_the_sign_of_its_width() {
        assert_eq!(signed_step(&constant(0x7F, 1)), 0x7F);
        assert_eq!(signed_step(&constant(0x80, 1)), -0x80);
        assert_eq!(signed_step(&constant(u64::MAX, 8)), -1);
        assert_eq!(signed_step(&constant(u64::MAX, 16)), i128::from(u64::MAX));
        // A constant wider than its place keeps what is past the place.
        assert_eq!(signed_step(&constant(0x1F0, 1)), 0xF0);
    }

    #[test]
    fn the_twin_stops_where_the_python_fails() {
        let stops = |ops: &[PcodeOp]| after(&mut Table::default(), ops).err();
        let out = Some(register(C, 8));
        assert_eq!(stops(&[op(99, out, &[register(A, 8)])]), Some(UNNAMED));
        assert_eq!(stops(&[op(45, out, &[register(A, 8)])]), Some(UNNAMED));
        assert_eq!(stops(&[op(COPY, out, &[])]), Some(TOO_FEW));
        let three = [register(A, 8), register(B, 8), register(C, 8)];
        assert_eq!(stops(&[op(INT_ADD, out, &three)]), Some(TOO_MANY));
        assert_eq!(stops(&[op(INT_ADD, out, &[register(A, 8)])]), Some(TOO_FEW));
        assert_eq!(
            stops(&[op(INT_EQUAL, out, &[register(A, 8)])]),
            Some(NOT_TWO)
        );
        assert_eq!(
            stops(&[op(BOOL_AND, out, &[register(A, 8)])]),
            Some(TOO_FEW)
        );
        assert_eq!(stops(&[op(CALL, None, &[])]), Some(TOO_FEW));
        assert_eq!(
            stops(&[op(STORE, None, &[constant(0, 8), register(SP, 8)])]),
            Some(TOO_FEW)
        );
        assert_eq!(stops(&[op(STORE, None, &[constant(0, 8)])]), Some(TOO_FEW));
        assert_eq!(stops(&[op(LOAD, out, &[constant(0, 8)])]), Some(TOO_FEW));
        // One operation with one input too few has a result all the same.
        assert!(stops(&[op(POPCOUNT, out, &[register(A, 8)])]).is_none());
        assert!(stops(&[op(CALLOTHER, out, &[])]).is_none());
        assert!(stops(&[op(CALLIND, None, &[])]).is_none());
    }

    #[test]
    fn the_twin_stops_at_what_it_has_no_room_for() {
        let stops = |ops: &[PcodeOp]| after(&mut Table::default(), ops).err();
        let wide = op(COPY, Some(register(C, 32)), &[constant(0, 32)]);
        assert_eq!(stops(&[wide]), Some(TOO_WIDE));
        let far = op(
            STORE,
            None,
            &[constant(0, 8), register(A, 16), constant(7, 8)],
        );
        let high = op(
            INT_LEFT,
            Some(register(A, 16)),
            &[constant(1, 16), constant(64, 16)],
        );
        assert_eq!(stops(&[high.clone(), far]), Some(FAR));
        let read = op(
            LOAD,
            Some(register(C, 8)),
            &[constant(0, 8), register(A, 16)],
        );
        assert_eq!(stops(&[high.clone(), read]), Some(FAR));
        let stack = op(COPY, Some(register(SP, 16)), &[register(A, 16)]);
        let top = op(
            INT_LEFT,
            Some(register(A, 16)),
            &[constant(1, 16), constant(127, 16)],
        );
        let call = op(CALL, None, &[memory(0x4000, 8)]);
        let mut told = told();
        told.sp = Key::of(&register(SP, 16));
        let mut state = State::default();
        let mut table = Table::default();
        let ops = [top, stack, call];
        assert_eq!(sets(&told, &mut table).run(&mut state, &ops), Err(FAR));
        // A place of thirty-two bytes is written all the same when nothing is known of it.
        let unknown = op(COPY, Some(register(C, 32)), &[register(A, 32)]);
        assert!(stops(&[unknown]).is_none());
    }
}
