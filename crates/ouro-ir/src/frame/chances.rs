//! Frames made up from chance. What is found in them may not depend on how little
//! is looked at for it.

use proptest::collection::vec;
use proptest::prelude::*;

use super::*;
use crate::function::testing::{Build, text};
use crate::function::{BlockId, NewOp};
use crate::regions::erase_unreachable_blocks;
use crate::testing::{Callees, conventions, register};

/// The types of their values, by their places: 64 bits and 32.
const QUAD: usize = 0;
const HALF: usize = 1;

/// Where the slots are. Some lie in others.
const OFFSETS: [i64; 8] = [-8, -16, -20, -24, -36, -40, -41, 8];

/// What chance says of a function: each step of it, and how each block ends.
type Chances = (Vec<[u8; 4]>, [[u8; 4]; 4]);

fn chances() -> impl Strategy<Value = Chances> {
    (vec(any::<[u8; 4]>(), 1..40), any::<[[u8; 4]; 4]>())
}

/// The function that chance says: a first block, and three others that take a
/// number. An operation reads what the first block makes or its own does.
fn made_up((steps, ends): &Chances) -> Function {
    let (mut making, others) = Making::begun();
    let first = making.known.len();
    let mut turns = steps.chunks(steps.len().div_ceil(ends.len()));
    for (block, end) in [making.block].into_iter().chain(others).zip(ends) {
        if block != making.block {
            making.enter(block, first);
        }
        for step in turns.next().unwrap_or_default() {
            making.step(*step);
        }
        making.end(*end, others);
    }
    // No frame is looked for before the blocks that nothing leads to are gone.
    let mut function = making.build.done();
    erase_unreachable_blocks(&mut function).unwrap();
    function
}

/// A function while it is made up.
struct Making {
    build: Build,
    /// The block the next operation goes to.
    block: BlockId,
    slots: Vec<ValueId>,
    /// What else can be read there.
    known: Vec<ValueId>,
}

fn one_of(values: &[ValueId], chance: u8) -> ValueId {
    values[usize::from(chance) % values.len()]
}

impl Making {
    /// A first block that makes the address of each slot, and the others.
    fn begun() -> (Self, [BlockId; 3]) {
        let mut build = Build::new(&[64, 32]);
        let block = build.block(&[]);
        let others = [(); 3].map(|()| build.block(&[QUAD]));
        let came_in = [conventions().pointer, register(16, 8), register(8, 8)];
        let [pointer, known @ ..] =
            came_in.map(|varnode| build.op(block, Pcode::Input { varnode }, &[], QUAD));
        let slots = OFFSETS.map(|offset| {
            let step = build.constant(block, offset as u64, QUAD);
            build.op(block, IntAdd, &[pointer, step], QUAD)
        });
        let numbers = [0, 1, 8, u64::MAX].map(|number| build.constant(block, number, QUAD));
        let making = Self {
            build,
            block,
            slots: [&[pointer], &slots[..]].concat(),
            known: [&known[..], &numbers[..]].concat(),
        };
        (making, others)
    }

    /// Go on in another block, where the `first` values are known.
    fn enter(&mut self, block: BlockId, first: usize) {
        self.block = block;
        self.known.truncate(first);
        self.known.push(self.build.argument(block, 0));
    }

    fn step(&mut self, [kind, one, other, wide]: [u8; 4]) {
        let (slot, value) = (one_of(&self.slots, one), one_of(&self.known, other));
        let another = one_of(&self.slots, other);
        let ty = if wide % 4 == 0 { HALF } else { QUAD };
        match kind % 9 {
            0 | 1 => {
                let loaded = self.build.op(self.block, Pcode::Load, &[slot], ty);
                self.known.extend((ty == QUAD).then_some(loaded));
            }
            2 | 3 if ty == HALF => {
                let half = self.build.constant(self.block, wide.into(), HALF);
                self.put(Pcode::Store, &[slot, half]);
            }
            2 | 3 => self.put(Pcode::Store, &[slot, value]),
            4 => self.put(Pcode::Store, &[slot, another]),
            5 => self.put(High::call("f".into()), &[slot]),
            6 => self.add(slot, value),
            7 => self.add(one_of(&self.known, one), value),
            _ => {
                self.build.op(self.block, IntNotEqual, &[slot, value], HALF);
            }
        }
    }

    fn add(&mut self, one: ValueId, other: ValueId) {
        let sum = self.build.op(self.block, IntAdd, &[one, other], QUAD);
        self.known.push(sum);
    }

    fn put(&mut self, kind: impl Into<Kind>, reads: &[ValueId]) {
        self.build.append(self.block, NewOp::reading(kind, reads));
    }

    /// How the block ends: it goes on to one of the others or to two, or leaves.
    fn end(&mut self, [kind, one, other, handed]: [u8; 4], others: [BlockId; 3]) {
        let known = [one_of(&self.known, !handed), one_of(&self.slots, handed)];
        let [to, or] = [one, other].map(|chance| others[usize::from(chance) % 3]);
        let first = [known[usize::from(one) / 128]];
        let second = [known[usize::from(other) / 128]];
        match kind % 4 {
            0 => self.build.branch(self.block, to, &first),
            1 | 2 => {
                let asked = self.build.constant(self.block, 1, HALF);
                self.build
                    .split(self.block, asked, (to, &first), (or, &second))
            }
            _ => {
                let leave = NewOp::reading(Pcode::RETURN, &first);
                self.build.append(self.block, leave)
            }
        };
    }
}

/// Who reads each value, in their order: each by its place in the function.
fn readers(function: &Function) -> Vec<Vec<(usize, u32)>> {
    let ops = function.ops_in_order();
    let place = |op: OpId| ops.iter().position(|one| *one == op).unwrap();
    let blocks = function.blocks_in_order();
    let arguments = blocks.flat_map(|block| function[block].args.iter().copied());
    let results = ops.iter().flat_map(|op| function.results(*op));
    let values = arguments.chain(results);
    let of = |value| function.readers(value).map(|by| (place(by.op), by.index));
    values.map(|value| of(value).collect()).collect()
}

/// Make a variable of every slot that nothing else can reach, whether anybody loads
/// from it or not.
fn name_all(function: &mut Function, conventions: &Conventions) -> Result<(), Stop> {
    let addresses = &stack_addresses(function, conventions)?;
    let look = Look {
        function,
        conventions,
        addresses,
    };
    let slots = Slots::of(&look, Known::default(), &Callees::default())?;
    let reads: Vec<Read> = look.reads().collect();
    let mut naming = Naming {
        function,
        addresses,
    };
    for read in reads {
        if let Some(place) = naming.variable_at(read, &slots)? {
            naming.name_variable(read.by.op, place)?;
        }
    }
    let places = cover(function, Variables::stack(conventions))?;
    promote(function, conventions, &places)
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(2_000))]

    #[test]
    fn what_nobody_loads_is_gone_as_if_it_had_been_a_variable(chances in chances()) {
        let conventions = &conventions();
        let (mut function, mut other) = (made_up(&chances), made_up(&chances));
        let addresses = stack_addresses(&function, conventions).unwrap();
        let known = (&addresses, Known::default());
        with_variables(&mut function, conventions, &Callees::default(), known).unwrap();
        name_all(&mut other, conventions).unwrap();
        prop_assert_eq!(text(&function), text(&other));
        prop_assert_eq!(readers(&function), readers(&other));
    }

    #[test]
    fn constants_stand_apart_only_in_longer_sums(chances in chances()) {
        let conventions = &conventions();
        let mut function = made_up(&chances);
        let addresses = stack_addresses(&function, conventions).unwrap();
        let are_longer = addresses.are_in_longer_sums(&function);
        let is_gathered = gather_constants(&mut function, conventions).unwrap();
        prop_assert!(are_longer || !is_gathered);
    }

    #[test]
    fn only_what_leads_on_says_how_far_an_object_goes(chances in chances()) {
        let (function, conventions) = (&made_up(&chances), &conventions());
        let addresses = &stack_addresses(function, conventions).unwrap();
        let look = &Look { function, conventions, addresses };
        let calls = &Callees::default();
        let slots = Slots::of(look, Known::default(), calls).unwrap();
        let signs = |asked: &[(ValueId, i64)]| {
            let written = look.written(asked, calls).unwrap();
            let steps = look.steps(asked).unwrap();
            let cleared = slots.cleared_on(look, asked).unwrap();
            let at = |start: &i64| {
                let written = written.get(start).copied().unwrap_or(0);
                (written, steps.get(start).copied(), cleared.contains(start))
            };
            slots.escaped.iter().map(at).collect::<Vec<_>>()
        };
        let few = look.leading_on(|offset| slots.escaped.contains(offset));
        prop_assert_eq!(signs(&few), signs(&addresses.found));
    }
}
