use super::*;
use crate::heritage::simplify_once;
use crate::pairs::Second;
use crate::prototype::{Signature, recover_signature};
use crate::testing::{RDI, RSI, RSP, XMM0, XMM1, back, printed, untrimmed, x86, x86_function};
use ouro_core::number::Number;

const LOW: &str = "%x = \"pcode.subpiece\"(%xmm0, %zero) : (i128, i32) -> i64\n";
const TWICE: &str = "%r = \"pcode.float_add\"(%x, %x) : (i64, i64) -> i64\n";
const LOAD: &str = "%r = \"pcode.load\"(%rdi) : (i64) -> i64\n";
const SUM: &str = "%n = \"pcode.int_add\"(%rdi, %rsi) : (i64, i64) -> i64\n";
/// A load from an address the program states, which stays in a register.
const STATED: &str = "%r = \"pcode.load\"(%address) : (i64) -> i64\n";
const NEXT: &str = "%n = \"pcode.int_add\"(%p, %eight) : (i64, i64) -> i64\n";
const TURN: &str = "cf.br ^turn(%address, %half : i64, i64)\n^turn(%p: i64, %s: i64):\n";
const TEST: &str = "%t = \"pcode.bool\"(%rdi) : (i64) -> i1\n";
const ADDED: &str = "%v = \"pcode.load\"(%p) : (i64) -> i64\n\
                     %r = \"pcode.float_add\"(%s, %v) : (i64, i64) -> i64\n";

fn store(address: &str, value: &str) -> String {
    format!("\"pcode.store\"(%{address}, %{value}) : (i64, i64) -> ()\n")
}

/// What sets `%v` to a number loaded on one way and to a constant on the other.
const EITHER: [&str; 3] = [
    "%t = \"pcode.bool\"(%rdi) : (i64) -> i1\n\
     cf.cond_br %t, ^one, ^both(%half : i64)\n^one:\n",
    LOAD,
    "cf.br ^both(%r : i64)\n^both(%v: i64):\n",
];

/// A constant as wide as a register for numbers.
fn wide(value: u32) -> String {
    format!("%w = \"pcode.const\"() <{{value = {value} : i128}}> : () -> i128\n")
}

/// What a function of these parts, which leaves `values` in the registers
/// of a result, takes and hands back.
fn signed(parts: &[&str], values: [&str; 2], conventions: &Conventions) -> (Function, Signature) {
    let mut function = x86_function(&(parts.concat() + &back(&values)));
    let second = Second::Unsaid;
    let signature = recover_signature(&mut function, conventions, second, &mut simplify_once);
    let signature = signature.unwrap();
    (function, signature)
}

/// Say whether a function takes its floating-point parameters in `reals`,
/// `params` parameters in all, and hands back a number of `width` bytes.
fn check(parts: &[&str], values: [&str; 2], (reals, params, width): (u32, u32, Option<u32>)) {
    let (function, signature) = signed(parts, values, &x86());
    let expected: Vec<_> = (0..reals).map(|index| (index, 8)).collect();
    assert_eq!(signature.reals, expected);
    assert_eq!((signature.params, signature.real_result), (params, width));
    // The registers of the numbers come first, and those of the others
    // after them.
    let homes = [&[XMM0, XMM1][..reals as usize], &[RDI, RSI]].concat();
    assert_eq!(signature.registers, homes);
    for exit in function.exits() {
        let returns_real = width.is_some();
        assert_eq!(function[exit].kind, Pcode::Return { returns_real });
        for value in &function[exit].operands {
            assert_eq!(function.size_of(*value), Ok(width.unwrap_or(8)));
        }
    }
    // Where a number was found, nothing is left to tidy up.
    if reals > 0 || width.is_some() {
        let mut tidied = function;
        let before = printed(&tidied);
        simplify_once(&mut tidied).unwrap();
        assert_eq!(printed(&tidied), before);
    }
}

/// One test for each thing a function may do: the parts it is made of,
/// what it leaves in the two registers of a result, and what [`check`]
/// holds of it.
macro_rules! shapes {
    ($($name:ident: [$($part:expr),*], $values:expr => $found:expr;)+) => {
        $(#[test]
        fn $name() {
            check(&[$(&$part),*], $values, $found);
        })+
    };
}

shapes! {
    a_number_worked_out: [LOW, TWICE], ["rax", "r"] => (1, 1, Some(8));
    a_number_loaded: [LOAD], ["rax", "r"] => (0, 1, Some(8));
    a_number_and_an_address_left_over: [
        "%p = \"pcode.int_add\"(%rdi, %eight) : (i64, i64) -> i64\n",
        LOAD.replace("%rdi", "%p")
    ], ["p", "r"] => (0, 1, Some(8));
    a_number_on_its_way_through_the_other_register: [LOW, TWICE], ["r", "r"]
        => (1, 1, Some(8));
    a_number_on_its_way_through_the_other_register_that_is_stored_too: [
        LOW, TWICE, store("rdi", "r")
    ], ["r", "r"] => (1, 2, Some(8));
    a_number_carried_in_a_wide_register: [
        LOW, TWICE, "%w = \"pcode.int_zext\"(%r) : (i64) -> i128\n"
    ], ["address", "w: i128"] => (0, 0, None);
    a_number_a_call_gave: [
        "%c = \"high.call\"() <{callee = \"f\", returns_real}> : () -> i64\n"
    ], ["rax", "c"] => (0, 0, Some(8));
    a_number_beside_what_a_call_left: [
        "%a = \"high.call\"() <{callee = \"f\"}> : () -> i64\n", LOAD
    ], ["a", "r"] => (0, 1, Some(8));
    a_number_stored: [LOW, TWICE, store("rdi", "r")], ["rax", "r"] => (1, 2, None);
    a_number_kept_in_the_frame: [
        LOW, TWICE, "%p = \"pcode.int_add\"(%rsp, %eight) : (i64, i64) -> i64\n",
        store("p", "r")
    ], ["rax", "r"] => (1, 1, Some(8));
    eight_bytes_copied: [LOAD, store("rsi", "r")], ["rax", "r"] => (0, 2, None);
    a_whole_number: [LOW, SUM], ["n", "x"] => (0, 2, None);
    // Nothing reads the other number, so what it was made of is no
    // parameter.
    a_whole_number_beside_one_worked_out: [LOW, TWICE, SUM], ["n", "r"] => (0, 2, None);
    // The other register is where an address was worked out, and nothing
    // reads the number.
    a_number_and_an_address_used_on_the_way: [STATED], ["address", "r"] => (0, 0, Some(8));
    a_number_stored_and_an_address_used_on_the_way: [STATED, store("rdi", "r")],
        ["address", "r"] => (0, 1, None);
    a_number_a_call_gave_and_an_address_used_on_the_way: [
        STATED, store("address", "eight"),
        "%c = \"high.call\"(%r) <{callee = \"f\", returns_real}> : (i64) -> i64\n"
    ], ["address", "c"] => (0, 0, None);
    a_sum_of_a_loop_and_the_address_it_stepped: [
        TURN, ADDED, NEXT, TEST,
        "cf.cond_br %t, ^turn(%n, %r : i64, i64), ^end\n^end:\n"
    ], ["n", "r"] => (0, 1, Some(8));
    a_sum_of_a_loop_tested_first_and_the_address_it_stepped: [
        TURN, TEST, "cf.cond_br %t, ^body, ^end\n^body:\n", ADDED, NEXT,
        "cf.br ^turn(%n, %r : i64, i64)\n^end:\n"
    ], ["p", "s"] => (0, 1, Some(8));
    a_whole_number_made_of_one: [
        LOW, TWICE, "%n = \"pcode.trunc\"(%r) : (i64) -> i64\n"
    ], ["n", "r"] => (1, 1, None);
    // Whatever is handed straight back was the caller's before.
    nothing: [LOW], ["rax", "x"] => (0, 0, None);
    a_constant: [""], ["rax", "half"] => (0, 0, Some(8));
    a_zero_as_wide_as_its_register: [wide(0)], ["rax", "w: i128"] => (0, 0, Some(8));
    a_constant_wider_than_a_number: [wide(1)], ["rax", "w: i128"] => (0, 0, None);
    a_whole_constant_beside_a_number_worked_out: [LOW, TWICE], ["eight", "r"] => (0, 0, None);
    a_constant_beside_a_whole_number: [SUM], ["n", "half"] => (0, 2, None);
    a_constant_stored: [store("rdi", "half")], ["rax", "half"] => (0, 1, None);
    a_constant_stored_but_a_number_loaded_on_the_other_way: [
        store("rdi", "half"), EITHER.concat()
    ], ["rax", "v"] => (0, 1, Some(8));
    a_whole_vector_kept: [
        LOW, "\"pcode.store\"(%rdi, %xmm0) : (i64, i128) -> ()\n"
    ], ["rax", "x"] => (0, 1, None);
    the_upper_half_read: [
        LOW, "%u = \"pcode.subpiece\"(%xmm0, %eight) : (i128, i64) -> i64\n",
        store("rdi", "u")
    ], ["rax", "x"] => (0, 1, None);
    the_second_register_alone: [LOW.replace("xmm0", "xmm1"), TWICE], ["rax", "r"]
        => (2, 2, Some(8));
}

#[test]
fn where_a_place_decides_the_register_the_second_parameter_is_in_the_second() {
    let second = LOW.replace("xmm0", "xmm1");
    let loaded = LOAD.replace("%r ", "%y ");
    let by_place = Conventions {
        by_place: true,
        ..x86()
    };
    let (_, signature) = signed(&[&second, TWICE, &loaded], ["rax", "r"], &by_place);
    assert_eq!((signature.params, signature.reals), (2, vec![(1, 8)]));
    assert_eq!(signature.registers, [RDI, XMM1]);
}

#[test]
fn a_function_that_leaves_one_register_hands_back_no_number() {
    let function = x86_function(&back(&["half"]));
    assert_eq!(result_width(&function, &x86()), Ok(None));
}

#[test]
fn what_is_done_with_the_second_register_is_kept_with_the_signature() {
    let mut function = x86_function(&back(&["rax", "rax"]));
    let simplify = &mut |_: &mut Function| Ok(true);
    let found = recover_signature(&mut function, &x86(), Second::Kept, simplify);
    assert_eq!(found.unwrap().second, Second::Kept);
}

/// The value the operation at `place` in a function makes.
fn value(function: &Function, place: usize) -> ValueId {
    function.result(function.ops_in_order()[place])
}

/// Where [`x86_function`] puts these registers.
const RDI_AT: usize = 1;
const RSI_AT: usize = 2;
const XMM0_AT: usize = 5;

#[test]
fn a_branch_hands_a_value_to_the_arguments_in_its_place() {
    let body = [
        "%t = \"pcode.bool\"(%rdi) : (i64) -> i1\n\
         cf.cond_br %t, ^one(%rdi, %rsi, %rdi : i64, i64, i64), ^two(%rdi : i64)\n\
         ^one(%a: i64, %b: i64, %c: i64):\n\
         cf.br ^two(%b : i64)\n\
         ^two(%d: i64):\n",
        &back(&["d"]),
    ];
    let function = x86_function(&body.concat());
    let blocks: Vec<_> = function.blocks_in_order().collect();
    let [_, one, two] = blocks[..] else {
        panic!("three blocks");
    };
    let (one, two) = (&function[one].args, &function[two].args);
    let branch = function[blocks[0]].last_op.unwrap();
    let taken = |op, place| taken_from(&function, op, value(&function, place)).unwrap();
    assert_eq!(taken(branch, RDI_AT), [one[0], one[2], two[0]]);
    assert_eq!(taken(branch, RSI_AT), [one[1]]);
    // A return hands nothing to a block.
    let back = function[blocks[2]].last_op.unwrap();
    assert_eq!(taken_from(&function, back, two[0]), Ok(vec![]));
}

#[test]
fn a_value_is_read_as_a_number_where_something_works_with_it() {
    let next = "cf.br ^next(%rdi, %rsi : i64, i64)\n^next(%x: i64, %s: i64):\n";
    let read = |body: &str, handed| {
        let function = x86_function(&(body.to_owned() + &back(&[handed])));
        [RDI_AT, RSI_AT].map(|at| read_width(&function, value(&function, at)).unwrap())
    };
    // One that is only handed on, to a block or to the caller, isn't.
    assert_eq!(read("", "rdi"), [None, None]);
    assert_eq!(read(next, "x"), [None, None]);
    assert_eq!(read(&(next.to_owned() + TWICE), "r"), [Some(8), None]);
}

#[test]
fn a_function_holds_a_number_when_it_reads_one_from_a_register_for_them() {
    let holds = |body: &str, handed| {
        let function = x86_function(&(body.to_owned() + &back(&[handed])));
        holds_reals(&function, &x86()).unwrap()
    };
    assert!(holds(LOW, "x"));
    assert!(holds(&LOW.replace("xmm0", "xmm1"), "x"));
    // Whole numbers come in other registers.
    assert!(!holds(SUM, "n"));
    assert!(!holds("", "rdi"));
}

#[test]
fn a_register_is_read_as_wide_as_the_number_in_it() {
    let mut function = x86_function(&[LOW, TWICE, &back(&["r"])].concat());
    let found = real_parameters(&mut function, &x86()).unwrap();
    assert_eq!(found, BTreeMap::from([(0, 8)]));
    // The low half is read, and widened for who reads the whole.
    let place = |size| format!("#pcode.varnode<\"register\", 4608, {size}>");
    let read = |size: u32| {
        let (place, bits) = (place(size), 8 * size);
        format!("\"pcode.input\"() <{{varnode = {place}}}> : () -> i{bits}\n")
    };
    let text = printed(&function);
    assert!(text.contains(&read(8)) && !text.contains(&read(16)));
    let widened = value(&function, XMM0_AT + 1);
    assert_eq!(opcode_of(&function, widened), Some(IntZExt));
    assert_eq!(function.size_of(widened), Ok(16));
    // Once is enough.
    real_parameters(&mut function, &x86()).unwrap();
    assert_eq!(printed(&function), text);
}

/// How wide the number is that the last call of a function is taken to be
/// passed, when `held` is in the first register for numbers.
fn passed(parts: &[&str], held: &str) -> Option<u32> {
    let size = if held.ends_with("i128") { 16 } else { 8 };
    let call = untrimmed("%after", &[(held, Place { size, ..XMM0 })]);
    let function = x86_function(&(parts.concat() + &call + &back(&["after"])));
    let mut calls = function.ops_in_order().into_iter();
    let call = calls.rfind(|op| function[*op].kind.is_call()).unwrap();
    let value = function[call].operands[0];
    passed_width(&function, value, RSP, call).unwrap()
}

#[test]
fn a_number_made_for_a_call_is_passed_to_it() {
    let widened = "%w = \"pcode.int_zext\"(%r) : (i64) -> i128\n";
    let other = untrimmed("%before", &[("r", XMM0)]);
    assert_eq!(passed(&[LOAD], "r"), Some(8));
    assert_eq!(passed(&[LOW, TWICE], "r"), Some(8));
    assert_eq!(passed(&[LOW, TWICE, widened], "w: i128"), Some(8));
    assert_eq!(passed(&[], "half"), Some(8));
    // Two calls may be passed the same.
    assert_eq!(passed(&[LOW, TWICE, &other], "r"), Some(8));
}

#[test]
fn a_number_left_from_other_work_is_passed_to_no_call() {
    let again = "%s = \"pcode.float_add\"(%r, %r) : (i64, i64) -> i64\n";
    assert_eq!(passed(&[LOW, TWICE, again], "r"), None);
    assert_eq!(passed(&[LOAD, &store("rsi", "r")], "r"), None);
    assert_eq!(passed(&[&store("rsi", "half")], "half"), None);
    // Nothing says that the caller's own number or an address is for it.
    assert_eq!(passed(&[], "xmm0: i128"), None);
    assert_eq!(passed(&[], "address"), None);
}

#[test]
fn a_number_made_on_one_way_is_passed_though_the_constant_of_the_other_is_stored() {
    let either = EITHER.concat();
    assert_eq!(passed(&[&store("rsi", "half"), &either], "v"), Some(8));
    assert_eq!(passed(&[&either, &store("rsi", "v")], "v"), None);
}

#[test]
fn what_a_call_gave_is_passed_to_the_next_unless_it_is_kept() {
    let gave = "%r = \"high.call\"() <{callee = \"f\", returns_real}> : () -> i64\n";
    let widened = "%w = \"pcode.int_zext\"(%r) : (i64) -> i128\n";
    assert_eq!(passed(&[gave], "r"), Some(8));
    assert_eq!(passed(&[gave, widened], "w: i128"), Some(8));
    let other = untrimmed("%before", &[("r", XMM0)]);
    assert_eq!(passed(&[gave, &other], "r"), None);
}

#[test]
fn a_call_whose_other_result_alone_is_read_gives_a_number() {
    let call = "%a, %b = \"high.call\"(%rdi) <{callee = \"f\"}> : (i64) -> (i64, i128)\n";
    let read = "%x = \"pcode.subpiece\"(%b, %zero) : (i128, i32) -> i64\n";
    let kept = store("rsi", "x");
    let mut function = x86_function(&[call, read, &kept, &back(&["rdi"])].concat());
    find_real_results(&mut function).unwrap();
    let call = "%a = \"high.call\"(%rdi) <{callee = \"f\", returns_real}> : (i64) -> i64\n\
                %b = \"pcode.int_zext\"(%a) : (i64) -> i128\n";
    let expected = x86_function(&[call, read, &kept, &back(&["rdi"])].concat());
    assert_eq!(printed(&function), printed(&expected));

    // Where the register is no wider than the number, nothing is widened.
    let narrow = "%a, %x = \"high.call\"(%rdi) <{callee = \"f\"}> : (i64) -> (i64, i64)\n";
    let mut function = x86_function(&[narrow, &kept, &back(&["rdi"])].concat());
    find_real_results(&mut function).unwrap();
    let call = "%x = \"high.call\"(%rdi) <{callee = \"f\", returns_real}> : (i64) -> i64\n";
    let expected = x86_function(&[call, &kept, &back(&["rdi"])].concat());
    assert_eq!(printed(&function), printed(&expected));

    // One that is read as a whole number too stays as it is.
    let both = store("rsi", "a");
    let call = "%a, %b = \"high.call\"(%rdi) <{callee = \"f\"}> : (i64) -> (i64, i128)\n";
    let mut function = x86_function(&[call, read, &both, &kept, &back(&["rdi"])].concat());
    let before = printed(&function);
    find_real_results(&mut function).unwrap();
    assert_eq!(printed(&function), before);
}

#[test]
fn a_value_is_cut_where_it_was_widened() {
    const RDI: usize = 1;
    const EIGHT: usize = 9;
    const WIDENED: usize = 11;
    const JOINED: usize = 12;
    let body = "%w = \"pcode.int_zext\"(%rdi) : (i64) -> i128\n\
                %u = \"pcode.piece\"(%rsi, %rdi) : (i64, i64) -> i128\n";
    let of = |value, width| {
        let mut function = x86_function(&(body.to_owned() + &back(&["rdi"])));
        let exit = function.exits()[0];
        let found = cut(&mut function, ValueId::new(value), width, exit).unwrap();
        (found.index(), function.size_of(found).unwrap())
    };
    assert_eq!(of(WIDENED, 8), (RDI, 8));
    assert_eq!(of(JOINED, 8), (RDI, 8));
    // A value that is no wider stays as it is.
    assert_eq!(of(EIGHT, 8), (EIGHT, 8));
    assert_eq!(of(EIGHT, 10), (EIGHT, 8));
    // Any other is cut anew.
    let (found, width) = of(RDI, 4);
    assert!(found > JOINED);
    assert_eq!(width, 4);
}

#[test]
fn a_plain_number_is_one_somebody_would_write() {
    let mut function = x86_function(&back(&["rdi"]));
    let mut is_plain = |bits: u128, size| {
        let made = constant_of(&mut function, Number::from(bits), size).unwrap();
        is_plain_number(&function, function.result(made)).unwrap()
    };
    assert!(is_plain(0x3FE0_0000_0000_0000, 8));
    assert!(is_plain(0xBF80_0000, 4));
    assert!(is_plain(0x3FFF_8000_0000_0000_0000, 10));
    // An address, no number at all, one without end, nothing, and a
    // width such numbers don't have.
    assert!(!is_plain(0x10_1180, 8));
    assert!(!is_plain(0x7FF8_0000_0000_0000, 8));
    assert!(!is_plain(0x7FF0_0000_0000_0000, 8));
    assert!(!is_plain(0, 8));
    assert!(!is_plain(1e-37_f64.to_bits().into(), 8));
    assert!(!is_plain(0x3FE0_0000_0000_0000, 16));
}
