//! The objects found in the stack frame of functions written out as text.

use super::reaches::Reached;
use super::recover_frame;
use crate::Conventions;
use crate::function::{Function, OpId, ValueId};
use crate::kinds::{High, Kind, Pcode};
use crate::testing::{Callees, back, x86, x86_function};
use ouro_core::Opcode::{self, IntNotEqual};
use ouro_core::number::Number;

/// x86-64 and functions that are told how much they may write.
fn conventions() -> Conventions {
    let writes = [
        ("fgets", 0, 1),
        ("read", 1, 2),
        ("__fgets_chk", 0, 1),
        ("__fgets_chk", 0, 2),
    ];
    Conventions {
        writes: writes
            .map(|(name, to, size)| (name.into(), to, size))
            .into(),
        ..x86()
    }
}

/// A function once its frame is recovered, and the objects in that. Its
/// stack pointer is first put `depth` bytes from where it was. That at 0x1000
/// reaches 40 bytes behind its second argument, and uses the last word there. Of
/// that at 0x3000 the first argument says how many pairs of bytes are behind its
/// second.
fn recovered(body: &str, conventions: &Conventions, depth: i64) -> (Function, Vec<(i64, i64)>) {
    let mut function = x86_function(&(body.to_owned() + &back(&["rax"])));
    let second = Reached {
        bytes: 40,
        words: 0b10000,
        ..Reached::default()
    };
    let told = Reached {
        each: [2, 0, 0, 0, 0, 0],
        ..Reached::default()
    };
    let reaches = [(4096, second), (12288, told)];
    let reaches = reaches.map(|(at, second)| (at, vec![Reached::default(), second]));
    let mut calls = Callees {
        depth,
        reaches: reaches.into_iter().collect(),
        ..Callees::default()
    };
    let frame = recover_frame(&mut function, conventions, &mut calls, &mut |_| Ok(false));
    (function, frame.unwrap())
}

/// The objects in the frame of a function.
fn framed(body: &str) -> Vec<(i64, i64)> {
    recovered(body, &conventions(), 0).1
}

fn number(name: &str, value: i64, bits: u32) -> String {
    format!("%{name} = \"pcode.const\"() <{{value = {value} : i{bits}}}> : () -> i{bits}\n")
}

fn add(name: &str, one: &str, other: &str) -> String {
    format!("%{name} = \"pcode.int_add\"(%{one}, %{other}) : (i64, i64) -> i64\n")
}

fn store(address: &str, value: &str) -> String {
    format!("\"pcode.store\"(%{address}, %{value}) : (i64, i64) -> ()\n")
}

/// The address `offset` bytes from the stack pointer.
fn at(name: &str, offset: i64) -> String {
    let step = format!("to_{name}");
    number(&step, offset, 64) + &add(name, "rsp", &step)
}

fn called(name: &str, arguments: &[&str]) -> String {
    let given: Vec<_> = arguments.iter().map(|one| format!("%{one}")).collect();
    let types = vec!["i64"; given.len()].join(", ");
    let given = given.join(", ");
    format!("\"high.call\"({given}) <{{callee = \"{name}\"}}> : ({types}) -> ()\n")
}

/// The address `offset` bytes from the stack pointer, where a register is kept
/// for the caller.
fn saved(offset: i64) -> String {
    let place = "#pcode.varnode<\"register\", 24, 8>";
    let rbx = format!("%rbx = \"pcode.input\"() <{{varnode = {place}}}> : () -> i64\n");
    rbx + &at("saved", offset) + &store("saved", "rbx")
}

/// The addresses 96, 64 and 16 bytes down, the last of a slot that keeps a
/// register for the caller.
fn slots() -> String {
    at("line", -96) + &at("other", -64) + &saved(-16)
}

/// The two objects of those, and the one they are when nothing parts them.
const APART: [(i64, i64); 2] = [(-96, 32), (-64, 48)];
const WHOLE: [(i64, i64); 1] = [(-96, 80)];

#[test]
fn only_a_convention_with_the_return_address_on_the_stack_has_the_boundary() {
    let rows = at("row", -88) + &at("later", -80) + &add("item", "later", "rdi");
    let rows = rows + &store("item", "rdi") + &called("puts", &["row"]);
    let popped = |extra_pop| {
        let conventions = Conventions {
            extra_pop,
            ..conventions()
        };
        recovered(&rows, &conventions, 0).1
    };
    assert_eq!(popped(0), [(-88, 8), (-80, 80)]);
    assert_eq!(popped(8), [(-88, 88)]);
}

#[test]
fn which_argument_says_how_much_a_call_writes_depends_on_what_is_called() {
    let others = slots() + &store("rdi", "other") + &number("size", 40, 64);
    let calls = |name, arguments: &[&str]| framed(&(others.clone() + &called(name, arguments)));
    assert_eq!(calls("fgets", &["line", "size", "rax"]), WHOLE);
    assert_eq!(calls("puts", &["line", "size", "rax"]), APART);
    assert_eq!(calls("fgets", &["line", "rax", "size"]), APART);
    assert_eq!(calls("read", &["line", "rdi", "size"]), APART);
    assert_eq!(calls("read", &["rdi", "line", "size"]), WHOLE);
    // What is kept for the caller is in no object.
    let far = others.clone() + &number("much", 4096, 64);
    assert_eq!(
        framed(&(far + &called("fgets", &["line", "much", "rax"]))),
        WHOLE
    );
}

#[test]
fn a_call_may_be_told_twice_how_much_it_writes() {
    let told = |one, other| {
        let sizes = number("one", one, 64) + &number("other_one", other, 32);
        let call = called("__fgets_chk", &["line", "one", "other_one"]);
        let call = call.replace("(i64, i64, i64)", "(i64, i64, i32)");
        framed(&(slots() + &store("rdi", "other") + &sizes + &call))
    };
    assert_eq!(told(40, 32), WHOLE);
    assert_eq!(told(32, 40), WHOLE);
    assert_eq!(told(32, 32), APART);
    // Nobody knows how many there are.
    assert_eq!([told(-1, 32), told(32, -1), told(-1, -1)], [APART; 3]);
    assert_eq!([told(-1, 40), told(40, -1)], [WHOLE; 2]);
}

/// The call of a function of the program.
fn own_called(target: u64, given: &str) -> String {
    format!(
        "\"pcode.call\"({given}) <{{target = {target} : ui64, inputs = []}}> : \
         (i64, i64) -> ()\n"
    )
}

#[test]
fn a_function_of_the_program_is_told_how_many_bytes_there_are() {
    let others = slots() + &store("rdi", "other");
    let told = |pairs, given| {
        let size = number("size", pairs, 64);
        framed(&(others.clone() + &size + &own_called(12288, given)))
    };
    assert_eq!(told(20, "%size, %line"), WHOLE);
    assert_eq!(told(16, "%size, %line"), APART);
    assert_eq!(told(-1, "%size, %line"), APART);
    assert_eq!(told(20, "%line, %size"), APART);
    assert_eq!(told(20, "%rdi, %line"), APART);
}

/// A loop that stores so many words from `line` on, as x86's `rep stos` does.
fn cleared(times: i64) -> String {
    let head = "cf.br ^head(%line, %times : i64, i64)\n^head(%p : i64, %n : i64):\n";
    let on = "%more = \"pcode.trunc\"(%left) : (i64) -> i1\n\
              cf.cond_br %more, ^head(%q, %left : i64, i64), ^done\n^done:\n";
    let numbers = number("times", times, 64) + &number("down", -1, 64);
    let body = store("p", "rsi") + &add("q", "p", "eight") + &add("left", "n", "down");
    numbers + head + &body + on
}

#[test]
fn an_argument_is_in_an_object_that_is_sure_to_go_on_to_it() {
    // It is stored so many bytes behind `line`, and the function loads it
    // again, as it does with one that it only keeps.
    let stored = |behind: i64, more: &str| {
        let slots = at("line", -96) + &at("next", behind - 96) + &saved(-16);
        let again = "%again = \"pcode.load\"(%next) : (i64) -> i64\n";
        framed(&(slots + &store("next", "rdi") + more + again))
    };
    let apart = |behind| [(-96, behind)];
    // Who is given the address uses the word there.
    let given = own_called(4096, "%rax, %line");
    assert_eq!(stored(32, &given), WHOLE);
    // It may do that with longer ones only, where it is told how long this is.
    let sized = |size| number("size", size, 64) + &own_called(4096, "%size, %line");
    assert_eq!(stored(32, &sized(32)), apart(32));
    assert_eq!(stored(32, &sized(40)), WHOLE);
    // It goes on to there, but nothing says that it uses the word, as where an
    // index says how far it goes.
    assert_eq!(stored(24, &given), apart(24));
    assert_eq!(stored(36, &given), apart(36));
    assert_eq!(stored(32, &own_called(4096, "%line, %rax")), apart(32));
    assert_eq!(stored(32, &own_called(8192, "%rax, %line")), apart(32));
    let indexed = called("puts", &["line"]) + &add("item", "line", "rsi");
    let indexed = indexed + &number("past", 40, 64) + &add("there", "item", "past");
    assert_eq!(stored(32, &(indexed + &store("there", "eight"))), apart(32));
    // A call is told how much it may write.
    let told = |size| number("size", size, 64) + &called("fgets", &["line", "size", "rax"]);
    assert_eq!(stored(32, &told(33)), WHOLE);
    assert_eq!(stored(32, &told(32)), apart(32));
    let told = |pairs| number("size", pairs, 64) + &own_called(12288, "%size, %line");
    assert_eq!(stored(32, &told(17)), WHOLE);
    assert_eq!(stored(32, &told(16)), apart(32));
    let further = called("puts", &["line"]) + &at("further", -56) + &number("size", 16, 64);
    let further = further + &called("fgets", &["further", "size", "rax"]);
    assert_eq!(stored(32, &further), [(-96, 32), (-56, 40)]);
    // A loop goes over so many words.
    assert_eq!(stored(32, &cleared(5)), WHOLE);
    assert_eq!(stored(32, &cleared(4)), apart(32));
}

#[test]
fn what_a_function_uses_behind_an_address_is_one_object() {
    let others = slots() + &store("rdi", "other");
    let calls = |target, given| framed(&(others.clone() + &own_called(target, given)));
    assert_eq!(calls(4096, "%rdi, %line"), WHOLE);
    // It uses nothing behind its first argument, and of another function
    // nothing is known.
    assert_eq!(calls(4096, "%line, %rdi"), APART);
    assert_eq!(calls(8192, "%rdi, %line"), APART);
}

#[test]
fn what_is_only_read_is_in_the_object_before_it() {
    let begun = slots() + &called("puts", &["line"]) + &add("place", "other", "rsi");
    let objects = |more: &str| framed(&(begun.clone() + more));
    let read = "%got = \"pcode.load\"(%place) : (i64) -> i64\n";
    assert_eq!(objects(read), WHOLE);
    assert_eq!(objects(""), APART);
    // A loop may read on from there.
    let read_on = "cf.br ^head(%other : i64)\n^head(%p : i64):\n\
                   %got = \"pcode.load\"(%p) : (i64) -> i64\n\
                   %more = \"pcode.trunc\"(%got) : (i64) -> i1\n\
                   %next = \"pcode.int_add\"(%p, %eight) : (i64, i64) -> i64\n\
                   cf.cond_br %more, ^head(%next : i64), ^done\n^done:\n";
    assert_eq!(objects(read_on), WHOLE);
    // Something is stored there or further on, or somebody else is given the
    // address, which may be worked out once more for that.
    let further = at("further", -56) + &store("further", "eight");
    let told = called("puts", &["other"]);
    let again = at("again", -64) + &called("puts", &["again"]);
    for more in [store("place", "eight"), further, told, again] {
        assert_eq!(objects(&(read.to_owned() + &more)), APART);
    }
}

/// The frame of a function that stores at `line`, plus so many `by` as
/// `how` makes of a number nothing is known of and of `past`.
fn indexed(past: i64, by: &str, how: &str) -> Vec<(i64, i64)> {
    let index = format!(
        "%low = \"pcode.trunc\"(%rdi) : (i64) -> i32\n\
         %sum = \"pcode.{how} : (i32, i32) -> i32\n\
         %long = \"pcode.int_sext\"(%sum) : (i32) -> i64\n\
         %n = \"pcode.int_mult\"(%long, %{by}) : (i64, i64) -> i64\n"
    );
    let numbers = number("past", past, 32) + &number("one", 1, 64);
    let used = slots() + &called("puts", &["line", "other"]) + &numbers;
    framed(&(used + &index + &add("item", "line", "n") + &store("item", "rdi")))
}

#[test]
fn an_index_that_begins_past_the_next_address_is_of_one_object_with_it() {
    let added = "int_add\"(%low, %past)";
    assert_eq!(indexed(31, "one", added), APART);
    assert_eq!(indexed(-32, "one", added), APART);
    assert_eq!(indexed(3, "eight", added), APART);
    assert_eq!(indexed(32, "one", added), WHOLE);
    assert_eq!(indexed(4, "eight", added), WHOLE);
    // It may count down from there, but not up from as far below.
    assert_eq!(indexed(4, "eight", "int_sub\"(%past, %low)"), WHOLE);
    assert_eq!(indexed(4, "eight", "int_sub\"(%low, %past)"), APART);
    // What is kept for the caller is in no object.
    assert_eq!(indexed(4096, "one", added), WHOLE);
}

/// What a loop stores through, what ends it, how far it goes on each time,
/// and how that is asked.
#[derive(Clone, Copy)]
struct Walk {
    begin: &'static str,
    end: &'static str,
    step: &'static str,
    /// Which pointer is held against the end.
    asked: &'static str,
    test: &'static str,
}

/// From the address 96 bytes down on to the one 64 down, by 8.
const WALK: Walk = Walk {
    begin: "line",
    end: "end",
    step: "eight",
    asked: "next",
    test: "int_notequal",
};

/// A loop that stores from one address of the frame to another, among
/// addresses 96, 80 and 64 bytes down.
fn walking(walk: Walk) -> String {
    let Walk {
        begin,
        end,
        step,
        asked,
        test,
    } = walk;
    let slots = at("line", -96) + &at("inner", -80) + &at("end", -64) + &saved(-16);
    let head = format!("cf.br ^head(%{begin} : i64)\n^head(%p : i64):\n");
    let body = store("p", "rdi") + &add("next", "p", step);
    let test = format!("%more = \"pcode.{test}\"(%{asked}, %{end}) : (i64, i64) -> i1\n");
    let on = "cf.cond_br %more, ^head(%next : i64), ^done\n^done:\n";
    slots + &head + &body + &test + on
}

/// The one operation of a kind in a function.
fn only(function: &Function, opcode: Opcode) -> OpId {
    let ops = function.ops_in_order().into_iter();
    let found: Vec<_> = ops
        .filter(|op| function[*op].kind.opcode() == Some(opcode))
        .collect();
    let [one] = found[..] else {
        panic!("{} of {opcode:?}", found.len());
    };
    one
}

/// Where the object starts that a sum is counted from, and what is added.
fn counted_from(function: &Function, sum: ValueId) -> (i64, Number) {
    let sum = function.maker(sum).unwrap();
    let [object, step] = function[sum].operands[..] else {
        panic!("no sum");
    };
    match function[function.maker(object).unwrap()].kind {
        Kind::High(High::Var { offset, .. }) => (offset, function.constant(step).unwrap()),
        ref other => panic!("counted from {other:?}"),
    }
}

#[test]
fn what_a_loop_goes_on_to_is_the_end_of_the_object_it_began_in() {
    let (function, frame) = recovered(&walking(WALK), &conventions(), 0);
    assert_eq!(frame, [(-96, 32)]);
    let past = function[only(&function, IntNotEqual)].operands[1];
    assert_eq!(counted_from(&function, past), (-96, Number::from(32u64)));

    let test = "int_less";
    assert_eq!(framed(&walking(Walk { test, ..WALK })), [(-96, 32)]);
    // What it goes over is of the same object, and what is past its end is
    // not.
    let and = |name| framed(&(walking(WALK) + &called("puts", &[name])));
    assert_eq!(and("inner"), [(-96, 32)]);
    assert_eq!(and("end"), APART);
}

/// Loops that don't say where what they go over ends, though they hold their
/// pointer against `end`.
struct Unsettled {
    /// That pointer comes from outside the frame.
    outside: String,
    /// It is moved on by nobody knows how much, and asked for after that or
    /// before.
    moved: [String; 2],
    /// It is read for more than whether two are the same.
    wide: String,
    /// It may have begun in either of two objects.
    either: String,
}

fn unsettled() -> Unsettled {
    let (begin, step, asked) = ("rdi", "rsi", "p");
    let after = Walk { step, ..WALK };
    let wide = walking(Walk {
        test: "int_sub",
        ..WALK
    });
    let wide = wide
        .replace("%more = \"pcode.int_sub\"", "%far = \"pcode.int_sub\"")
        .replace(
            "(i64, i64) -> i1\n",
            "(i64, i64) -> i64\n%more = \"pcode.trunc\"(%far) : (i64) -> i1\n",
        );
    let fork = "cf.cond_br %more, ^head(%next : i64), ^";
    let (done, again) = (format!("{fork}done"), format!("{fork}head(%inner : i64)"));
    Unsettled {
        outside: walking(Walk { begin, ..WALK }) + &called("puts", &["line"]),
        moved: [walking(after), walking(Walk { asked, ..after })],
        wide,
        either: walking(WALK).replace(&done, &again),
    }
}

#[test]
fn an_address_no_loop_goes_on_to_is_an_object() {
    // Something is there, as somebody is given the address.
    let used = |body: &String| framed(&(body.clone() + &called("puts", &["end"])));
    let loops = unsettled();
    assert_eq!(used(&loops.outside), APART);
    assert_eq!(loops.moved.each_ref().map(used), [APART; 2]);
    assert_eq!(used(&loops.wide), APART);
    assert_eq!(used(&loops.either), [(-96, 16), (-80, 16), (-64, 48)]);
    // A pointer that began after the address.
    let (begin, end) = ("end", "line");
    assert_eq!(framed(&walking(Walk { begin, end, ..WALK })), APART);
}

#[test]
fn no_object_begins_at_an_address_that_is_only_held_against_others() {
    // The same loops, and nobody else is given the address.
    let loops = unsettled();
    assert_eq!(framed(&loops.outside), WHOLE);
    assert_eq!(loops.moved.each_ref().map(|body| framed(body)), [WHOLE; 2]);
    assert_eq!(framed(&loops.wide), WHOLE);
    assert_eq!(framed(&loops.either), [(-96, 16), (-80, 64)]);
    let (function, _) = recovered(&loops.outside, &conventions(), 0);
    let end = function[only(&function, IntNotEqual)].operands[1];
    assert_eq!(counted_from(&function, end), (-96, Number::from(32u64)));
    // Where a loop goes on past it, that says where the object ends.
    let asked = |name| format!("%first = \"pcode.int_less\"(%{name}, %rdi) : (i64, i64) -> i1\n");
    assert_eq!(framed(&(walking(WALK) + &asked("inner"))), [(-96, 32)]);
    // That object does not reach to what comes later.
    let later = walking(WALK) + &at("later", -40) + &asked("later");
    assert_eq!(framed(&later), [(-96, 32), (-40, 24)]);
    // An array begins where a pointer comes back to.
    let (begin, end, step) = ("end", "inner", "back");
    let back = number("back", -8, 64) + &called("puts", &["line"]);
    let back = walking(Walk {
        begin,
        end,
        step,
        ..WALK
    })
    .replacen("cf.br", &(back + "cf.br"), 1);
    assert_eq!(framed(&back), [(-96, 16), (-80, 64)]);
}

#[test]
fn what_is_at_such_an_address_is_of_the_object_before_it() {
    // A C++ string asks whether its bytes are in itself. If not, it says there how
    // many it has room for.
    let begun = slots() + &called("puts", &["line"]);
    let begun = begun + "cf.br ^on(%other : i64)\n^on(%local : i64):\n";
    let begun = begun + "%far = \"pcode.int_sub\"(%local, %rdi) : (i64, i64) -> i64\n";
    let objects = |more: &str| framed(&(begun.clone() + more));
    let room = "%room = \"pcode.load\"(%other) : (i64) -> i64\n";
    assert_eq!(objects(room), WHOLE);
    let less = add("less", "far", "eight") + &store("rsi", "less");
    assert_eq!(objects(&less), WHOLE);
    // Somebody goes on from there, or comes there from another address.
    let load = "%got = \"pcode.load\"(%local) : (i64) -> i64\n";
    assert_eq!(objects(load), APART);
    let moved = add("there", "rsi", "far") + &store("there", "eight");
    assert_eq!(objects(&moved), APART);
}

/// What the address is counted from that the last call is given, and the frame.
fn given_last(body: &str) -> ((i64, Number), Vec<(i64, i64)>) {
    let (function, frame) = recovered(body, &conventions(), 0);
    let mut ops = function.ops_in_order().into_iter().rev();
    let last = ops.find(|op| function[*op].kind.is_call()).unwrap();
    (counted_from(&function, function[last].operands[0]), frame)
}

#[test]
fn where_something_is_kept_for_the_caller_ends_what_is_before_it() {
    let begun = slots() + &called("puts", &["line"]) + &called("puts", &["other"]);
    let end = ((-64, Number::from(48u64)), APART.to_vec());
    let used = called("puts", &["saved"]);
    assert_eq!(given_last(&(begun.clone() + &used)), end);
    // The address is kept in a slot for a while.
    let slot = at("slot", -120) + &store("slot", "saved");
    let again = "%again = \"pcode.load\"(%slot) : (i64) -> i64\n".to_owned();
    let later = begun.clone() + &slot + &again + &called("puts", &["again"]);
    assert_eq!(given_last(&later), end);
    // The frame is looked at once more, when nobody sees any more what is kept:
    // the address of a row was put by in a slot, before the last was added to it.
    let row = at("base", -24) + &add("row", "base", "rsi") + &at("slot", -200);
    let row = row + &store("slot", "row") + &again + &number("back", -104, 64);
    let twice = begun + &row + &add("item", "again", "back") + &store("item", "rdi");
    let three = vec![(-128, 32), (-96, 32), (-64, 48)];
    assert_eq!(given_last(&(twice + &used)), (end.0, three));
    // Nothing is before it.
    assert_eq!(framed(&(saved(-16) + &used)), [(-16, 16)]);
}

#[test]
fn what_is_past_a_kept_register_ends_nothing_before_that() {
    let asked = "%first = \"pcode.int_less\"(%past, %rdi) : (i64, i64) -> i1\n";
    let past = slots() + &called("puts", &["line"]) + &at("past", -8) + asked;
    assert_eq!(framed(&past), [(-96, 80), (-8, 8)]);
}

#[test]
fn the_address_of_an_argument_that_the_function_keeps_is_its_own() {
    let own = at("own", -56) + &store("own", "rdi") + &called("puts", &["own"]);
    let again = "%again = \"pcode.load\"(%own) : (i64) -> i64\n";
    let body = slots() + &called("puts", &["line"]) + &own + again;
    assert_eq!(framed(&body), [(-96, 40), (-56, 40)]);
}

/// Which object an address is counted from to which a function adds `index` to
/// store eight bytes there, and all of them. It hands on the addresses 96 and 64
/// bytes down as well.
fn stored_last(from: i64, index: &str, more: &str) -> (i64, Vec<(i64, i64)>) {
    let others = at("line", -96) + &at("other", -64) + &called("puts", &["line", "other"]);
    let sum = at("before", from) + index + &add("there", "before", "n");
    let body = others + &sum + &store("there", "rdi") + more;
    let (function, frame) = recovered(&body, &conventions(), 0);
    let mut ops = function.ops_in_order().into_iter();
    let store = ops.find(|op| function[*op].kind == Pcode::Store).unwrap();
    let sum = function.maker(function[store].operands[0]).unwrap();
    let before = function[sum].operands[0];
    let object = match function[function.maker(before).unwrap()].kind {
        Kind::High(High::Var { offset, .. }) => offset,
        _ => counted_from(&function, before).0,
    };
    (object, frame)
}

/// An index that is `how` makes of what the function is given and of 8.
fn index(how: &str) -> String {
    format!("%n = \"pcode.{how}\"(%rsi, %eight) : (i64, i64) -> i64\n")
}

#[test]
fn the_last_bytes_of_a_copy_are_of_the_object_it_goes_to() {
    // The last of `memcpy(other, from, n)` go to `other + n - 8`.
    let length = &index("int_xor");
    let two = vec![(-96, 32), (-64, 64)];
    assert_eq!(stored_last(-72, length, ""), (-64, two.clone()));
    // It is taken away from where the object before ends, or counts words.
    let back = length.replace("%n =", "%back =");
    let back = back + "%n = \"pcode.int_2comp\"(%back) : (i64) -> i64\n";
    assert_eq!(stored_last(-72, &back, ""), (-96, two));
    let words = stored_last(-72, &index("int_mult"), "");
    assert_eq!(words, (-72, vec![(-96, 24), (-72, 72)]));
    // Somebody uses what is there as well, or the sum, or that is not all.
    let three = vec![(-96, 24), (-72, 8), (-64, 64)];
    let low = "%low = \"pcode.load\"(%there) : (i64) -> i32\n".to_owned();
    let first = low.replace("%there", "%before");
    for more in [
        called("puts", &["before"]),
        called("puts", &["there"]),
        low,
        first,
    ] {
        assert_eq!(stored_last(-72, length, &more), (-72, three.clone()));
    }
    // A loop goes over one word after the other.
    let head = "cf.br ^head(%eight : i64)\n^head(%n : i64):\n";
    let on = "%more = \"pcode.trunc\"(%next) : (i64) -> i1\n\
              cf.cond_br %more, ^head(%next : i64), ^done\n^done:\n";
    let on = add("next", "n", "eight") + on;
    assert_eq!(stored_last(-72, head, &on), (-72, three));
    // Nobody is known to use what begins after it.
    let three = vec![(-96, 16), (-80, 16), (-64, 64)];
    assert_eq!(stored_last(-80, length, ""), (-80, three));
}

/// A number of four bytes, the last of those, and what begins right after.
fn beside() -> String {
    at("count", -84) + &at("before", -81) + &at("line", -80)
}

const READ: &str = "%n = \"pcode.load\"(%count) : (i64) -> i32\n";

#[test]
fn an_address_right_before_an_object_is_counted_from_it() {
    // `p = line - 1` lies in the number before `line`, which is no part of
    // that array.
    let kept = called("puts", &["before"]) + &called("scanf", &["count"]);
    let body = beside() + READ + &kept + &called("puts", &["line"]);
    let (function, frame) = recovered(&body, &conventions(), 0);
    assert_eq!(frame, [(-84, 4), (-80, 80)]);
    let mut ops = function.ops_in_order().into_iter();
    let first = ops.find(|op| function[*op].kind.is_call()).unwrap();
    let before = function[first].operands[0];
    assert_eq!(
        counted_from(&function, before),
        (-80, Number::from(u64::MAX))
    );
}

#[test]
fn an_address_before_no_object_or_after_no_number_is_one_of_its_own() {
    // Bytes no number is read from may be an array of their own.
    let before = called("puts", &["before"]);
    let kept = before.clone() + &called("scanf", &["count"]);
    let unread = beside() + &kept + &called("puts", &["line"]);
    assert_eq!(framed(&unread), [(-84, 3), (-81, 1), (-80, 80)]);
    // Where no object begins right after it, it is an address in the one it
    // is in.
    assert_eq!(framed(&(beside() + READ + &kept)), [(-84, 84)]);
    assert_eq!(framed(&(beside() + READ + &before)), [(-84, 84)]);
}

/// The frame of a function that stores 40 bytes down and then on from
/// there, a `step` at a time, with what it does `first`.
fn filled(step: i64, first: &str, depth: i64) -> Vec<(i64, i64)> {
    let slots = at("end", -40) + &saved(-32) + first;
    let head = "cf.br ^head(%end : i64)\n^head(%p : i64):\n".to_owned() + &number("by", step, 64);
    let on = "%more = \"pcode.trunc\"(%rdi) : (i64) -> i1\n\
              cf.cond_br %more, ^head(%next : i64), ^done\n^done:\n";
    let body = slots + &head + &add("next", "p", "by") + &store("next", "rdi") + on;
    recovered(&body, &conventions(), depth).1
}

#[test]
fn what_a_loop_fills_from_its_end_begins_where_there_is_room() {
    // `for (p = text + 80; n; n /= 10) *--p = n % 10 + '0';`. A number is
    // kept 128 bytes down, which ends 8 bytes on.
    let count = at("count", -128) + &store("count", "eight");
    assert_eq!(filled(-1, &count, 0), [(-120, 88)]);
    // A loop that goes on begins where the object does.
    assert_eq!(filled(1, &count, 0), [(-40, 8)]);
    // A register is kept right after the text, and somebody gets its last digit.
    let last = store("end", "rbx") + &at("last", -41) + &called("puts", &["last"]);
    assert_eq!(filled(-1, &(count.clone() + &last), 0), [(-120, 80)]);
    // Another object ends there.
    let used = count + &at("line", -80) + &called("puts", &["line"]);
    assert_eq!(filled(-1, &used, 0), [(-80, 48)]);
    // With nothing below it, it begins where the frame does. The stack
    // pointer of a function that calls nothing may stay above what is stored.
    assert_eq!(filled(-1, "", -136), [(-136, 104)]);
    assert_eq!(filled(-1, "", 0), [(-40, 8)]);
}

#[test]
fn an_address_put_by_in_a_slot_is_worked_out_whole() {
    let table = number("down", -16, 64)
        + &number("back", -104, 64)
        + &add("base", "rsp", "down")
        + "%times = \"pcode.int_mult\"(%rsi, %eight) : (i64, i64) -> i64\n"
        + &add("n", "times", "rsi")
        + &add("row", "base", "n");
    let at_once = add("at", "row", "back") + &store("at", "rdi");
    assert_eq!(framed(&(table.clone() + &at_once)), [(-120, 120)]);

    let kept = number("far", -200, 64) + &add("slot", "rsp", "far") + &store("slot", "row");
    let again = "%again = \"pcode.load\"(%slot) : (i64) -> i64\n".to_owned();
    let used = again + &add("at", "again", "back") + &store("at", "rdi");
    let put_by = table + &kept + &used;
    assert_eq!(framed(&put_by), [(-120, 120)]);
    // Where a register was kept is known still when the slots are looked at again.
    assert_eq!(framed(&(saved(-32) + &put_by)), [(-120, 88)]);
}
