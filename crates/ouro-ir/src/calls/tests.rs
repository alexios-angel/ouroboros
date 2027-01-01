use super::*;
use crate::function::BlockId;
use crate::function::testing::{Build, readers, text};
use crate::testing::{
    Callees, NOBODY, Question, RAX, RDI, RDX, RSI, RSP, XMM0, XMM1, back, conventions,
    on_the_stack, printed, register, untrimmed, x86, x86_function,
};
use ouro_core::number::ONE;

/// The one type these functions have: 64 bits.
const QUAD: usize = 0;

/// What a register held when the function was entered.
fn input(build: &mut Build, block: BlockId, varnode: Place) -> ValueId {
    build.op(block, Pcode::Input { varnode }, &[], QUAD)
}

/// A return of `values`, that came from 0x1009.
fn ret(build: &mut Build, block: BlockId, values: &[ValueId]) -> OpId {
    build.noted(block, (Pcode::RETURN, Some(0x1009)), values, &[], &[])
}

/// A function of one block whose values a test asks about: one a
/// computation made, one nothing is known of, and one as the caller left
/// it.
fn three_values() -> (Function, [ValueId; 3]) {
    let mut build = Build::new(&[64]);
    let block = build.block(&[]);
    let entry = input(&mut build, block, register(0, 8));
    let unknown = build.op(block, Pcode::Undef, &[], QUAD);
    let made = build.op(block, IntAdd, &[entry, entry], QUAD);
    ret(&mut build, block, &[]);
    (build.done(), [made, unknown, entry])
}

#[test]
fn each_way_of_counting_has_its_number() {
    let fixed = Count::Formatted {
        fixed: 7,
        format: 2,
    };
    let ways = [0, 1, 2, 3, 4].map(|way| Count::from_numbers(way, 7, 2));
    let expected = [
        Count::Exactly(7),
        fixed,
        Count::AtLeast(7),
        Count::Mangled(7),
        Count::AsSet,
    ];
    assert_eq!(ways, expected.map(Some));
    assert_eq!(Count::from_numbers(5, 7, 2), None);
}

#[test]
fn a_value_is_set_unless_nothing_here_wrote_it() {
    let (function, [made, unknown, entry]) = three_values();
    assert_eq!(is_set(&function, made), Ok(true));
    assert_eq!(is_set(&function, unknown), Ok(false));
    assert_eq!(is_set(&function, entry), Ok(false));
}

/// A function whose last block takes three arguments from two blocks:
/// one both set, one only the first sets, and one the last block hands
/// itself round a loop.
fn joined() -> (Function, [ValueId; 3]) {
    let mut build = Build::new(&[64]);
    let first = build.block(&[]);
    let second = build.block(&[]);
    let join = build.block(&[QUAD, QUAD, QUAD]);
    let set = build.constant(first, 1, QUAD);
    build.split(first, set, (join, &[set, set, set]), (second, &[]));
    let unknown = build.op(second, Pcode::Undef, &[], QUAD);
    build.branch(second, join, &[set, unknown, set]);
    let arguments = [0, 1, 2].map(|index| build.argument(join, index));
    let again = [arguments[0], arguments[1], arguments[2]];
    build.branch(join, join, &again);
    (build.done(), arguments)
}

#[test]
fn a_value_that_arrives_from_several_places_is_set_if_all_set_it() {
    let (function, [both, one, round]) = joined();
    assert_eq!(is_set(&function, both), Ok(true));
    assert_eq!(is_set(&function, one), Ok(false));
    // Round the loop it is handed itself, which says nothing against it.
    assert_eq!(is_set(&function, round), Ok(true));
}

#[test]
fn a_block_nothing_leads_to_is_handed_nothing() {
    let mut build = Build::new(&[64]);
    let block = build.block(&[QUAD]);
    let argument = build.argument(block, 0);
    ret(&mut build, block, &[]);
    assert_eq!(is_set(&build.done(), argument), Ok(false));
}

/// A value handed on through `blocks` blocks, one to the next: the
/// argument of the last.
fn handed_through(blocks: usize) -> (Function, ValueId) {
    let mut build = Build::new(&[64]);
    let first = build.block(&[]);
    let mut value = build.constant(first, 1, QUAD);
    let mut from = first;
    for _ in 0..blocks {
        let next = build.block(&[QUAD]);
        build.branch(from, next, &[value]);
        value = build.argument(next, 0);
        from = next;
    }
    ret(&mut build, from, &[]);
    (build.done(), value)
}

#[test]
fn a_value_is_followed_through_any_number_of_blocks() {
    for blocks in [1, 200, 20_000] {
        let (function, value) = handed_through(blocks);
        assert_eq!(is_set(&function, value), Ok(true));
    }
}

#[test]
fn a_branch_that_hands_on_less_than_its_block_takes_is_an_error() {
    let mut build = Build::new(&[64]);
    let first = build.block(&[]);
    let second = build.block(&[QUAD]);
    build.branch(first, second, &[]);
    let argument = build.argument(second, 0);
    ret(&mut build, second, &[]);
    let stop = Stop::Malformed("a branch that hands on less than its block takes");
    assert_eq!(is_set(&build.done(), argument), Err(stop));
}

#[test]
fn the_registers_set_are_all_up_to_the_last_one_set() {
    let (function, [made, unknown, entry]) = three_values();
    assert_eq!(set_count(&function, &[]), Ok(0));
    assert_eq!(set_count(&function, &[unknown, entry]), Ok(0));
    assert_eq!(set_count(&function, &[made, unknown]), Ok(1));
    assert_eq!(set_count(&function, &[unknown, made, entry]), Ok(2));
}

/// Cut down the calls of a function, where nobody knows what one changes.
fn trim(function: &mut Function, calls: &mut Callees) -> Result<FxHashMap<OpId, u64>, Stop> {
    trim_calls(function, (&conventions(), &Changes::default()), calls)
}

/// How many registers the call of this function passes in the end.
fn passed_to(function: &mut Function, target: u64, changes: &Changes) -> usize {
    let around = (&conventions(), changes);
    let targets = trim_calls(function, around, &mut Callees::default()).unwrap();
    let call = targets.iter().find(|call| *call.1 == target).unwrap();
    function[*call.0].operands.len()
}

/// How many registers a call of 0x3000 passes that is handed these, each as
/// the register at this offset was when the function was entered. A call of
/// 0x2000 comes first, which leaves `changes` changed.
fn passed_on(offsets: &[u64], changes: Option<Runs>) -> usize {
    let mut build = Build::new(&[64]);
    let block = build.block(&[]);
    let held: Vec<_> = offsets
        .iter()
        .map(|offset| input(&mut build, block, register(*offset, 8)))
        .collect();
    let first = Pcode::call(0x2000).with_registers(&[], &[]);
    build.noted(block, (first, None), &[], &[], &[]);
    let registers = &conventions().integers[..held.len()];
    let second = Pcode::call(0x3000).with_registers(registers, &[]);
    build.noted(block, (second, None), &held, &[], &[]);
    ret(&mut build, block, &[]);
    let changes = Changes::from_iter([(0x2000, changes)]);
    passed_to(&mut build.done(), 0x3000, &changes)
}

#[test]
fn what_was_put_back_after_a_call_is_passed() {
    assert_eq!(passed_on(&[0, 8], None), 2);
    // The first call leaves the registers alone, or one of them.
    assert_eq!(passed_on(&[0, 8], Some(vec![])), 0);
    assert_eq!(passed_on(&[0, 8], Some(vec![(0, 4)])), 1);
    // The second register holds what came in the first.
    assert_eq!(passed_on(&[0, 0], Some(vec![])), 2);
}

#[test]
fn what_comes_in_another_register_on_one_way_is_passed() {
    // On one way the register for the first argument holds what came in that
    // for the second, on the other a number.
    let passed = |came_in: u64| {
        let mut build = Build::new(&[64]);
        let first = build.block(&[]);
        let second = build.block(&[QUAD]);
        let found = input(&mut build, first, register(came_in, 8));
        let number = build.constant(first, 1, QUAD);
        build.split(first, number, (second, &[found]), (second, &[number]));
        let held = build.argument(second, 0);
        let call = Pcode::call(0x3000).with_registers(&[register(0, 8)], &[]);
        build.noted(second, (call, None), &[held], &[], &[]);
        ret(&mut build, second, &[]);
        passed_to(&mut build.done(), 0x3000, &Changes::default())
    };
    assert_eq!([8, 0].map(passed), [1, 0]);
}

/// How many registers a call passes where each can hold something for it.
fn argument_count(
    function: &Function,
    calls: &mut dyn Calls,
    count: Count,
    values: &[ValueId],
) -> Result<usize, Stop> {
    super::argument_count(function, calls, count, (values, usize::MAX))
}

#[test]
fn what_was_left_from_something_else_does_not_count() {
    let (function, [made, unknown, _]) = three_values();
    let mut calls = Callees::default();
    let mut count = |way, most| {
        let values = (&[made, made, made, unknown][..], most);
        super::argument_count(&function, &mut calls, way, values).unwrap()
    };
    assert_eq!([0, 2, 9].map(|most| count(Count::AsSet, most)), [0, 2, 3]);
    assert_eq!(
        [0, 2, 9].map(|most| count(Count::Mangled(1), most)),
        [1, 2, 2]
    );
    assert_eq!(count(Count::Exactly(4), 0), 4);
    // Who takes any number of arguments may ask for each, so all count. Nothing is
    // known of this format.
    let format = Count::Formatted {
        fixed: 1,
        format: 0,
    };
    assert_eq!([Count::AtLeast(1), format].map(|way| count(way, 0)), [3; 2]);
}

/// How many values the first call of a function reads.
fn read_by_call(function: &Function) -> usize {
    let mut ops = function.ops_in_order().into_iter();
    let call = ops.find(|op| function[*op].kind.is_call()).unwrap();
    function[call].operands.len()
}

/// How many registers a computed call passes, where each holds what came in the one
/// at this offset, or a number, and the callee is made from these.
fn passed_by_pointer(
    mut calls: Callees,
    held: &[Option<u64>],
    callee: impl FnOnce(&mut Build, BlockId, &[ValueId]) -> ValueId,
) -> usize {
    let mut build = Build::new(&[64]);
    let block = build.block(&[]);
    let registers = &conventions().integers[..held.len()];
    let came_in = [0, 8].map(|offset| input(&mut build, block, register(offset, 8)));
    let hold = |offset: &Option<u64>| match offset {
        Some(offset) => came_in[*offset as usize / 8],
        None => build.constant(block, 0x3000, QUAD),
    };
    let mut held: Vec<_> = held.iter().map(hold).collect();
    held.insert(0, callee(&mut build, block, &held));
    let kind = Pcode::computed_call().with_registers(registers, &[]);
    build.noted(block, (kind, Some(0x1009)), &held, &[], &[]);
    ret(&mut build, block, &[]);
    let mut function = build.done();
    trim(&mut function, &mut calls).unwrap();
    read_by_call(&function) - 1
}

/// The same where nobody knows the callee.
fn passed_to_nobody(calls: Callees, held: &[Option<u64>]) -> usize {
    passed_by_pointer(calls, held, |build, block, _| {
        build.constant(block, 0x3000, QUAD)
    })
}

/// What stands in the table that an object begins with, there or so far behind.
fn function_of(build: &mut Build, block: BlockId, object: ValueId, offset: Option<u64>) -> ValueId {
    let table = build.op(block, Pcode::Load, &[object], QUAD);
    let slot = offset.map_or(table, |offset| {
        let offset = build.constant(block, offset, QUAD);
        build.op(block, IntAdd, &[table, offset], QUAD)
    });
    build.op(block, Pcode::Load, &[slot], QUAD)
}

#[test]
fn the_object_whose_function_is_called_is_passed() {
    let passed = |held: [Option<u64>; 2], object: usize, offset: Option<u64>| {
        let calls = Callees {
            handed_on: 0b01,
            written_for: Some(0),
            ..Callees::default()
        };
        passed_by_pointer(calls, &held, |build, block, held| {
            function_of(build, block, held[object], offset)
        })
    };
    // Before it comes the place for what the function gives back.
    assert_eq!(passed([Some(0), Some(8)], 1, Some(16)), 2);
    assert_eq!(passed([Some(0), Some(8)], 1, None), 2);
    assert_eq!(passed([Some(0), None], 1, Some(16)), 2);
    // If it comes first itself, what is in the second is left from something else.
    assert_eq!(passed([Some(0), Some(8)], 0, Some(16)), 1);
    assert_eq!(passed([Some(8), Some(8)], 1, Some(16)), 1);
}

/// How many registers a computed call passes if nothing was written for it alone. These
/// are numbers, but for those that are empty.
fn passed_with_empty(
    integers: [Place; 4],
    empty: &[Place],
    callee: impl FnOnce(&mut Build, BlockId, ValueId) -> ValueId,
) -> usize {
    let conventions = Conventions {
        integers: integers.to_vec(),
        ..conventions()
    };
    let mut build = Build::new(&[64]);
    let block = build.block(&[]);
    let held = integers.map(|place| {
        if empty.contains(&place) {
            build.op(block, Pcode::Undef, &[], QUAD)
        } else {
            build.constant(block, place.offset, QUAD)
        }
    });
    let callee = callee(&mut build, block, held[1]);
    let held = [&[callee], &held[..]].concat();
    let kind = Pcode::computed_call().with_registers(&integers, &[]);
    build.noted(block, (kind, Some(0x1009)), &held, &[], &[]);
    ret(&mut build, block, &[]);
    let mut function = build.done();
    let mut calls = Callees {
        written_for: Some(0),
        ..Callees::default()
    };
    trim_calls(
        &mut function,
        (&conventions, &Changes::default()),
        &mut calls,
    )
    .unwrap();
    read_by_call(&function) - 1
}

#[test]
fn the_second_register_counts_where_a_lower_one_behind_it_was_empty() {
    let places = [0x38, 0x30, 0x10, 0x08].map(|offset| register(offset, 8));
    let [first, second, third, fourth] = places;
    let known = |build: &mut Build, block, _| build.constant(block, 0x3000, QUAD);
    let passed = |empty: &[Place]| passed_with_empty(places, empty, known);
    assert_eq!(passed(&[]), 1);
    assert_eq!([third, fourth].map(|empty| passed(&[empty])), [2, 2]);
    assert_eq!(passed(&[second, third, fourth]), 1);
    // A compiler takes the second before these.
    let places = [first, fourth, third, second];
    assert_eq!(passed_with_empty(places, &[third, second], known), 1);
}

#[test]
fn what_led_to_the_function_to_call_is_not_passed_for_that() {
    let places = [0x38, 0x30, 0x10, 0x08].map(|offset| register(offset, 8));
    let passed = |callee: fn(&mut Build, BlockId, ValueId) -> ValueId| {
        passed_with_empty(places, &places[2..], callee)
    };
    let read = |build: &mut Build, block, from| build.op(block, Pcode::Load, &[from], QUAD);
    assert_eq!(passed(|_, _, second| second), 1);
    assert_eq!(passed(read), 1);
    // The object that begins with the table is passed.
    assert_eq!(
        passed(|build, block, object| function_of(build, block, object, Some(16))),
        2
    );
}

#[test]
fn what_a_function_hands_on_counts_where_it_is_as_it_was_found() {
    let passed = |handed_on, written_for: Option<u8>| {
        let calls = Callees {
            handed_on,
            written_for,
            ..Callees::default()
        };
        passed_to_nobody(calls, &[Some(0), Some(8)])
    };
    assert_eq!(
        [0b00, 0b01, 0b11].map(|handed| passed(handed, None)),
        [0, 1, 2]
    );
    // It counts whether something was written for the call or not.
    assert_eq!(
        [0b00, 0b01, 0b11].map(|handed| passed(handed, Some(0))),
        [0, 1, 2]
    );
}

#[test]
fn what_nothing_was_written_for_passes_the_first_alone() {
    let passed = |held: &[Option<u64>]| {
        [None, Some(0), Some(0b1), Some(0b10)].map(|written_for| {
            let calls = Callees {
                written_for,
                ..Callees::default()
            };
            passed_to_nobody(calls, held)
        })
    };
    assert_eq!(passed(&[None, None]), [2, 1, 1, 2]);
    // That something was written says nothing where the register is as it was found.
    assert_eq!(passed(&[None, Some(8)]), [1; 4]);
    // What came in another register is there for nothing else.
    assert_eq!(passed(&[None, Some(0)]), [2; 4]);
}

#[test]
fn a_count_that_is_known_is_kept_and_what_was_set_fills_in_the_rest() {
    let (function, [made, unknown, entry]) = three_values();
    // Three registers, of which the first two count as set.
    let values = [unknown, made, entry];
    let mut calls = Callees::default();
    let mut count = |way| argument_count(&function, &mut calls, way, &values);

    assert_eq!(count(Count::Exactly(1)), Ok(1));
    // No call passes more than the registers there are.
    assert_eq!(count(Count::Exactly(9)), Ok(3));
    assert_eq!(count(Count::AtLeast(1)), Ok(2));
    assert_eq!(count(Count::AtLeast(3)), Ok(3));
    // One more than the name states is kept only when one more was set.
    assert_eq!(count(Count::Mangled(1)), Ok(2));
    assert_eq!(count(Count::Mangled(2)), Ok(2));
    assert_eq!(count(Count::Mangled(0)), Ok(1));
    assert_eq!(count(Count::Mangled(9)), Ok(3));
    // Who knows nothing of the callee does not take it that something is
    // passed behind a register with nothing in it.
    assert_eq!(count(Count::AsSet), Ok(0));
    let mut as_set = |values: &[_]| argument_count(&function, &mut calls, Count::AsSet, values);
    assert_eq!(as_set(&[made, unknown, made]), Ok(1));
    assert_eq!(as_set(&[entry, made, entry]), Ok(2));
    let (function, [both, one, _]) = joined();
    let mut as_set = |values: &[_]| argument_count(&function, &mut calls, Count::AsSet, values);
    assert_eq!(as_set(&[both, both]), Ok(2));
    assert_eq!(as_set(&[one, both]), Ok(0));
    // None of these asks anything of the program.
    assert_eq!(calls.asked, []);
}

/// A function of one block with the values a call of a function that
/// takes a format might pass: the address of a text that asks for three
/// values, the address of none, a value nothing is known of and one a
/// computation made.
fn formats() -> (Function, [ValueId; 4], Callees) {
    let mut build = Build::new(&[64]);
    let block = build.block(&[]);
    let text = build.constant(block, 0x4000, QUAD);
    let no_text = build.constant(block, 0x5000, QUAD);
    let unknown = build.op(block, Pcode::Undef, &[], QUAD);
    let made = build.op(block, IntAdd, &[text, text], QUAD);
    ret(&mut build, block, &[]);
    let mut calls = Callees::default();
    calls.formats.insert(0x4000, 3);
    (build.done(), [text, no_text, unknown, made], calls)
}

#[test]
fn a_format_adds_an_argument_for_each_value_it_asks_for() {
    let (function, [text, no_text, unknown, made], mut calls) = formats();
    let format = |fixed, format| Count::Formatted { fixed, format };

    // The format is the second argument, and its text asks for three more.
    let values = [unknown, text, unknown, unknown, unknown, unknown];
    let counted = argument_count(&function, &mut calls, format(2, 1), &values);
    assert_eq!(counted, Ok(5));
    assert_eq!(calls.asked, [Question::Conversions(0x4000)]);

    // No text is where the format points: what was set is gone by.
    let values = [no_text, unknown, made, unknown];
    let counted = argument_count(&function, &mut calls, format(1, 0), &values);
    assert_eq!(counted, Ok(3));
    let counted = argument_count(&function, &mut calls, format(4, 0), &values);
    assert_eq!(counted, Ok(4));
    assert_eq!(calls.asked[1..], [Question::Conversions(0x5000); 2]);

    // The format is no constant: nothing is asked.
    let values = [made, unknown, unknown];
    let counted = argument_count(&function, &mut calls, format(2, 0), &values);
    assert_eq!(counted, Ok(2));
    // More is asked for than there are registers for: the rest is on the
    // stack.
    let counted = argument_count(&function, &mut calls, format(2, 0), &[text, made, made]);
    assert_eq!(counted, Ok(3));
    calls.asked.pop();
    // The call has fewer registers than reach the format.
    let counted = argument_count(&function, &mut calls, format(1, 3), &values);
    assert_eq!(counted, Ok(1));
    assert_eq!(calls.asked.len(), 3);
}

#[test]
fn no_format_is_at_an_address_wider_than_64_bits() {
    let (mut function, [text, ..], mut calls) = formats();
    let maker = function.maker(text).unwrap();
    function[maker].kind = Pcode::Const { value: ONE << 64 }.into();
    let count = Count::Formatted {
        fixed: 1,
        format: 0,
    };
    let counted = argument_count(&function, &mut calls, count, &[text]);
    assert_eq!(counted, Ok(1));
    assert_eq!(calls.asked, []);
}

/// A function that calls 0x2000 with two argument registers, the first
/// set and the second not, and returns what the call gives.
fn calling(call: Pcode) -> Function {
    let mut build = Build::new(&[64]);
    let block = build.block(&[]);
    let set = build.constant(block, 5, QUAD);
    let entry = input(&mut build, block, register(8, 8));
    build.op(block, IntAdd, &[set, entry], QUAD);
    let call = build.noted(block, (call, Some(0x1000)), &[set, entry], &[QUAD], &[]);
    let given = build.result(call);
    ret(&mut build, block, &[given]);
    build.done()
}

/// A call of 0x2000 that gives its result in the first register.
fn reads(arguments: &[Place]) -> Pcode {
    Pcode::call(0x2000).with_registers(arguments, &[register(0, 8)])
}

/// One that reads both of the registers for arguments.
fn both() -> Pcode {
    reads(&[register(0, 8), register(8, 8)])
}

#[test]
fn a_call_of_a_function_with_a_name_becomes_a_call_by_that_name() {
    let mut function = calling(both());
    let mut calls = Callees::default();
    let named = Called {
        name: Some("puts".into()),
        count: Count::Exactly(2),
        ..NOBODY
    };
    calls.at.insert(0x2000, named);
    trim(&mut function, &mut calls).unwrap();
    let expected = "^0(): v0 = const 5; v1 = input[2:8:8](); v2 = INT_ADD(v0, v1); \
                    v4 = high.call[named#puts @1000](v0, v1); return[@1009](v4)";
    assert_eq!(text(&function), [expected]);
    assert_eq!(calls.asked, [Question::At(0x2000)]);
    // The new call reads its arguments after everything that read them.
    let set = ValueId::new(0);
    assert_eq!(readers(&function, set), [(5, 0), (2, 0)]);
}

#[test]
fn a_call_of_no_name_stays_a_call_and_keeps_where_it_goes() {
    let mut function = calling(both());
    let mut calls = Callees::default();
    trim(&mut function, &mut calls).unwrap();
    // Nothing is known of the callee, so the one register set is passed.
    let expected = "^0(): v0 = const 5; v1 = input[2:8:8](); v2 = INT_ADD(v0, v1); \
                    v4 = call[->2000 out(2:0:8) @1000](v0); return[@1009](v4)";
    assert_eq!(text(&function), [expected]);
    assert_eq!(calls.asked, [Question::At(0x2000)]);
}

/// A function that calls 0x2000, stores what the call leaves in each of
/// its three result registers, and returns the last of them.
fn giving_three() -> Function {
    let mut build = Build::new(&[64]);
    let block = build.block(&[]);
    let outputs = [register(0, 8), register(64, 8), register(8, 8)];
    let called = Pcode::call(0x2000).with_registers(&[], &outputs);
    let call = build.noted(block, (called, Some(0x1000)), &[], &[QUAD, QUAD, QUAD], &[]);
    let first = build.result(call);
    let results = [0, 1, 2].map(|index| ValueId::new(first.index() + index));
    for value in &results[..2] {
        build.append(block, NewOp::reading(Pcode::Store, &[*value, *value]));
    }
    ret(&mut build, block, &[results[0], results[1], results[2]]);
    build.done()
}

#[test]
fn what_a_callee_does_not_give_is_nothing_known() {
    let after = |gives| {
        let mut function = giving_three();
        let mut calls = Callees::default();
        calls.at.insert(0x2000, Called { gives, ..NOBODY });
        trim(&mut function, &mut calls).unwrap();
        text(&function).remove(0)
    };
    let count = |gives| after(gives).matches("= undef()").count();
    assert_eq!(count(Gives::Unknown), 0);
    assert_eq!(count(Gives::One), 1);
    assert_eq!(count(Gives::Nothing), 3);
    assert!(after(Gives::One).ends_with("return[@1009](v3, v4, v6)"));
    let numbers = [0, 1, 2, 3, 4].map(Gives::from_number);
    let ways = [
        Gives::Nothing,
        Gives::One,
        Gives::Pair,
        Gives::Kept,
        Gives::Unknown,
    ];
    assert_eq!(numbers, ways.map(Some));
    assert_eq!(Gives::from_number(5), None);
}

#[test]
fn a_jump_to_a_function_that_gives_nothing_hands_back_nothing() {
    // How many values the return reads that is at 0x1000 like the call.
    let given = |gives: Gives, jumps_out: bool| {
        let at = "{at = 4096 : ui64} :";
        let call = untrimmed("%c", &[]).replace("}> :", &format!("}}> {at}"));
        let body = call + &back(&["c"]).replace(") :", &format!(") {at}"));
        let mut function = x86_function(&body);
        let mut calls = Callees::default();
        calls.at.insert(0x1000, Called { gives, ..NOBODY });
        calls.jumps_out.extend(jumps_out.then_some(0x1000));
        trim_calls(&mut function, (&x86(), &Changes::default()), &mut calls).unwrap();
        function[function.exits()[0]].operands.len()
    };
    assert_eq!(given(Gives::Nothing, true), 0);
    assert_eq!(given(Gives::Unknown, true), 1);
    // The callee may never come back, and other ways out may give something.
    assert_eq!(given(Gives::Nothing, false), 1);
}

#[test]
fn the_second_register_after_a_call_is_not_set_by_it() {
    let function = giving_three();
    let set = [0, 1, 2].map(|index| is_set(&function, ValueId::new(index)));
    assert_eq!(set, [Ok(true), Ok(true), Ok(false)]);
}

#[test]
fn a_call_that_names_no_registers_is_passed_over() {
    let mut function = calling(Pcode::call(0x2000));
    let before = text(&function);
    let mut calls = Callees::default();
    trim(&mut function, &mut calls).unwrap();
    assert_eq!(text(&function), before);
    assert_eq!(calls.asked, []);
}

#[test]
fn only_the_registers_of_whole_numbers_are_counted() {
    // The second register is none of the two that whole numbers go in.
    let mut function = calling(reads(&[register(40, 8), register(8, 8)]));
    let mut calls = Callees::default();
    let named = Called {
        name: None,
        count: Count::Exactly(2),
        ..NOBODY
    };
    calls.at.insert(0x2000, named);
    trim(&mut function, &mut calls).unwrap();
    let expected = "^0(): v0 = const 5; v1 = input[2:8:8](); v2 = INT_ADD(v0, v1); \
                    v4 = call[->2000 out(2:0:8) @1000](v1); return[@1009](v4)";
    assert_eq!(text(&function), [expected]);
}

#[test]
fn a_call_that_reads_other_than_its_registers_is_an_error() {
    let mut function = calling(reads(&[register(0, 8)]));
    let found = trim_calls(
        &mut function,
        (&conventions(), &Changes::default()),
        &mut Callees::default(),
    );
    let stop = Stop::Malformed("a call that reads other than its registers");
    assert_eq!(found, Err(stop));
}

/// A function that calls through a pointer: one loaded from 0x3000 when
/// `loaded`, and one it was handed otherwise.
fn calling_through(loaded: bool) -> Function {
    let mut build = Build::new(&[64]);
    let block = build.block(&[]);
    let slot = build.constant(block, 0x3000, QUAD);
    let pointer = if loaded {
        build.op(block, Pcode::Load, &[slot], QUAD)
    } else {
        input(&mut build, block, register(16, 8))
    };
    let first = [register(0, 8)];
    let called = Pcode::computed_call().with_registers(&first, &first);
    let call = build.noted(
        block,
        (called, Some(0x1000)),
        &[pointer, slot],
        &[QUAD],
        &[],
    );
    let given = build.result(call);
    build.append(block, NewOp::reading(Pcode::Store, &[slot, given]));
    ret(&mut build, block, &[]);
    build.done()
}

#[test]
fn a_call_through_a_pointer_loaded_from_a_constant_is_of_what_is_imported_there() {
    let mut function = calling_through(true);
    let mut calls = Callees::default();
    let named = Called {
        name: Some("free".into()),
        count: Count::AsSet,
        ..NOBODY
    };
    calls.through.insert(0x3000, named);
    trim(&mut function, &mut calls).unwrap();
    // The call by name no longer reads the pointer.
    let expected = "^0(): v0 = const 12288; v1 = load(v0); \
                    v3 = high.call[named#free @1000](v0); store(v0, v3); return[@1009]()";
    assert_eq!(text(&function), [expected]);
    assert_eq!(calls.asked, [Question::Through(0x3000)]);
}

#[test]
fn a_computed_call_of_no_name_keeps_its_pointer() {
    let mut function = calling_through(true);
    let mut calls = Callees::default();
    trim(&mut function, &mut calls).unwrap();
    let expected = "^0(): v0 = const 12288; v1 = load(v0); \
                    v3 = callind[out(2:0:8) @1000](v1, v0); store(v0, v3); return[@1009]()";
    assert_eq!(text(&function), [expected]);
    assert_eq!(calls.asked, [Question::Through(0x3000)]);
}

#[test]
fn of_any_other_computed_call_nothing_is_known() {
    let mut function = calling_through(false);
    let mut calls = Callees::default();
    // The slot is known, but the pointer was not loaded from it.
    calls.through.insert(0x3000, NOBODY);
    trim(&mut function, &mut calls).unwrap();
    let expected = "^0(): v0 = const 12288; v1 = input[2:10:8](); \
                    v3 = callind[out(2:0:8) @1000](v1, v0); store(v0, v3); return[@1009]()";
    assert_eq!(text(&function), [expected]);
    assert_eq!(calls.asked, [Question::Nobody]);
}

#[test]
fn what_stops_the_program_is_passed_nothing() {
    let passed = |reads: &[usize]| {
        let mut function = calling_through(false);
        // The pointer is what an operation of the processor gives.
        let (given, userop) = (OpId::new(1), "trap".into());
        function[given].kind = Pcode::CallOther { userop }.into();
        let reads: Vec<_> = reads.iter().map(|value| ValueId::new(*value)).collect();
        function.set_operands(given, &reads);
        let mut calls = Callees::default();
        trim(&mut function, &mut calls).unwrap();
        let text = text(&function).concat();
        (text.contains("@1000](v1);"), calls.asked)
    };
    let (slot, pointer) = (0, 1);
    assert_eq!(passed(&[]), (true, vec![]));
    assert_eq!(passed(&[slot]), (true, vec![]));
    // One that looks an address up is told what the program made.
    assert_eq!(passed(&[slot, pointer]), (false, vec![Question::Nobody]));
}

#[test]
fn nothing_is_imported_at_an_address_wider_than_64_bits() {
    let mut function = calling_through(true);
    function[OpId::new(0)].kind = Pcode::Const { value: ONE << 64 }.into();
    let mut calls = Callees::default();
    trim(&mut function, &mut calls).unwrap();
    assert_eq!(calls.asked, [Question::Nobody]);
}

/// Numbers and whole numbers for a call to pass, and one nothing is known of.
const VALUES: &str = "%x = \"pcode.subpiece\"(%xmm0, %zero) : (i128, i32) -> i64\n\
     %r = \"pcode.float_add\"(%x, %x) : (i64, i64) -> i64\n\
     %n = \"pcode.int_add\"(%rdi, %rsi) : (i64, i64) -> i64\n\
     %none = \"pcode.undef\"() : () -> i64\n";

/// A call before its arguments are found: it reads every register of
/// [`x86`], which hold `held` and the stack pointer.
fn call(given: &str, held: [&str; 4]) -> String {
    let [whole, other, real, second] = held;
    let registers = [
        (whole, RDI),
        (other, RSI),
        (real, XMM0),
        (second, XMM1),
        ("rsp", RSP),
    ];
    untrimmed(given, &registers)
}

/// The call of `held` once it passes only `values`, those at `reals` as
/// floating-point numbers. A call by `name` is one of no address.
fn passing(name: &str, values: &str, reals: &str) -> String {
    let is_named = !name.is_empty();
    let operation = if is_named { "high.call" } else { "pcode.call" };
    let mut held = vec![];
    if is_named {
        held.push(format!("callee = \"{name}\""));
    }
    if !reals.is_empty() {
        held.push(format!("reals = array<i32: {reals}>"));
    }
    if !is_named {
        held.push("target = 4096 : ui64".to_owned());
    }
    let types = values.split(", ").map(|value| match value {
        "%half_word" => "i32",
        "%quarter" => "i16",
        "%long" => "i80",
        _ => "i64",
    });
    let types = types.collect::<Vec<_>>().join(", ");
    let held = held.join(", ");
    format!("%a, %b = \"{operation}\"({values}) <{{{held}}}> : ({types}) -> (i64, i64)\n")
}

/// The text of a function that does `body` and hands back what its last call
/// gives.
fn whole(body: &str) -> Function {
    x86_function(&(VALUES.to_owned() + body + &back(&["a", "b"])))
}

/// The function of `body` once its calls, all of `called`, are cut down.
fn trimmed(
    body: &str,
    conventions: &Conventions,
    called: &Called,
    takes: &[u32],
) -> Result<String, Stop> {
    let mut function = whole(body);
    let mut calls = Callees::default();
    calls.at.insert(4096, called.clone());
    calls.takes.insert(FORMAT, takes.to_vec());
    calls.formats.insert(FORMAT, takes.len() as u32);
    trim_calls(
        &mut function,
        (conventions, &Changes::default()),
        &mut calls,
    )?;
    Ok(printed(&function))
}

/// Where `%address` points: at the text of a format.
const FORMAT: u64 = 0x10_1180;

/// A callee of no name that takes `count` arguments, of which `reals` are
/// floating-point numbers of eight bytes.
fn taking(count: Count, reals: &[u32]) -> Called {
    let reals = reals.iter().map(|index| (*index, 8)).collect();
    Called {
        count,
        reals,
        ..NOBODY
    }
}

/// The function of the library that writes by a format, its first argument.
fn printf() -> Called {
    let count = Count::Formatted {
        fixed: 1,
        format: 0,
    };
    Called {
        name: Some("printf".into()),
        count,
        ..NOBODY
    }
}

#[test]
fn a_call_passes_the_numbers_its_callee_takes() {
    let set = ["n", "rsi", "r", "x"];
    for (called, held, values, reals) in [
        (taking(Count::Exactly(2), &[0]), set, "%r, %n", "0"),
        (taking(Count::Exactly(2), &[1]), set, "%n, %r", "1"),
        (taking(Count::Exactly(1), &[]), set, "%n", ""),
        // Of a callee nothing is known of, what the caller set counts, and
        // the numbers come first.
        (NOBODY, ["n", "rsi", "r", "none"], "%r, %n", "0"),
        (NOBODY, ["n", "rsi", "r", "half"], "%r, %half, %n", "0, 1"),
        (NOBODY, ["n", "rsi", "none", "none"], "%n", ""),
        (NOBODY, ["n", "rsi", "half", "none"], "%half, %n", "0"),
        // Compilers move two pointers at once through such a register.
        (NOBODY, ["n", "rsi", "address", "none"], "%n", ""),
        // A header says that one comes before any that vary.
        (
            taking(Count::AtLeast(1), &[]),
            ["n", "none", "r", "none"],
            "%n, %r",
            "1",
        ),
        // A C++ name does not say that an object comes before its numbers.
        (
            taking(Count::Mangled(2), &[1]),
            ["n", "none", "r", "none"],
            "%n, %r",
            "1",
        ),
        (
            taking(Count::Mangled(2), &[1]),
            ["n", "n", "r", "none"],
            "%n, %n, %r",
            "2",
        ),
    ] {
        let found = trimmed(&call("%a, %b", held), &x86(), &called, &[]);
        let expected = printed(&whole(&passing("", values, reals)));
        assert_eq!(found, Ok(expected), "{called:?} with {held:?}");
    }
}

#[test]
fn what_was_left_does_not_count_beside_a_number_either() {
    let passed = |called: &Called, written_for| {
        let mut function = whole(&call("%a, %b", ["n", "n", "r", "none"]));
        let ops = function.ops_in_order();
        let made = ops.iter().find(|op| function[**op].kind.is_call());
        function[*made.unwrap()].at = Some(0x1000);
        let mut calls = Callees {
            written_for,
            ..Callees::default()
        };
        calls.at.insert(4096, called.clone());
        let conventions = (&x86(), &Changes::default());
        trim_calls(&mut function, conventions, &mut calls).unwrap();
        read_by_call(&function)
    };
    for called in [NOBODY, taking(Count::Mangled(2), &[1])] {
        let found = [None, Some(0b1)].map(|written_for| passed(&called, written_for));
        assert_eq!(found, [3, 2], "{called:?}");
    }
}

#[test]
fn a_number_that_is_used_otherwise_is_not_passed_by_a_guess() {
    let stored = "\"pcode.store\"(%rdi, %r) : (i64, i64) -> ()\n";
    let body = stored.to_owned() + &call("%a, %b", ["rdi", "rsi", "r", "x"]);
    let nothing = "%a, %b = \"pcode.call\"() <{target = 4096 : ui64}> : () -> (i64, i64)\n";
    let expected = printed(&whole(&(stored.to_owned() + nothing)));
    assert_eq!(trimmed(&body, &x86(), &NOBODY, &[]), Ok(expected));
}

#[test]
fn where_a_place_decides_the_register_each_argument_is_in_the_one_of_its_place() {
    let windows = Conventions {
        by_place: true,
        ..x86()
    };
    for (called, held, values, reals) in [
        (
            taking(Count::Exactly(2), &[1]),
            ["n", "rsi", "x", "r"],
            "%n, %r",
            "1",
        ),
        (NOBODY, ["n", "rsi", "x", "r"], "%n, %r", "1"),
        // The first place holds a whole number, so what is in the other
        // register of that place is none.
        (NOBODY, ["n", "rsi", "r", "none"], "%n", ""),
        (NOBODY, ["none", "none", "none", "r"], "%none, %r", "1"),
    ] {
        let found = trimmed(&call("%a, %b", held), &windows, &called, &[]);
        let expected = printed(&whole(&passing("", values, reals)));
        assert_eq!(found, Ok(expected), "{called:?} with {held:?}");
    }
}

/// What reads a word of the stack, `offset` past the stack pointer.
fn word(name: &str, offset: u32, bits: u32) -> String {
    format!(
        "%o{offset} = \"pcode.const\"() <{{value = {offset} : i64}}> : () -> i64\n\
         %p{offset} = \"pcode.int_add\"(%rsp, %o{offset}) : (i64, i64) -> i64\n\
         %{name} = \"pcode.load\"(%p{offset}) : (i64) -> i{bits}\n"
    )
}

/// Say that a call of `printf` whose format asks for `takes` becomes one that
/// is passed `values`, those at `reals` as floating-point numbers, once
/// `before` is done.
fn prints(conventions: &Conventions, takes: &[u32], before: &str, (values, reals): (&str, &str)) {
    let held = call("%a, %b", ["address", "n", "r", "x"]);
    let found = trimmed(&held, conventions, &printf(), takes);
    let expected = before.to_owned() + &passing("printf", values, reals);
    assert_eq!(found, Ok(printed(&whole(&expected))), "{takes:?}");
}

#[test]
fn what_the_registers_do_not_hold_is_read_off_the_stack() {
    let takes = [64, 32, 64, 16];
    let values = ("%address, %n, %half_word, %word, %quarter", "");
    // A number narrower than its word is in the low bytes of that.
    let little = [
        word("half_word", 8, 32),
        word("word", 16, 64),
        word("quarter", 24, 16),
    ];
    prints(&on_the_stack(), &takes, &little.concat(), values);
    let big = [
        word("half_word", 12, 32),
        word("word", 16, 64),
        word("quarter", 30, 16),
    ];
    let high_byte_first = Conventions {
        memory_bigendian: true,
        ..on_the_stack()
    };
    prints(&high_byte_first, &takes, &big.concat(), values);
    // With no place for them named, they are passed over.
    prints(&x86(), &takes, "", ("%address, %n", ""));
    // Words of four bytes follow each other four bytes apart.
    let stack = StackArguments {
        first: 8,
        word: 4,
        windows: false,
    };
    let narrow = Conventions {
        stack: Some(stack),
        ..x86()
    };
    let before = word("half_word", 8, 32) + &word("quarter", 12, 16);
    let values = ("%address, %n, %half_word, %quarter", "");
    prints(&narrow, &[64, 32, 16], &before, values);
}

#[test]
fn a_format_whose_values_have_no_registers_reads_nothing_off_the_stack() {
    // Nobody says which registers hold the number that is asked for, so
    // nobody knows which of the values are on the stack.
    let whole_only = Conventions {
        reals: vec![],
        ..on_the_stack()
    };
    prints(&whole_only, &[32, 32, REAL], "", ("%address, %n", ""));
    // Without a register for the format itself, what it asks for is not known:
    // the format is all that is passed.
    let bare = Conventions {
        integers: vec![],
        ..whole_only
    };
    let held = call("%a, %b", ["address", "n", "r", "x"]);
    let expected = word("format", 8, 64) + &passing("printf", "%format", "");
    let found = trimmed(&held, &bare, &printf(), &[32, 32]);
    assert_eq!(found, Ok(printed(&whole(&expected))));
}

#[test]
fn the_registers_of_numbers_run_out_before_those_of_whole_ones() {
    let takes = [REAL, REAL, REAL, 32];
    let values = ("%address, %r, %x, %word, %n", "1, 2, 3");
    prints(&on_the_stack(), &takes, &word("word", 8, 64), values);
    prints(&x86(), &takes, "", ("%address, %r, %x, %n", "1, 2"));
    prints(&on_the_stack(), &[REAL, 64], "", ("%address, %r, %n", "1"));
}

#[test]
fn where_a_place_decides_what_no_register_holds_follows_the_places() {
    // The format and the first number have the two places in registers. Room
    // is kept on the stack for what four registers hold.
    let stack = StackArguments {
        first: 0x28,
        word: 8,
        windows: true,
    };
    let windows = Conventions {
        by_place: true,
        stack: Some(stack),
        ..x86()
    };
    let before = word("half_word", 0x28, 32) + &word("word", 0x30, 64);
    let values = ("%address, %x, %half_word, %word", "1, 3");
    prints(&windows, &[REAL, 32, REAL], &before, values);
}

#[test]
fn a_signature_says_what_is_on_the_stack_when_numbers_are_among_it() {
    let linux = on_the_stack();
    let held = call("%a, %b", ["n", "rsi", "r", "x"]);
    let called = taking(Count::Exactly(4), &[0]);
    let expected = word("word", 8, 64) + &passing("", "%r, %n, %rsi, %word", "0");
    assert_eq!(
        trimmed(&held, &linux, &called, &[]),
        Ok(printed(&whole(&expected)))
    );
    // As many as no compiler lets a call have are no signature's.
    let odd = |count| taking(Count::Exactly(count), &[0]);
    let stop = Stop::Malformed("a call of more arguments than any has");
    for count in [0x1_0000, u32::MAX] {
        assert_eq!(trimmed(&held, &linux, &odd(count), &[]), Err(stop.clone()));
    }
    // One fewer may be. Here only those in registers are looked for.
    let expected = passing("", "%r, %n, %rsi", "0");
    assert_eq!(
        trimmed(&held, &x86(), &odd(0xFFFF), &[]),
        Ok(printed(&whole(&expected)))
    );
}

#[test]
fn a_call_passes_as_many_words_on_the_stack_as_the_registers_do_not_hold() {
    let held = call("%a, %b", ["n", "rsi", "none", "none"]);
    let passes = |conventions: &Conventions, count, before: &str, values| {
        let found = trimmed(&held, conventions, &taking(count, &[]), &[]);
        let expected = before.to_owned() + &passing("", values, "");
        assert_eq!(found, Ok(printed(&whole(&expected))), "{count:?}");
    };
    let two = word("one", 8, 64) + &word("two", 16, 64);
    let (all, held_only) = ("%n, %rsi, %one, %two", "%n, %rsi");
    for count in [Count::Exactly(4), Count::AtLeast(4), Count::Mangled(4)] {
        passes(&on_the_stack(), count, &two, all);
        passes(&x86(), count, "", held_only);
    }
    passes(&on_the_stack(), Count::Exactly(2), "", held_only);
    // As many as no compiler lets a call have are no signature's.
    let odd = taking(Count::Exactly(0x1_0000), &[]);
    let stop = Stop::Malformed("a call of more arguments than any has");
    assert_eq!(trimmed(&held, &on_the_stack(), &odd, &[]), Err(stop));
}

#[test]
fn what_a_format_asks_for_comes_after_what_is_always_passed() {
    let called = Called {
        count: Count::Formatted {
            fixed: 3,
            format: 0,
        },
        ..printf()
    };
    let held = call("%a, %b", ["address", "n", "none", "none"]);
    let before = word("word", 8, 64) + &word("half_word", 16, 32);
    let expected = before + &passing("printf", "%address, %n, %word, %half_word", "");
    let found = trimmed(&held, &on_the_stack(), &called, &[32]);
    assert_eq!(found, Ok(printed(&whole(&expected))));
}

#[test]
fn what_a_callee_does_not_read_is_passed_only_where_the_caller_set_it() {
    let held = call("%a, %b", ["rdi", "n", "none", "none"]);
    let passes = |idle, before: &str, values| {
        let called = Called {
            idle,
            ..taking(Count::Exactly(3), &[])
        };
        let expected = word("word", 8, 64) + before + &passing("", values, "");
        let found = trimmed(&held, &on_the_stack(), &called, &[]);
        assert_eq!(found, Ok(printed(&whole(&expected))));
    };
    let lost = "%lost = \"pcode.undef\"() : () -> i64\n";
    passes(0..2, lost, "%lost, %n, %word");
    // What it reads may be what this function was called with itself.
    passes(1..2, "", "%rdi, %n, %word");
}

#[test]
fn a_long_double_is_on_the_stack_where_two_words_begin() {
    let called = Called {
        count: Count::Exactly(5),
        reals: vec![(0, 8), (4, 10)],
        ..NOBODY
    };
    let held = call("%a, %b", ["n", "rsi", "r", "x"]);
    let before = word("one", 8, 64) + &word("long", 24, 80);
    let expected = before + &passing("", "%r, %n, %rsi, %one, %long", "0, 4");
    let found = trimmed(&held, &on_the_stack(), &called, &[]);
    assert_eq!(found, Ok(printed(&whole(&expected))));
}

#[test]
fn what_a_call_left_in_a_register_is_no_argument_by_a_guess() {
    let first = call("%c, %d, %left", ["none"; 4]);
    let body = first.clone() + &call("%a, %b", ["left", "n", "none", "none"]);
    let gave = |values: &str, types: &str| {
        format!(
            "%c, %d, %left = \"pcode.call\"({values}) <{{target = 4096 : ui64}}> : \
             ({types}) -> (i64, i64, i64)\n"
        )
    };
    // Only a callee known to take it says that the call before gives it.
    let known = gave("%none, %none", "i64, i64") + &passing("", "%left, %n", "");
    let found = trimmed(&body, &x86(), &taking(Count::Exactly(2), &[]), &[]);
    assert_eq!(found, Ok(printed(&whole(&known))));
    let lost = "%lost = \"pcode.undef\"() : () -> i64\n";
    let guessed = gave("", "") + lost + &passing("", "%lost, %n", "");
    let found = trimmed(&body, &x86(), &taking(Count::AtLeast(0), &[]), &[]);
    assert_eq!(found, Ok(printed(&whole(&guessed))));
    // Where nothing at all is known, nothing is passed behind it.
    let nothing = gave("", "")
        + &passing("", "%n", "")
            .replace("%n", "")
            .replace("(i64)", "()");
    assert_eq!(
        trimmed(&body, &x86(), &NOBODY, &[]),
        Ok(printed(&whole(&nothing)))
    );
}

#[test]
fn a_call_passes_nothing_in_registers_where_the_convention_has_none_for_it() {
    // 32-bit x86 passes all on the stack, and gives back in two registers
    // all the same.
    let bare = Conventions {
        integers: vec![],
        reals: vec![],
        ..x86()
    };
    let divides = Called {
        name: Some("__udivti3".into()),
        count: Count::Exactly(2),
        ..NOBODY
    };
    let found = trimmed(&call("%a, %b, %c", ["none"; 4]), &bare, &divides, &[]);
    let expected =
        "%a, %b, %c = \"high.call\"() <{callee = \"__udivti3\"}> : () -> (i64, i64, i64)\n";
    assert_eq!(found, Ok(printed(&whole(expected))));
}

#[test]
fn a_callee_that_gives_a_number_gives_it_alone() {
    let gives = Called {
        real_result: Some(4),
        ..taking(Count::Exactly(1), &[])
    };
    let found = trimmed(
        &call("%a, %b", ["n", "rsi", "none", "none"]),
        &x86(),
        &gives,
        &[],
    );
    let expected = "%f = \"pcode.call\"(%n) <{returns_real, target = 4096 : ui64}> : (i64) -> i32\n\
                    %b = \"pcode.int_zext\"(%f) : (i32) -> i64\n\
                    %a = \"pcode.undef\"() : () -> i64\n";
    assert_eq!(found, Ok(printed(&whole(expected))));
}

#[test]
fn a_number_is_not_looked_for_where_a_call_gives_none() {
    let gives = Called {
        real_result: Some(8),
        ..taking(Count::Exactly(1), &[])
    };
    let other = "%b = \"pcode.undef\"() : () -> i64\n";
    let body = other.to_owned() + &call("%a", ["n", "rsi", "none", "none"]);
    let expected =
        other.to_owned() + "%a = \"pcode.call\"(%n) <{target = 4096 : ui64}> : (i64) -> i64\n";
    assert_eq!(
        trimmed(&body, &x86(), &gives, &[]),
        Ok(printed(&whole(&expected)))
    );
}

#[test]
fn a_second_register_the_callee_leaves_alone_holds_what_it_did() {
    let keeps = Called {
        gives: Gives::Kept,
        ..taking(Count::Exactly(1), &[])
    };
    let registers = [("n", RDI), ("rsi", RSI), ("r", RDX), ("rsp", RSP)];
    let after = "%b = \"pcode.int_add\"(%c, %n) : (i64, i64) -> i64\n";
    let found = trimmed(
        &(untrimmed("%a, %f, %c", &registers) + after),
        &x86(),
        &keeps,
        &[],
    );
    let called =
        "%a, %f, %c = \"pcode.call\"(%n) <{target = 4096 : ui64}> : (i64) -> (i64, i64, i64)\n";
    let expected = called.to_owned() + &after.replace("%c", "%r");
    assert_eq!(found, Ok(printed(&whole(&expected))));
}

#[test]
fn a_constant_that_is_stored_once_a_call_kept_it_is_passed_to_no_later_one() {
    let keeps = Called {
        gives: Gives::Kept,
        ..taking(Count::AsSet, &[])
    };
    let held = [("half", XMM0), ("half", RDX), ("rsp", RSP)];
    let store = "\"pcode.store\"(%rsi, %c) : (i64, i64) -> ()\n";
    let body = untrimmed("%a, %f, %c", &held) + store + &untrimmed("%b", &held);
    let found = trimmed(&body, &x86(), &keeps, &[]).unwrap();
    assert_eq!(found.matches("reals = ").count(), 1, "{found}");
}

#[test]
fn a_call_of_the_compilers_own_division_is_a_division() {
    // Each of the two numbers is in two registers, its low word first.
    let four = [("n", RDI), ("rsi", RSI), ("r", RDX), ("x", RAX)];
    let conventions = Conventions {
        integers: four.map(|(_, register)| register).to_vec(),
        ..x86()
    };
    let divides = |name: &str| Called {
        name: Some(name.into()),
        ..NOBODY
    };
    let body = untrimmed("%a, %b, %c", &four);
    let found = trimmed(&body, &conventions, &divides("__udivti3"), &[]).unwrap();
    assert!(found.contains("\"pcode.int_div\"") && !found.contains("call"));
    assert!(found.contains("(i128, i128) -> i128"), "{found}");
    // The name says that its words are of 32 bits.
    let found = trimmed(&body, &conventions, &divides("__udivdi3"), &[]).unwrap();
    assert!(found.contains("callee = \"__udivdi3\"") && !found.contains("int_div"));
}
