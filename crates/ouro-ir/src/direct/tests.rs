use std::cell::Cell;
use std::hash::BuildHasher;

use proptest::prelude::*;
use proptest::test_runner::TestRunner;

use super::needed::Output;
use super::*;
use crate::Group;
use crate::calls::trim_calls;
use crate::conventions::StackArguments;
use crate::function::testing::text;
use crate::function::{BlockId, OpId, ValueId};
use crate::heritage::{Done, apply, simplify_once};
use crate::kinds::{Kind, Pcode, is_commutative};
use crate::lift::decoded;
use crate::lift::testing::{
    FLAG, RAM, REGISTER, Scripted, UNIQUE, copy, machine, memory, number, op, register as place,
};
use crate::liveness::{Liveness, delete_dead};
use crate::repeats::merge_repeats;
use crate::rewrite::any_fits;
use crate::stack_parameters::LONG;
use crate::testing::runs::difference;
use crate::testing::{Callees, conventions, register};
use crate::{Called, Count, Gives, Place, flow, wire};
use ouro_core::Opcode;
use ouro_core::number::Number;
use ouro_sleigh::pcode::{PcodeOp, Varnode};
use rustc_hash::{FxBuildHasher, FxHashMap};

/// Where the functions of these tests start.
const ENTRY: u64 = 0x1000;

/// Take out what nothing with an effect depends on. True if there was anything.
fn rid_of_the_dead(function: &mut Function) -> bool {
    let live = Liveness::of(function).unwrap();
    let deleted = delete_dead(function, &live).unwrap();
    deleted.erased || deleted.dropped
}

/// The same, where a read of memory is a computation, as it does no more than one.
fn tidied(function: &mut Function) -> bool {
    let mut loads = function.ops_in_order();
    loads.retain(|op| function[*op].kind == Pcode::Load);
    for op in &loads {
        function[*op].kind = Opcode::IntNegative.into();
    }
    let found = rid_of_the_dead(function);
    for op in loads {
        function[op].kind = Pcode::Load.into();
    }
    found
}

/// What an operation without operands makes.
fn makes(function: &Function, op: OpId) -> String {
    let size = function.size_of(function.result(op)).unwrap();
    format!("{:?} of {size}", function[op].kind)
}

/// Have each constant stand once, in the first block. The long way makes it
/// wherever it is read.
fn gather_constants(function: &mut Function) {
    let first = function.entry().unwrap();
    let mut made = FxHashMap::default();
    for op in function.ops_in_order() {
        if !matches!(function[op].kind, Kind::Pcode(Pcode::Const { .. })) {
            continue;
        }
        let value = function.result(op);
        function.detach_op(op);
        let one = *made.entry(makes(function, op)).or_insert(value);
        if one == value {
            function.add_first(first, op);
        } else {
            function.replace_all_uses_with(value, one);
        }
    }
}

/// Have what is computed twice be computed once. True if there was anything. The
/// long way makes a computation anew wherever it is read.
fn merged(function: &mut Function) -> bool {
    gather_constants(function);
    function.searched = None;
    merge_repeats(function).unwrap()
}

/// The text of a function. The long way puts what registers hold on entry in
/// the order they are first read in, which means nothing: here they are in one
/// order whoever made the function.
fn told(function: &mut Function) -> Vec<String> {
    gather_constants(function);
    let first = function.entry().unwrap();
    let last = function[first].last_op;
    let mut held: Vec<OpId> = function.ops_of(first).collect();
    held.retain(|op| Some(*op) != last);
    held.sort_by_key(|op| makes(function, *op));
    for op in held {
        function.detach_op(op);
        function.add_first(first, op);
    }
    let numbers = wire::write_whole(function).unwrap();
    text(&wire::read(&numbers).unwrap())
}

/// The operations of a block that do more than to give a value, wherever they stand.
fn acts(function: &Function, block: BlockId) -> Vec<OpId> {
    let is_plain = |op: &OpId| {
        let kind = &function[*op].kind;
        matches!(
            kind,
            Kind::Compute(_) | Kind::Pcode(Pcode::Const { .. } | Pcode::Bool | Pcode::Input { .. })
        )
    };
    function.ops_of(block).filter(|op| !is_plain(op)).collect()
}

/// A number for each value that is not computed, which goes by where it is given.
fn given(function: &Function, blocks: &[BlockId]) -> FxHashMap<ValueId, u64> {
    let mut numbers = FxHashMap::default();
    for (at, block) in blocks.iter().enumerate() {
        let arguments = function[*block].args.iter().copied();
        let results = acts(function, *block).into_iter();
        let results = results.flat_map(|op| function.results(op));
        for (index, value) in arguments.chain(results).enumerate() {
            let size = function.size_of(value).unwrap();
            numbers.insert(value, FxBuildHasher.hash_one((at, index, size)));
        }
    }
    numbers
}

/// A number for any value, which goes by all that it is computed from.
fn number_of(function: &Function, value: ValueId, numbers: &mut FxHashMap<ValueId, u64>) -> u64 {
    if let Some(number) = numbers.get(&value) {
        return *number;
    }
    let maker = function.maker(value).unwrap();
    let reads = function[maker].operands.iter();
    let reads = reads.map(|read| number_of(function, *read, numbers));
    let mut reads: Vec<u64> = reads.collect();
    if function[maker].kind.opcode().is_some_and(is_commutative) {
        reads.sort_unstable();
    }
    let number = FxBuildHasher.hash_one((makes(function, maker), reads));
    numbers.insert(value, number);
    number
}

/// What a function does, and with what: as its text, but that nothing is said of where
/// and how often something is computed.
fn deeds(function: &Function) -> Vec<String> {
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    let mut numbers = given(function, &blocks);
    let tell = |op: OpId| {
        let held = &function[op];
        let reads = held.operands.iter();
        let reads = reads.map(|read| number_of(function, *read, &mut numbers));
        let reads: Vec<u64> = reads.collect();
        let place = |to: &BlockId| blocks.iter().position(|block| block == to);
        let ways: Vec<_> = held.successors.iter().map(place).collect();
        format!("{:?} {reads:x?} to {ways:?}", held.kind)
    };
    let acts = blocks.iter().flat_map(|block| acts(function, *block));
    acts.map(tell).collect()
}

/// The registers and temporaries of made-up functions: some are parts of
/// others, and some only touch.
const PLACES: [(u32, u64, u32); 14] = [
    (REGISTER, 0, 8),
    (REGISTER, 0, 4),
    (REGISTER, 1, 1),
    (REGISTER, 2, 4),
    (REGISTER, 8, 8),
    (REGISTER, 12, 4),
    (REGISTER, 16, 8),
    (REGISTER, 0x20, 1),
    (REGISTER, 0x20, 8),
    (REGISTER, 40, 4),
    (REGISTER, 48, 1),
    (UNIQUE, 0x80, 8),
    (UNIQUE, 0x84, 4),
    (RAM, 0x3000, 4),
];

/// How a load and a store say that it is memory they go to.
const IN_RAM: Varnode = number(RAM as u64, 4);

/// Computations with one input and with two.
const COMPUTATIONS: [Opcode; 4] = [Opcode::Copy, Opcode::IntAdd, Opcode::IntLess, Opcode::Piece];

fn varnode(chance: usize) -> Varnode {
    let (space, offset, size) = PLACES[chance % PLACES.len()];
    Varnode {
        space,
        size,
        offset,
    }
}

/// What an operation reads: a number at times, which is as wide as one of two
/// registers.
fn input(chance: usize) -> Varnode {
    let chance = chance % (PLACES.len() + 2);
    match chance.checked_sub(PLACES.len()) {
        None => varnode(chance),
        Some(0) => number(5, 8),
        Some(_) => number(5, 4),
    }
}

/// An instruction made up from what chance says. It branches to one of
/// `blocks`, if it does.
fn made_up(chance: [u8; 6], blocks: &[u64]) -> Vec<PcodeOp> {
    let [kind, opcode, output, first, second, target] = chance.map(usize::from);
    let (output, [first, second]) = (varnode(output), [first, second].map(input));
    let block = memory(blocks[target % blocks.len()], 8);
    let compute = COMPUTATIONS[opcode % COMPUTATIONS.len()];
    let inputs = &[first, second][..compute.inputs().len()];
    let one = |opcode, output, inputs: &[Varnode]| vec![op(opcode, output, inputs)];
    match kind % 20 {
        0 => one(
            Opcode::Call,
            None,
            &[memory(0x2000 + (target as u64 % 4), 8)],
        ),
        1 => one(Opcode::CallInd, None, &[first]),
        2 => one(Opcode::Branch, None, &[block]),
        3..6 => one(Opcode::CBranch, None, &[block, FLAG]),
        6 => one(Opcode::Return, None, &[first]),
        7 => one(Opcode::Store, None, &[IN_RAM, first, second]),
        8 => one(Opcode::Load, Some(output), &[IN_RAM, first]),
        9 => one(Opcode::BranchInd, None, &[first]),
        // One that reads a place stops no program.
        10 => one(Opcode::CallOther, Some(output), &[number(1, 4), output]),
        11 => vec![
            op(Opcode::CBranch, None, &[number(2, 4), first]),
            op(compute, Some(output), inputs),
            op(Opcode::Copy, Some(varnode(target)), &[output]),
        ],
        // One whose p-code the specification leaves out.
        12 => one(Opcode::Unimplemented, None, &[]),
        _ => one(compute, Some(output), inputs),
    }
}

/// A made-up program of one function, and its blocks. An instruction starts a
/// block where the last byte chance gives it is small.
fn program(chances: &[[u8; 6]]) -> (Scripted, Vec<(u64, u64)>) {
    let at = |index: usize| ENTRY + 4 * index as u64;
    let starts =
        |(index, chance): (usize, &[u8; 6])| (index == 0 || chance[5] < 100).then(|| at(index));
    let blocks: Vec<u64> = chances.iter().enumerate().filter_map(starts).collect();
    let mut made = Scripted::default();
    for (index, chance) in chances.iter().enumerate() {
        made.instructions
            .insert(at(index), made_up(*chance, &blocks));
        let ways = blocks.iter().copied().skip(usize::from(chance[4]) % 4);
        made.jumps.insert(at(index), ways.take(3).collect());
    }
    let stops = blocks.iter().copied().skip(1).chain([at(chances.len())]);
    let spans = blocks.iter().copied().zip(stops).collect();
    (made, spans)
}

/// Have a made-up computation read and make as many bytes as one of its kind does.
fn fit(op: &mut PcodeOp) {
    let Some(size) = op.output.map(|output| output.size) else {
        return;
    };
    match (op.opcode, &mut op.inputs[..]) {
        (Opcode::Copy, [only]) => only.size = size,
        (Opcode::IntAdd, [one, other]) => (one.size, other.size) = (size, size),
        (Opcode::IntLess, [one, other]) => {
            other.size = one.size;
            op.output = op.output.map(|output| Varnode { size: 1, ..output });
        }
        (Opcode::Piece, [high, low]) => {
            (high.size, low.size) = (1.max(size / 2), 1.max(size / 2));
            op.output = op.output.map(|output| Varnode {
                size: 1.max(size / 2) * 2,
                ..output
            });
        }
        _ => {}
    }
}

/// Functions a made-up program calls: what one leaves changed is not known.
fn callees() -> Callees {
    let mut calls = Callees::default();
    calls.overwrites.insert(0x2001, vec![(0, 8), (40, 44)]);
    calls.overwrites.insert(0x2002, vec![]);
    calls.overwrites.insert(0x2003, vec![(8, 12)]);
    calls
}

/// The function that some instructions are, each a block of its own.
fn function(instructions: Vec<Vec<PcodeOp>>) -> Function {
    function_by(&[], instructions)
}

/// The same, with the rules of these groups asked.
fn function_by(groups: &[Group], instructions: Vec<Vec<PcodeOp>>) -> Function {
    let conventions = Conventions {
        unique: Some(UNIQUE),
        ..conventions()
    };
    let flow = flow_of(instructions);
    let made = asking(groups, &flow, ((&conventions, ENTRY), &mut callees()));
    made.unwrap().unwrap().function
}

/// What some instructions do, each a block of its own.
fn flow_of(instructions: Vec<Vec<PcodeOp>>) -> Flow {
    let starts = (ENTRY..).step_by(4);
    let spans: Vec<_> = starts
        .clone()
        .zip(starts.clone().skip(1))
        .take(instructions.len())
        .collect();
    let mut program = Scripted {
        instructions: starts.zip(instructions).collect(),
        ..Scripted::default()
    };
    flow::of(&mut program, &machine(), (ENTRY, &spans)).unwrap()
}

#[test]
fn a_number_is_made_once_for_all_who_read_it() {
    let set = op(Opcode::Copy, Some(varnode(0)), &[number(5, 8)]);
    let go = |opcode, inputs: &[Varnode]| op(opcode, None, inputs);
    let function = function(vec![
        vec![go(Opcode::CBranch, &[memory(ENTRY + 8, 8), FLAG])],
        vec![set.clone(), go(Opcode::Branch, &[memory(ENTRY + 12, 8)])],
        vec![set],
        vec![go(Opcode::Return, &[varnode(4)])],
    ]);
    let five = Pcode::Const {
        value: Number::from(5),
    };
    let mut ops = function.ops_in_order();
    ops.retain(|op| function[*op].kind == five);
    assert_eq!(ops.len(), 1);
    assert_eq!(function.readers(function.result(ops[0])).count(), 2);
}

#[test]
fn what_comes_to_a_value_that_is_there_makes_no_operation() {
    let [high, low, address] = [place(40, 4), place(48, 4), place(56, 8)];
    let make = |opcode, to, inputs: &[Varnode]| op(opcode, Some(to), inputs);
    let store = |value| op(Opcode::Store, None, &[IN_RAM, address, value]);
    let steps = vec![
        // Two halves are put together and copied. Then each is read, and a byte of one.
        make(Opcode::Piece, place(0, 8), &[high, low]),
        make(Opcode::Copy, place(8, 8), &[place(0, 8)]),
        store(place(8, 4)),
        store(place(12, 4)),
        store(place(13, 1)),
        // A number is read, and a sum that comes to the same one.
        store(number(5, 8)),
        make(Opcode::IntAdd, place(16, 8), &[number(2, 8), number(3, 8)]),
        store(place(16, 8)),
        op(Opcode::Return, None, &[address]),
    ];
    let function = function_by(&[Group::Simplify], vec![steps]);
    assert_eq!(
        text(&function),
        [
            "^1(): v6 = const 5; v4 = const 1; v2 = input[2:38:8](); v1 = input[2:30:4](); \
             v0 = input[2:28:4](); br() -> ^0",
            "^0(): v3 = PIECE(v0, v1); store[@1000](v2, v1); store[@1000](v2, v0); \
             v5 = SUBPIECE(v0, v4); store[@1000](v2, v5); store[@1000](v2, v6); \
             store[@1000](v2, v6); return[@1000](v3)",
        ]
    );
    // All that is thrown away again is the sum and the two numbers it is of.
    assert_eq!(function.ops.len(), function.ops_in_order().len() + 3);
}

#[test]
fn a_part_of_what_stands_alone_is_taken_from_that() {
    let steps = vec![
        copy(place(8, 8), place(56, 8)),
        // Nobody reads the half below this one, and only the second byte of it.
        copy(place(12, 4), place(40, 4)),
        op(Opcode::Store, None, &[IN_RAM, place(56, 8), place(13, 1)]),
        op(Opcode::Return, None, &[place(56, 8)]),
    ];
    let function = function_by(&[Group::Simplify], vec![steps]);
    let text = text(&function).join(" ");
    assert!(text.contains("v3 = const 1;"), "{text}");
}

#[test]
fn a_function_knows_its_stack_pointer() {
    let pointer = conventions().pointer;
    let read = Varnode {
        space: pointer.space,
        size: pointer.size,
        offset: pointer.offset,
    };
    let store = op(Opcode::Store, None, &[IN_RAM, read, varnode(4)]);
    let function = function(vec![vec![store, op(Opcode::Return, None, &[varnode(4)])]]);
    let mut ops = function.ops_in_order().into_iter();
    let store = ops.find(|op| function[*op].kind == Pcode::Store).unwrap();
    let is_pointer = |index: usize| function.is_stack_pointer(function[store].operands[index]);
    assert_eq!([0, 1].map(is_pointer), [true, false]);
}

/// What is needed of what each step sets, of those of a function with one block that do.
fn outputs(instruction: Vec<PcodeOp>, by_bytes: bool) -> Vec<Output> {
    let mut program = Scripted {
        instructions: [(ENTRY, instruction)].into_iter().collect(),
        ..Scripted::default()
    };
    let flow = flow::of(&mut program, &machine(), (ENTRY, &[(ENTRY, ENTRY + 4)])).unwrap();
    let conventions = Conventions {
        unique: Some(UNIQUE),
        extra_pop: 8,
        results: vec![register(0, 4)],
        ..conventions()
    };
    let changes = overwritten(&flow, Overwriting::of(&conventions, ENTRY), &mut callees());
    let mut passes = |_| Ok((vec![], false));
    let used = Used::of((&flow, &conventions), (&changes.unwrap(), &mut passes));
    let used = used.unwrap().unwrap();
    let needed = Needed::of(&outline(&used).unwrap(), &used, by_bytes);
    let steps = flow.steps.iter().zip(needed.outputs);
    let sets = steps.filter(|(step, _)| used.written_by(step).is_some());
    sets.map(|(_, output)| output).collect()
}

/// Put something into a place.
fn set(place: Varnode) -> PcodeOp {
    op(Opcode::Copy, Some(place), &[varnode(4)])
}

/// Read a place.
fn read(place: Varnode) -> PcodeOp {
    op(Opcode::Store, None, &[IN_RAM, varnode(4), place])
}

#[test]
fn a_part_is_joined_only_to_what_is_read_beside_it() {
    use Output::{Alone, Among, Unread};
    // Bytes 0 to 7 of a variable, 0 to 3, 1, and 2 to 5.
    let [whole, low, second, middle] = [0, 1, 2, 3].map(varnode);
    let steps = vec![
        set(whole),
        set(second),
        read(low),
        set(second),
        read(middle),
        set(low),
        read(low),
        op(Opcode::Return, None, &[varnode(4)]),
    ];
    let of = |by_bytes| outputs(steps.clone(), by_bytes);
    assert_eq!(of(true), [Alone, Among, Unread, Alone]);
    assert_eq!(of(false), [Alone, Among, Among, Among]);
    // What another part goes between has all bytes, whoever reads them.
    let steps = vec![set(whole), set(low), set(second), read(low)];
    assert_eq!(outputs(steps, true), [Alone, Among, Among]);
    // Nobody tells the bytes of one apart that has more than a number has bits.
    let long = Varnode { size: 128, ..whole };
    let steps = vec![set(long), set(low), read(low)];
    assert_eq!(outputs(steps, true), [Alone, Among]);
}

#[test]
fn a_call_goes_by_all_bytes_of_what_it_sets_a_part_of() {
    // A part of the first is what it gives back. The second is the stack pointer, which it
    // moves.
    for [all, low] in [[0, 1], [8, 7]].map(|places| places.map(varnode)) {
        let call = op(Opcode::Call, None, &[memory(0x2001, 8)]);
        let steps = vec![set(all), set(low), call, read(low)];
        assert_eq!(outputs(steps, true), [Output::Alone, Output::Among]);
    }
}

/// What stops a program: a call of what the operation before it puts into a temporary
/// that nothing else uses.
fn trap(told: Varnode) -> Vec<PcodeOp> {
    let place = Varnode {
        space: UNIQUE,
        size: 8,
        offset: 0x200,
    };
    let given = op(Opcode::CallOther, Some(place), &[number(1, 4), told]);
    vec![given, op(Opcode::CallInd, None, &[place])]
}

#[test]
fn what_stops_the_program_reads_no_register() {
    let read = |stop: Vec<PcodeOp>| {
        let function = function(vec![stop]);
        let mut ops = function.every_op().map(|op| &function[op]);
        let call = ops.find(|op| op.kind.is_call()).unwrap();
        call.operands.len()
    };
    let all = 1 + conventions().arguments.len();
    assert_eq!(read(trap(number(6, 4))), 1);
    assert_eq!(read(trap(varnode(4))), all);
    // One that calls what is in another place than what was given reads all, and so does
    // one that calls an address the program says.
    let [mut other, mut said] = [(); 2].map(|()| trap(number(6, 4)));
    other[1].inputs[0] = varnode(4);
    assert_eq!(read(other), all);
    said[0] = op(Opcode::Copy, said[0].output, &[number(0x2000, 8)]);
    assert_eq!(read(said), all);
}

proptest! {
    #[test]
    fn it_comes_to_what_the_long_way_leaves_without_what_nothing_depends_on(
        chances in prop::collection::vec(any::<[u8; 6]>(), 1..40),
        bigendian in any::<bool>(),
        extra_pop in prop::sample::select(vec![0, 8]),
        result in prop::sample::select(vec![(0, 8), (0, 4), (40, 2)]),
    ) {
        let conventions = Conventions {
            bigendian,
            extra_pop,
            unique: Some(UNIQUE),
            results: vec![register(result.0, result.1)],
            entered: vec![(Place { space: REGISTER, offset: 48, size: 1 }, 0)],
            ..conventions()
        };
        let (mut program, spans) = program(&chances);
        let flow = flow::of(&mut program, &machine(), (ENTRY, &spans)).unwrap();
        let around = (&conventions, ENTRY);
        let long = Begun::decoded(decoded(&flow).unwrap());
        let long = apply(long, around, Upto::Promote, &mut callees()).unwrap();
        let short = asking(&[], &flow, (around, &mut callees())).unwrap().unwrap();

        prop_assert_eq!(short.changes.get(&ENTRY).cloned().flatten(), long.overwrites);
        let (mut long, mut short) = (long.function, short.function);
        prop_assert!(!merged(&mut short) && !tidied(&mut short));
        tidied(&mut long);
        merged(&mut long);
        prop_assert_eq!(told(&mut short), told(&mut long));
    }
}

/// Two registers for whole numbers, the second for the second half of a result as well, as
/// on x86. One for other numbers, if there `are_reals`.
fn passing(by_place: bool, are_reals: bool) -> Conventions {
    let (integers, real) = (vec![register(0, 8), register(8, 8)], register(40, 8));
    let stack = StackArguments {
        first: 8,
        word: 8,
        windows: by_place,
    };
    Conventions {
        unique: Some(UNIQUE),
        arguments: vec![integers[0], integers[1], real, register(32, 8)],
        results: vec![integers[0], real, integers[1]],
        reals: [real][..usize::from(are_reals)].to_vec(),
        integers,
        stack: Some(stack),
        by_place,
        ..conventions()
    }
}

/// What a made-up program knows of a function it calls.
fn called([count, reals, name, gives]: [u8; 4], is_known: bool) -> Called {
    let count = count % if is_known { 5 } else { 7 };
    let params = u32::from(count);
    let is_real = |index: &u32| reals >> index & 1 != 0 && *index < params;
    Called {
        name: [None, Some("f".into()), Some("__udivti3".into())][usize::from(name) % 3].clone(),
        count: match count {
            6 => Count::AsSet,
            5 => Count::AtLeast(1),
            _ => Count::Exactly(params),
        },
        reals: (0..5)
            .filter(is_real)
            .map(|index| (index, [4, 8, LONG][usize::from(name) / 86]))
            .collect(),
        real_result: (is_known && gives > 200).then_some(8),
        gives: Gives::from_number(u32::from(gives) % 5).unwrap(),
        idle: 0..0,
    }
}

/// Have an instruction that is a computed call stop the program.
fn stop_there(ops: &mut Vec<PcodeOp>) {
    if ops[0].opcode == Opcode::CallInd {
        *ops = trap(number(6, 4));
    }
}

/// Have a computed call, or a jump that may be one, go to a function that something is
/// known of.
fn call_a_known_one(op: &mut PcodeOp) {
    if matches!(op.opcode, Opcode::CallInd | Opcode::BranchInd) {
        (op.opcode, op.inputs) = (Opcode::Call, [memory(0x2000, 8)].into_iter().collect());
    }
}

proptest! {
    #[test]
    fn a_call_reads_all_that_it_is_cut_down_to(
        chances in prop::collection::vec(any::<[u8; 6]>(), 1..40),
        known in any::<[[u8; 4]; 4]>(),
        by_place in any::<bool>(),
        [is_known, stops] in any::<[bool; 2]>(),
        seed in any::<u64>(),
    ) {
        let (mut program, spans) = program(&chances);
        if stops {
            program.instructions.values_mut().for_each(stop_there);
        }
        // How wide a number is that an unknown callee is passed goes by who else reads it.
        // There the long way counts calls that only read it until they are cut down.
        if is_known {
            program.instructions.values_mut().flatten().for_each(call_a_known_one);
        }
        let flow = flow::of(&mut program, &machine(), (ENTRY, &spans)).unwrap();
        // Somebody reads both registers of its result, so a return reads them all.
        let mut calls = Callees { gives_pair: true, ..callees() };
        calls.at.extend((0x2000..).zip(known.map(|chance| called(chance, is_known))));
        let conventions = passing(by_place, is_known);
        let around = (&conventions, ENTRY);
        let long = Begun::decoded(decoded(&flow).unwrap());
        let mut long = apply(long, around, Upto::Promote, &mut calls).unwrap().function;
        let repeats = merged(&mut long);
        let short = asking(&[], &flow, (around, &mut calls)).unwrap().unwrap();
        let [mut ours, mut theirs] = [short.function, long].map(|mut function| {
            trim_calls(&mut function, (&conventions, &short.changes), &mut calls).unwrap();
            tidied(&mut function);
            function
        });
        prop_assert_eq!(difference([&ours, &theirs], seed), None);
        prop_assert_eq!(deeds(&ours), deeds(&theirs));
        // What is computed twice stands where it was first, and the calls of the long way
        // read more, so that may be somewhere else.
        prop_assert!(repeats || told(&mut ours) == told(&mut theirs));
    }
}

/// How many registers for results a function reads where it returns, after these instructions.
/// They may hold a whole number, one of another kind, and the upper half of the first.
fn returned(before: &[Vec<PcodeOp>], gives_pair: bool) -> usize {
    let exit = vec![op(Opcode::Return, None, &[varnode(4)])];
    let flow = flow_of([before, &[exit]].concat());
    let mut calls = Callees {
        gives_pair,
        ..callees()
    };
    let gives_real = called([0, 0, 0, 201], true);
    calls.at.insert(0x2004, gives_real);
    let made = asking(&[], &flow, ((&passing(false, true), ENTRY), &mut calls));
    let function = made.unwrap().unwrap().function;
    function[function.exits()[0]].operands.len()
}

#[test]
fn a_return_reads_no_register_that_surely_holds_no_result() {
    let place = |offset, size| Varnode {
        space: REGISTER,
        size,
        offset,
    };
    let (second, real) = (place(8, 8), place(40, 8));
    let make = |opcode, to, inputs: &[Varnode]| vec![op(opcode, Some(to), inputs)];
    let sum = || make(Opcode::IntAdd, second, &[place(16, 8), place(24, 8)]);
    let number = || make(Opcode::Load, real, &[IN_RAM, place(16, 8)]);
    let call = |target| vec![op(Opcode::Call, None, &[memory(target, 8)])];
    // Goes past the one after it.
    let past = || vec![op(Opcode::CBranch, None, &[memory(ENTRY + 8, 8), FLAG])];
    for (before, count) in [
        (vec![], 1),
        // The upper half of a number is worked out, and on every way.
        (vec![sum()], 3),
        (vec![past(), sum()], 1),
        (vec![make(Opcode::Load, second, &[IN_RAM, place(16, 8)])], 1),
        (vec![make(Opcode::IntZExt, second, &[place(16, 4)])], 1),
        // A number of the other kind may come on one way only.
        (vec![number()], 2),
        (vec![past(), number()], 2),
        // A call leaves something else in both, if it is not known to leave them alone.
        (vec![sum(), number(), call(0x2000)], 1),
        (vec![sum(), number(), call(0x2002)], 3),
        (vec![call(0x2004)], 2),
    ] {
        assert_eq!(returned(&before, false), count, "{before:?}");
        assert_eq!(returned(&before, true), 3);
    }
}

#[test]
fn a_return_shows_what_lies_beside_a_number_that_somebody_takes() {
    let [address, real] = [16, 40].map(|offset| Varnode {
        space: REGISTER,
        size: 8,
        offset,
    });
    let call = || op(Opcode::Call, None, &[memory(0x2000, 8)]);
    let store = || op(Opcode::Store, None, &[IN_RAM, address, real]);
    let clear = || op(Opcode::IntXor, Some(real), &[real, real]);
    for (before, count) in [
        (vec![call(), store()], 2),
        // What is stored here is no longer what a call left there, or not yet.
        (vec![call(), clear(), store(), call()], 1),
        (vec![store(), store(), call()], 1),
    ] {
        assert_eq!(returned(&[before], false), count);
    }
}

/// A made-up function whose returns read only what may be a result, and the same one where
/// they read all registers for results. None if an address is further away than 64 bits hold.
fn returned_both_ways(
    chances: &[[u8; 6]],
    known: [[u8; 4]; 4],
    by_place: bool,
) -> Option<[Done; 2]> {
    let (mut program, spans) = program(chances);
    program.instructions.values_mut().flatten().for_each(fit);
    let flow = flow::of(&mut program, &machine(), (ENTRY, &spans)).unwrap();
    let conventions = passing(by_place, true);
    let around = (&conventions, ENTRY);
    let mut calls = callees();
    let known = known.map(|chance| called(chance, true));
    calls.at.extend((0x2000..).zip(known));
    let [ours, theirs] = [false, true].map(|reads_all| {
        calls.gives_pair = reads_all;
        let made = asking(&[Group::Simplify], &flow, (around, &mut calls));
        calls.gives_pair = false;
        apply(made.unwrap().unwrap(), around, Upto::Framed, &mut calls)
    });
    let theirs = theirs.ok()?;
    Some([ours.unwrap(), theirs])
}

#[test]
fn a_return_reads_all_that_is_found_to_be_a_result() {
    let mut runner = TestRunner::default();
    let differ = Cell::new(0);
    let chances = (
        prop::collection::vec(any::<[u8; 6]>(), 1..40),
        any::<[[u8; 4]; 4]>(),
        any::<bool>(),
        any::<u64>(),
    );
    let ran = runner.run(&chances, |(chances, known, by_place, seed)| {
        if let Some([ours, theirs]) = returned_both_ways(&chances, known, by_place) {
            let same = ours.signature == theirs.signature
                && difference([&ours.function, &theirs.function], seed).is_none();
            differ.set(differ.get() + u32::from(!same));
        }
        Ok(())
    });
    ran.unwrap();
    // What a call through a pointer passes is a guess, which may be another one then. And what
    // nobody reads in the end may still count as an argument. That is seen in one function of
    // 16,000.
    assert!(differ.get() <= 2 + runner.config().cases / 1_000);
}

/// What the rules leave of a made-up function: asked as it is made, and only afterwards.
/// A callee takes so many bytes off the stack, and gives back what is in a register.
fn left_both_ways(chances: &[[u8; 6]], (pops, result): (i64, (u64, u32))) -> [Function; 2] {
    let (mut program, spans) = program(chances);
    program.instructions.values_mut().flatten().for_each(fit);
    let flow = flow::of(&mut program, &machine(), (ENTRY, &spans)).unwrap();
    let conventions = Conventions {
        unique: Some(UNIQUE),
        extra_pop: pops,
        results: vec![register(result.0, result.1)],
        ..conventions()
    };
    let around = (&conventions, ENTRY);
    [&[Group::Simplify][..], &[]].map(|groups| {
        let made = asking(groups, &flow, (around, &mut callees()));
        let mut made = made.unwrap().unwrap();
        assert!(!rid_of_the_dead(&mut made.function));
        let done = apply(made, around, Upto::Simplify, &mut callees());
        let mut left = done.unwrap().function;
        // Once is not always enough: an argument that nobody reads goes without counting
        // as a change.
        assert!((0..9).any(|_| simplify_once(&mut left).unwrap()));
        assert!(!any_fits(&mut left, &[Group::Simplify]).unwrap());
        left
    })
}

#[test]
fn asked_as_they_are_made_or_later_the_rules_leave_the_same() {
    let mut runner = TestRunner::default();
    let (do_different, look_different) = (Cell::new(0), Cell::new(0));
    let count = |of: &Cell<u32>, differs: bool| of.set(of.get() + u32::from(differs));
    let chances = (
        prop::collection::vec(any::<[u8; 6]>(), 1..40),
        prop::sample::select(vec![0, 8]),
        prop::sample::select(vec![(0, 8), (0, 4), (40, 2)]),
        any::<u64>(),
    );
    let ran = runner.run(&chances, |(chances, pops, result, seed)| {
        let [mut early, mut late] = left_both_ways(&chances, (pops, result));
        prop_assert_eq!(difference([&early, &late], seed), None);
        count(&do_different, deeds(&early) != deeds(&late));
        count(&look_different, told(&mut early) != told(&mut late));
        Ok(())
    });
    ran.unwrap();
    let cases = runner.config().cases;
    // Where a part of a value is read, the rules come to one of two forms by what they
    // are asked of first. And an argument may be left that all ways hand the same. That is
    // seen in one function of 4,000.
    assert!(do_different.get() <= 3 + cases / 1_000);
    // In a few of 1,000 something is computed in another block. Asked later, they find it
    // above the block that needs it, where it was for an argument that is gone by now.
    assert!(look_different.get() <= 6 + cases / 100);
}
