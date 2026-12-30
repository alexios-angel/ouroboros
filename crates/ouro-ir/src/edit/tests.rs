//! A function changed an operation at a time, and what is refused.

use super::*;
use crate::kinds::Open;
use crate::testing::spaces;
use crate::text::{read, write};

const X: &str =
    "%x = \"pcode.input\"() <{varnode = #pcode.varnode<\"register\", 0, 4>}> : () -> i32";
const Y: &str =
    "%y = \"pcode.input\"() <{varnode = #pcode.varnode<\"register\", 8, 4>}> : () -> i32";

/// A function with `x` and `y` in its first block, and these lines after them.
fn function(lines: &str) -> Function {
    let text = format!("func.func @f() {{\n{X}\n{Y}\n{lines}\n}}");
    read(&text, &spaces()).unwrap_or_else(|why| panic!("{why}\n{text}"))
}

/// What a function does, a line for each operation, without the two inputs.
fn lines(function: &Function) -> Vec<String> {
    let text = write(function, "f", &spaces());
    let lines = text.lines().skip(3).map(|line| line.trim().to_owned());
    lines.filter(|line| !line.starts_with("})")).collect()
}

/// The value the first operation of this name makes.
fn made(function: &Function, name: &str) -> ValueId {
    function.result(first(function, name))
}

fn first(function: &Function, name: &str) -> OpId {
    function.named(name)[0]
}

/// An operation that reads these values and makes one of so many bits.
fn new(name: &str, reads: &[ValueId], bits: u32) -> New {
    New {
        name: name.into(),
        held: Attributes::new(),
        reads: reads.to_vec(),
        bits: vec![bits],
        leads_to: Vec::new(),
        at: None,
    }
}

fn number(value: i64, bits: u32) -> New {
    let held = vec![("value".into(), Attr::Int(value))];
    New {
        held,
        ..new("pcode.const", &[], bits)
    }
}

/// An operation that makes nothing.
fn acting(name: &str, reads: &[ValueId], leads_to: &[BlockId]) -> New {
    New {
        bits: Vec::new(),
        leads_to: leads_to.to_vec(),
        ..new(name, reads, 0)
    }
}

/// `x ^ y` stored nowhere and given back.
fn xor() -> Function {
    function(
        r#"%z = "pcode.int_xor"(%x, %y) {at = 4096 : ui64} : (i32, i32) -> i32
           "pcode.return"(%z) : (i32) -> ()"#,
    )
}

/// The words of a refusal that is no removal.
fn why<T: std::fmt::Debug>(refused: Result<T, Refusal>) -> String {
    match refused {
        Err(Refusal::Wrong(why)) => why,
        other => panic!("{other:?}"),
    }
}

#[test]
fn an_operation_takes_the_place_of_another() {
    let mut function = xor();
    let old = first(&function, "pcode.int_xor");
    let made = function.put(&number(0, 32), Put::InsteadOf(old)).unwrap();
    assert_eq!(
        lines(&function),
        [
            "%2 = \"pcode.const\"() <{value = 0 : i32}> : () -> i32",
            "\"pcode.return\"(%2) : (i32) -> ()"
        ]
    );
    assert_eq!(function.check(), Ok(()));
    // The old one is gone, and still goes by its name.
    assert!(function.has(made) && !function.has(old));
    let gone = Refusal::Removed("pcode.int_xor at 0x1000".into());
    assert_eq!(function.read_by(old), Err(gone.clone()));
    assert_eq!(function.made_by(old), Err(gone.clone()));
    assert_eq!(function.block_of(old), Err(gone.clone()));
    assert_eq!(function.kind_of(old).err(), Some(gone.clone()));
    assert_eq!(function.address_of(old), Err(gone.clone()));
    assert_eq!(function.led_to_by(old), Err(gone.clone()));
    assert_eq!(function.held_by(old), Err(gone.clone()));
    assert_eq!(function.remove(old), Err(gone.clone()));
    assert_eq!(function.give_way(old, &[]), Err(gone.clone()));
    let value = function.result(old);
    assert!(!function.has_value(value));
    for place in [Put::Before(old), Put::After(old), Put::InsteadOf(old)] {
        assert_eq!(function.put(&number(0, 32), place), Err(gone.clone()));
    }
    let reads = new("pcode.copy", &[value], 32);
    assert_eq!(function.put(&reads, Put::Before(made)), Err(gone.clone()));
    let end = first(&function, "pcode.return");
    assert_eq!(function.have_read(end, 0, value), Err(gone));
}

#[test]
fn operations_are_put_before_after_and_last() {
    let mut function = xor();
    let (x, xor) = (
        made(&function, "pcode.input"),
        first(&function, "pcode.int_xor"),
    );
    let block = function.block_of(xor).unwrap();
    let copy = |function: &mut Function, name, place| {
        function.put(&new(name, &[x], 32), place).unwrap();
    };
    copy(&mut function, "pcode.copy", Put::Before(xor));
    copy(&mut function, "pcode.int_negate", Put::After(xor));
    copy(&mut function, "pcode.int_2comp", Put::Last(block));
    let names: Vec<_> = function
        .all_ops_of(block)
        .into_iter()
        .map(|op| function.name_of(op))
        .collect();
    let wanted = "input input copy int_xor int_negate int_2comp return";
    let wanted: Vec<_> = wanted
        .split(' ')
        .map(|name| format!("pcode.{name}"))
        .collect();
    assert_eq!(names, wanted);
    assert_eq!(function.check(), Ok(()));
}

#[test]
fn another_value_is_read_in_the_place_of_one() {
    let mut function = xor();
    let (x, xor) = (
        made(&function, "pcode.input"),
        first(&function, "pcode.int_xor"),
    );
    let own = function.result(xor);
    assert!(why(function.give_way(xor, &[own])).contains("its own place"));
    assert!(why(function.give_way(xor, &[])).contains("what takes its place []"));
    let end = first(&function, "pcode.return");
    assert!(why(function.give_way(end, &[])).contains("ends its block"));
    function.give_way(xor, &[x]).unwrap();
    assert_eq!(lines(&function), ["\"pcode.return\"(%0) : (i32) -> ()"]);
    assert_eq!(function.readers_of(x), [(end, 0)]);
}

#[test]
fn what_is_read_or_ends_a_block_stays() {
    let mut function = xor();
    let xor = first(&function, "pcode.int_xor");
    let end = first(&function, "pcode.return");
    let told = "pcode.int_xor at 0x1000 is still read, by pcode.return";
    assert_eq!(why(function.remove(xor)), told);
    assert!(why(function.remove(end)).contains("ends its block"));
    let last = acting("pcode.return", &[], &[]);
    function.put(&last, Put::InsteadOf(end)).unwrap();
    function.remove(xor).unwrap();
    assert_eq!(lines(&function), ["\"pcode.return\"() : () -> ()"]);
}

#[test]
fn an_operand_is_read_from_elsewhere() {
    let mut function = xor();
    let xor = first(&function, "pcode.int_xor");
    let x = made(&function, "pcode.input");
    let y = function.read_by(xor).unwrap()[1];
    function.have_read(xor, 1, x).unwrap();
    assert_eq!(function.read_by(xor), Ok(&[x, x][..]));
    assert_eq!(
        (function.readers_of(x).len(), function.readers_of(y).len()),
        (2, 0)
    );
    assert!(why(function.have_read(xor, 2, x)).contains("no operand 2"));
    let own = function.result(xor);
    assert!(why(function.have_read(xor, 0, own)).contains("what it makes"));
    let byte = function.put(&number(1, 8), Put::Before(xor)).unwrap();
    let byte = function.result(byte);
    assert!(why(function.have_read(xor, 0, byte)).contains("has 32 bits, not 8 bits"));
}

#[test]
fn what_would_be_no_operation_is_refused() {
    let mut function = xor();
    let xor = first(&function, "pcode.int_xor");
    let (x, own) = (made(&function, "pcode.input"), function.result(xor));
    let before = lines(&function);
    let mut refused = |new: &New, words: &str| {
        let why = why(function.put(new, Put::Before(xor)));
        assert!(why.contains(words), "{why}");
    };
    refused(
        &new("pcode.int_and", &[x], 32),
        "does not read 1 and make 1",
    );
    refused(
        &new("pcode.const", &[], 32),
        "`value` of `pcode.const` is missing",
    );
    refused(&number(256, 8), "0x100 does not fit into 8 bits");
    refused(&new("pcode.copy", &[x], 8), "can't make 8 bits of [32]");
    refused(&new("pcode.undef", &[], 0), "no width");
    refused(&new("pcode.undef", &[], 513), "no width");
    refused(&new("pcode.copy", &[own], 32), "comes after it");
    let stray = New {
        held: vec![("size".into(), Attr::Int(4))],
        ..new("pcode.copy", &[x], 32)
    };
    refused(&stray, "has no `size`");
    assert_eq!(lines(&function), before);
}

#[test]
fn a_sum_has_inputs_of_one_width_and_a_shift_need_not() {
    let mut function = xor();
    let xor = first(&function, "pcode.int_xor");
    let x = made(&function, "pcode.input");
    let byte = function.put(&number(1, 8), Put::Before(xor)).unwrap();
    let byte = function.result(byte);
    let sum = new("pcode.int_add", &[x, byte], 32);
    assert!(why(function.put(&sum, Put::Before(xor))).contains("of [32, 8]"));
    let shift = new("pcode.int_left", &[x, byte], 32);
    function.put(&shift, Put::Before(xor)).unwrap();
    assert_eq!(function.check(), Ok(()));
}

#[test]
fn a_block_has_one_end() {
    let mut function = xor();
    let xor = first(&function, "pcode.int_xor");
    let end = first(&function, "pcode.return");
    let block = function.block_of(end).unwrap();
    let leaves = acting("pcode.return", &[], &[]);
    let x = made(&function, "pcode.input");
    let copy = new("pcode.copy", &[x], 32);
    let mut refused = |new: &New, place| why(function.put(new, place));
    assert!(refused(&leaves, Put::Before(xor)).contains("only be its last"));
    assert!(refused(&leaves, Put::After(xor)).contains("nothing comes after"));
    assert!(refused(&copy, Put::After(end)).contains("nothing comes after"));
    assert!(refused(&leaves, Put::Last(block)).contains("an end already"));
    let both = [
        refused(&copy, Put::InsteadOf(end)),
        refused(&leaves, Put::InsteadOf(xor)),
    ];
    assert!(both.iter().all(|why| why.contains("only one ends")));
}

/// Two ways that meet: the second block takes a value of 32 bits.
fn ways() -> Function {
    function(
        r#"%c = "pcode.int_equal"(%x, %y) : (i32, i32) -> i8
           %flag = "pcode.bool"(%c) : (i8) -> i1
           cf.cond_br %flag, ^then, ^end(%x : i32)
         ^then:
           %sum = "pcode.int_add"(%x, %y) : (i32, i32) -> i32
           cf.br ^end(%sum : i32)
         ^end(%m: i32):
           "pcode.return"(%m) : (i32) -> ()"#,
    )
}

#[test]
fn a_branch_hands_on_what_its_blocks_take() {
    let mut function = ways();
    let blocks = function.all_blocks();
    let split = first(&function, "cf.cond_br");
    let reads = function.read_by(split).unwrap().to_vec();
    let (flag, x) = (reads[0], reads[1]);
    // How many values go each way is worked out from the blocks.
    let turned = acting("cf.cond_br", &[flag, x], &[blocks[2], blocks[1]]);
    let split = function.put(&turned, Put::InsteadOf(split)).unwrap();
    assert_eq!(function.led_to_by(split), Ok(&[blocks[2], blocks[1]][..]));
    assert_eq!(function.check(), Ok(()));
    let mut refused = |new: &New| why(function.put(new, Put::InsteadOf(split)));
    let few = acting("cf.cond_br", &[flag], &[blocks[2], blocks[1]]);
    assert!(refused(&few).contains("hands on other"));
    let other = acting("cf.br", &[flag], &[blocks[2]]);
    assert!(refused(&other).contains("hands on other"));
}

#[test]
fn a_branch_may_take_the_place_of_another_kind() {
    let mut function = ways();
    let blocks = function.all_blocks();
    let split = first(&function, "cf.cond_br");
    let x = function.read_by(split).unwrap()[1];
    let switch = New {
        held: vec![("case_values".into(), Attr::Ints(vec![7]))],
        ..acting("cf.switch", &[x, x], &[blocks[1], blocks[2]])
    };
    let switch = function.put(&switch, Put::InsteadOf(split)).unwrap();
    assert_eq!(function.check(), Ok(()));
    // With one way left, the block nothing leads to is no longer looked at.
    let straight = acting("cf.br", &[x], &[blocks[2]]);
    function.put(&straight, Put::InsteadOf(switch)).unwrap();
    assert_eq!(function.check(), Ok(()));
}

#[test]
fn a_value_is_made_on_every_way_to_where_it_is_read() {
    let mut function = ways();
    let sum = made(&function, "pcode.int_add");
    let end = first(&function, "pcode.return");
    // An argument of its block is read there now.
    assert_eq!(function.check(), Ok(()));
    function.have_read(end, 0, sum).unwrap();
    let fault = function.check().unwrap_err();
    assert_eq!(
        fault.what,
        "pcode.return reads what is not made on every way to it"
    );

    // In one block, what is made has to come first.
    let mut function = xor();
    let xor = first(&function, "pcode.int_xor");
    let copy = function
        .put(
            &new("pcode.copy", &[made(&function, "pcode.input")], 32),
            Put::After(xor),
        )
        .unwrap();
    function.have_read(xor, 0, function.result(copy)).unwrap();
    let fault = function.check().unwrap_err();
    assert_eq!(fault.at, Some(0x1000));
    assert!(fault.what.contains("not made on every way"));
}

#[test]
fn a_block_without_an_end_is_amiss() {
    let mut function = xor();
    let end = first(&function, "pcode.return");
    function.detach_op(end);
    let fault = function.check().unwrap_err();
    assert!(fault.what.contains("does not end it"), "{}", fault.what);
}

#[test]
fn what_a_region_holds_is_met_after_what_holds_it() {
    let mut function = function(
        r#"%flag = "pcode.bool"(%x) : (i32) -> i1
           %r = "scf.if"(%flag) ({
             %sum = "pcode.int_add"(%x, %y) : (i32, i32) -> i32
             "scf.yield"(%sum) : (i32) -> ()
           }, {
             "scf.yield"(%y) : (i32) -> ()
           }) : (i1) -> i32
           "pcode.return"(%r) : (i32) -> ()"#,
    );
    assert_eq!(function.check(), Ok(()));
    let (choice, sum) = (
        first(&function, "scf.if"),
        first(&function, "pcode.int_add"),
    );
    let held = function.held_by(choice).unwrap();
    assert_eq!(held.iter().map(Vec::len).collect::<Vec<_>>(), [1, 1]);
    assert_eq!(function.block_of(sum), Ok(held[0][0]));
    // What it holds can't read what comes of it.
    function.have_read(sum, 0, function.result(choice)).unwrap();
    assert!(function.check().is_err());
    function
        .have_read(sum, 0, made(&function, "pcode.input"))
        .unwrap();
    assert_eq!(function.check(), Ok(()));
    // All it holds goes with it.
    let y = function.read_by(sum).unwrap()[1];
    function.give_way(choice, &[y]).unwrap();
    assert!(!function.has(sum) && !function.has_block(held[0][0]));
    assert_eq!(function.check(), Ok(()));
}

#[test]
fn expressions_that_say_the_same_are_told_from_others() {
    let function = function(
        r#"%a = "pcode.int_add"(%x, %y) {at = 1 : ui64} : (i32, i32) -> i32
           %b = "pcode.int_add"(%x, %y) {at = 2 : ui64} : (i32, i32) -> i32
           %c = "pcode.int_add"(%y, %x) : (i32, i32) -> i32
           %na = "pcode.int_negate"(%a) : (i32) -> i32
           %nb = "pcode.int_negate"(%b) : (i32) -> i32
           %nc = "pcode.int_negate"(%c) : (i32) -> i32
           %p = "pcode.input"() <{varnode = #pcode.varnode<"register", 16, 8>}> : () -> i64
           %l = "pcode.load"(%p) : (i64) -> i32
           %m = "pcode.load"(%p) : (i64) -> i32
           %u = "pcode.undef"() : () -> i32
           %v = "pcode.undef"() : () -> i32
           %one = "pcode.const"() <{value = 1 : i32}> : () -> i32
           %more = "pcode.const"() <{value = 1 : i32}> : () -> i32
           %two = "pcode.const"() <{value = 2 : i32}> : () -> i32
           "pcode.return"() : () -> ()"#,
    );
    let of = |name: &str, index: usize| function.result(function.named(name)[index]);
    let same = |name, left, right| function.say_the_same(of(name, left), of(name, right));
    assert!(same("pcode.int_add", 0, 1) && !same("pcode.int_add", 0, 2));
    assert!(same("pcode.int_negate", 0, 1) && !same("pcode.int_negate", 0, 2));
    assert!(same("pcode.load", 0, 0) && !same("pcode.load", 0, 1));
    assert!(same("pcode.undef", 0, 0) && !same("pcode.undef", 0, 1));
    assert!(same("pcode.const", 0, 1) && !same("pcode.const", 0, 2));
    assert!(!function.say_the_same(of("pcode.input", 0), of("pcode.int_add", 0)));
}

#[test]
fn an_argument_goes_with_its_block() {
    let mut function = ways();
    let end = function.all_blocks()[2];
    let taken = function.arguments_of(end)[0];
    assert_eq!(function.source_of(taken), Source::Argument(end, 0));
    assert_eq!(function.bits_of(taken), Some(32));
    assert!(
        function.has_value(taken) && !function.say_the_same(taken, made(&function, "pcode.input"))
    );
    function.detach_block(end);
    assert!(!function.has_value(taken));
    let copy = new("pcode.copy", &[taken], 32);
    let sum = first(&function, "pcode.int_add");
    let gone = Refusal::Removed("argument 0 of a block".into());
    assert_eq!(function.put(&copy, Put::Before(sum)), Err(gone));
    let to = acting("cf.br", &[], &[end]);
    let branch = first(&function, "cf.br");
    let refused = function.put(&to, Put::InsteadOf(branch));
    assert!(matches!(refused, Err(Refusal::Removed(_))));
    let last = function.put(&number(1, 8), Put::Last(end));
    assert_eq!(last, Err(Refusal::Removed("the block".into())));
}

#[test]
fn an_operation_of_no_table_is_open() {
    let mut function = xor();
    let xor = first(&function, "pcode.int_xor");
    let x = made(&function, "pcode.input");
    let mine = New {
        held: vec![("does".into(), Attr::Text("computes".into()))],
        ..new("mine.rotated", &[x], 32)
    };
    let made = function.put(&mine, Put::InsteadOf(xor)).unwrap();
    let Kind::Open(held) = function.kind_of(made).unwrap() else {
        panic!("no table has it");
    };
    let wanted = Open {
        name: "mine.rotated".into(),
        attributes: Vec::new(),
        does: Does::Computes,
    };
    assert_eq!(**held, wanted);
}
