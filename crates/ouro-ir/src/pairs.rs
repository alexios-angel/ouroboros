//! Results that take two registers.
//!
//! A number of 128 bits in a 64-bit program, and a small structure, comes
//! back half in one register and half in another. The code of a function does
//! not say that it hands one back, as any function may leave something in the
//! second register. It shows where the two are the halves of one sum or
//! product, and where a caller reads the second register after the call. So
//! every call is given the register as a result. Where it is read, the call
//! is made to hand back one number twice as wide, and the callee is noted,
//! for the pipeline to do it again with both halves returned.
//!
//! The compiler has functions of its own for arithmetic on such numbers, and
//! no program calls them by name in its source. A call of one is written as
//! the arithmetic it does.

use std::collections::BTreeSet;

use ouro_core::Opcode::{
    self, IntAdd, IntCarry, IntDiv, IntLess, IntMult, IntRem, IntSDiv, IntSRem, IntSub, IntZExt,
    Piece, SubPiece,
};
use rustc_hash::FxHashMap;

use crate::Stop;
use crate::conventions::Conventions;
use crate::double_prec::each_side_has_its_low_half;
use crate::function::{Function, NewOp, OpId, Operands, ValueId};
use crate::kinds::{Kind, Pcode};
use crate::make::{compute, constant_of, int_type};
use crate::place::Place;
use crate::rules::{at, inputs_of};
use ouro_core::number::Number;

/// Which result of a call the second register is, and which value of a
/// return: it comes after the one for whole numbers and the one for
/// floating-point numbers.
pub(crate) const SECOND: usize = 2;

/// Which of its result registers a callee gives something back in.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Gives {
    /// None: a library's header says so.
    Nothing,
    /// One: a library's header names a type that fits one.
    One,
    /// Both registers hold the one result.
    Pair,
    /// The second register still holds what it did before the call.
    Kept,
    /// One, unless the caller reads the second.
    Unknown,
}

impl Gives {
    /// The way the Python names by this number.
    #[must_use]
    pub const fn from_number(number: u32) -> Option<Self> {
        Some(match number {
            0 => Self::Nothing,
            1 => Self::One,
            2 => Self::Pair,
            3 => Self::Kept,
            4 => Self::Unknown,
            _ => return None,
        })
    }
}

/// What a function does with the second register of a result.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Second {
    /// Nothing says that it matters.
    #[default]
    Unsaid,
    /// It hands back one number in both.
    Pair,
    /// Its callers want the second, and it leaves that as it was.
    Kept,
}

/// The operation that one of the compiler's own functions does on numbers of
/// two words of `word` bytes, when `name` is one of those: `__udivti3`.
pub(crate) fn arithmetic_of(name: &str, word: u32) -> Option<Opcode> {
    // Zig writes the file each of them is in before its name.
    let plain = name.rsplit('.').next()?;
    let (operation, width) = plain.split_at_checked(plain.len().checked_sub(3)?)?;
    let operation = match operation {
        "__udiv" => IntDiv,
        "__umod" => IntRem,
        "__div" => IntSDiv,
        "__mod" => IntSRem,
        "__mul" => IntMult,
        _ => return None,
    };
    matches!((width, word), ("di3", 4) | ("ti3", 8)).then_some(operation)
}

/// Whether a value is what a call left in the second register of a result,
/// which it is not known to have put there.
pub(crate) fn is_leftover(function: &Function, value: ValueId) -> bool {
    function.maker(value).is_some_and(|call| {
        function[call].kind.is_call() && function.results(call).skip(SECOND).any(|one| one == value)
    })
}

/// Whether a value is what a result register, `result`, held when the
/// function was entered.
pub(crate) fn is_untouched(function: &Function, value: ValueId, result: Option<Place>) -> bool {
    match function.maker(value).map(|maker| &function[maker].kind) {
        Some(Kind::Pcode(Pcode::Undef)) => true,
        Some(Kind::Pcode(Pcode::Input { varnode })) => Some(*varnode) == result,
        _ => false,
    }
}

/// A value nothing is known of in the place of `value`, made before `op`.
pub(crate) fn lost(function: &mut Function, value: ValueId, op: OpId) -> Result<ValueId, Stop> {
    let nothing = function.make(Pcode::Undef, &[], function[value].ty);
    function.insert_before(nothing, op)?;
    Ok(function.result(nothing))
}

/// Have what reads the results of a call from the one at `first` on read
/// nothing known.
pub(crate) fn forget(function: &mut Function, call: OpId, first: usize) -> Result<(), Stop> {
    for result in function.results(call).skip(first) {
        if function.is_read(result) {
            let nothing = lost(function, result, call)?;
            function.replace_all_uses_with(result, nothing);
        }
    }
    Ok(())
}

/// What a call is thought to pass, where nothing says so but the registers
/// that are set. One between them that an earlier call left something in is
/// not read by that.
pub(crate) fn without_leftovers(
    function: &mut Function,
    call: OpId,
    kept: &mut [ValueId],
) -> Result<(), Stop> {
    for value in kept {
        if is_leftover(function, *value) {
            *value = lost(function, *value, call)?;
        }
    }
    Ok(())
}

/// Have what read the two registers after a call read the halves of `both`.
fn give_halves(function: &mut Function, call: OpId, both: ValueId) -> Result<(), Stop> {
    let low = function.result(call);
    let high = function.results(call).last().unwrap_or(low);
    for (half, start) in [(low, 0), (high, function.size_of(low)?)] {
        if !function.is_read(half) {
            continue;
        }
        let size = function.size_of(half)?;
        let skipped = constant_of(function, Number::from(start), 4)?;
        let inputs = [both, function.result(skipped)];
        let cut = compute(function, SubPiece, &inputs, size.into())?;
        function.insert_all_before(&[skipped, cut], call)?;
        function.replace_all_uses_with(half, function.result(cut));
    }
    forget(function, call, 0)
}

/// Write a call that does arithmetic on two numbers, each given as its low
/// word and its high one, as that arithmetic.
pub(crate) fn do_arithmetic(
    function: &mut Function,
    call: OpId,
    operation: Opcode,
    words: [ValueId; 4],
) -> Result<(), Stop> {
    let [low, high, other_low, other_high] = words;
    let width = 2 * u64::from(function.size_of(low)?);
    let one = compute(function, Piece, &[high, low], width)?;
    let other = compute(function, Piece, &[other_high, other_low], width)?;
    let sides = [function.result(one), function.result(other)];
    let made = compute(function, operation, &sides, width)?;
    function.insert_all_before(&[one, other, made], call)?;
    give_halves(function, call, function.result(made))?;
    function.erase_op(call, true)
}

/// Make a call hand back one number as wide as both registers.
fn with_pair(function: &mut Function, call: OpId) -> Result<(), Stop> {
    let width = 2 * u64::from(function.size_of(function.result(call))?);
    let ty = int_type(function, width)?;
    let held = &function[call];
    let (kind, operands, at) = (held.kind.clone(), held.operands.clone(), held.at);
    let made = function.create(NewOp::reading(kind, &operands).making(&[ty]).from(at));
    function.insert_before(made, call)?;
    give_halves(function, call, function.result(made))?;
    function.erase_op(call, true)
}

/// Give up the results of a call that its callee is known not to give.
/// `before` is what the second result register held as the call was made.
pub(crate) fn settle(
    function: &mut Function,
    call: OpId,
    gives: Gives,
    before: Option<ValueId>,
) -> Result<(), Stop> {
    let second = function.results(call).nth(SECOND);
    match (gives, second, before) {
        (Gives::Nothing, _, _) => forget(function, call, 0),
        (Gives::Unknown, _, _) | (_, None, _) => Ok(()),
        (Gives::Pair, Some(_), _) => with_pair(function, call),
        (Gives::Kept, Some(second), Some(before)) => {
            function.replace_all_uses_with(second, before);
            Ok(())
        }
        (Gives::One | Gives::Kept, Some(_), _) => forget(function, call, SECOND),
    }
}

/// The return in one place with a call, when nothing is known of what it
/// reads, and the address of the two. A function leaves so by a jump to its
/// callee, and where that never comes back. What was in a register before and
/// is still there may be a result.
pub(crate) fn empty_exit(function: &Function, call: OpId) -> Option<(OpId, u64)> {
    let exit = function[function[call].block?].last_op?;
    let held = &function[exit];
    let is_exit = matches!(held.kind, Kind::Pcode(Pcode::Return { .. }));
    let mut values = held.operands.iter();
    let is_empty = values.all(|value| is_untouched(function, *value, None));
    let address = held.at.filter(|_| is_exit && is_empty)?;
    (function[call].at == Some(address)).then_some((exit, address))
}

/// Make each call whose second register is read hand back both as one
/// number. Gives the functions called so, of the `targets` known for the
/// calls.
pub(crate) fn find_pairs(
    function: &mut Function,
    targets: &FxHashMap<OpId, u64>,
) -> Result<Vec<u64>, Stop> {
    let mut found = BTreeSet::new();
    for op in function.ops_in_order() {
        let second = function.results(op).nth(SECOND);
        if function[op].kind.is_call() && second.is_some_and(|second| function.is_read(second)) {
            found.extend(targets.get(&op));
            with_pair(function, op)?;
        }
    }
    Ok(found.into_iter().collect())
}

/// Whether two values are the halves of one product, sum or difference, as
/// the machine works them out. Nobody has the upper half worked out who does
/// not want it.
fn is_upper_half(function: &Function, high: ValueId, low: ValueId) -> Result<bool, Stop> {
    if let Some(top) = inputs_of(function, high, SubPiece) {
        let whole = inputs_of(function, at(&top, 0)?, IntMult);
        let part = inputs_of(function, low, IntMult);
        return match (whole, part) {
            (Some(whole), Some(part)) => each_side_has_its_low_half(function, &whole, &part),
            _ => Ok(false),
        };
    }
    // What one half carries over to the other is worked out from what the low
    // one is made of.
    let carries = |side: ValueId, flag: Opcode, part: &Operands| {
        let wide = inputs_of(function, side, IntZExt)?;
        Some(inputs_of(function, *wide.first()?, flag)? == *part)
    };
    let found = [(IntAdd, IntCarry), (IntSub, IntLess)]
        .into_iter()
        .any(|(kind, flag)| {
            let part = inputs_of(function, low, kind);
            let sides = inputs_of(function, high, kind);
            part.zip(sides).is_some_and(|(part, sides)| {
                let mut sides = sides.into_iter();
                sides.any(|side| carries(side, flag, &part) == Some(true))
            })
        });
    Ok(found)
}

/// Have the returns, which read both registers, hand back what the function
/// gives. That is one number of the two where a caller `wanted` it or the
/// two are the halves of one, and else what the first holds.
pub(crate) fn join_returns(
    function: &mut Function,
    conventions: &Conventions,
    wanted: bool,
) -> Result<Second, Stop> {
    let mut exits = function.exits();
    exits.retain(|exit| function[*exit].operands.len() > SECOND);
    let (mut keeps, mut halves) = (true, !exits.is_empty());
    for exit in &exits {
        let values = &function[*exit].operands;
        let (low, high) = (values[0], values[SECOND]);
        keeps &= is_untouched(function, high, conventions.results.get(SECOND).copied());
        halves = halves && is_upper_half(function, high, low)?;
    }
    let pair = halves || (wanted && !keeps);
    for exit in &exits {
        hand_back(function, *exit, pair)?;
    }
    Ok(match (pair, wanted && !exits.is_empty()) {
        (true, _) => Second::Pair,
        (false, true) => Second::Kept,
        (false, false) => Second::Unsaid,
    })
}

/// Have a return that reads both registers hand back one number of the two
/// where they are a `pair`, and else what the first holds.
fn hand_back(function: &mut Function, exit: OpId, pair: bool) -> Result<(), Stop> {
    let values = function[exit].operands.clone();
    if !pair {
        return replace_return(function, exit, &values[..SECOND]);
    }
    let width = 2 * u64::from(function.size_of(values[0])?);
    let both = compute(function, Piece, &[values[SECOND], values[0]], width)?;
    function.insert_before(both, exit)?;
    replace_return(function, exit, &[function.result(both)])
}

/// A return of `values` in place of `exit`, that carries what it carried.
pub(crate) fn replace_return(
    function: &mut Function,
    exit: OpId,
    values: &[ValueId],
) -> Result<(), Stop> {
    let (kind, at) = (function[exit].kind.clone(), function[exit].at);
    let made = function.create(NewOp::reading(kind, values).from(at));
    function.insert_before(made, exit)?;
    function.erase_op(exit, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use crate::kinds::High;
    use crate::testing::{RDX, back, conventions, printed, register, x86, x86_function};

    /// A function that gives back what `body` leaves in the registers.
    fn leaving(body: &str, values: &[&str]) -> Function {
        let low = "%x = \"pcode.subpiece\"(%xmm0, %zero) : (i128, i32) -> i64\n";
        x86_function(&(low.to_owned() + body + &back(values)))
    }

    /// A computation on values of 64 bits.
    fn word(name: &str, operation: &str, inputs: &str) -> String {
        format!("%{name} = \"pcode.{operation}\"({inputs}) : (i64, i64) -> i64\n")
    }

    /// The low half of a product and the high one, and the low half of another.
    fn product() -> String {
        "%a = \"pcode.int_zext\"(%rdi) : (i64) -> i128\n\
         %b = \"pcode.int_zext\"(%rsi) : (i64) -> i128\n"
            .to_owned()
            + "%wide = \"pcode.int_mult\"(%a, %b) : (i128, i128) -> i128\n"
            + "%hi = \"pcode.subpiece\"(%wide, %eight) : (i128, i64) -> i64\n"
            + &word("lo", "int_mult", "%rdi, %rsi")
            + &word("other", "int_mult", "%rdi, %rdi")
    }

    /// Two words worked out by `operation`, the high one with what `flag`
    /// says the low one carries over.
    fn with_carry(operation: &str, flag: &str) -> String {
        word("lo", operation, "%rdi, %rsi")
            + &format!("%over = \"pcode.{flag}\"(%rdi, %rsi) : (i64, i64) -> i1\n")
            + "%one = \"pcode.int_zext\"(%over) : (i1) -> i64\n"
            + &word("hi", operation, "%rdx, %one")
    }

    /// What is made of the second register of a function that leaves `values`
    /// in the three of a result, and how wide what each return hands back is.
    fn joined(body: &str, values: &[&str], wanted: bool) -> (Second, Vec<Vec<u32>>) {
        let mut function = leaving(body, values);
        let second = join_returns(&mut function, &x86(), wanted).unwrap();
        let widths = |exit: OpId| {
            let values = function[exit].operands.iter();
            values
                .map(|value| function.size_of(*value).unwrap())
                .collect()
        };
        (second, function.exits().into_iter().map(widths).collect())
    }

    /// Where the exit is that is in one place with a call at 0x1000, when these
    /// lines come after that.
    fn empty_after(lines: &str) -> Option<u64> {
        let before = "\"pcode.call\"() <{target = 1 : ui64}> {at = 4096 : ui64} : () -> ()\n\
                      %u = \"pcode.undef\"() : () -> i64\n";
        let function = x86_function(&(before.to_owned() + lines));
        let mut ops = function.ops_in_order().into_iter();
        let call = ops.find(|op| function[*op].kind.is_call());
        empty_exit(&function, call.unwrap()).map(|(_, address)| address)
    }

    #[test]
    fn an_exit_is_empty_when_nothing_is_known_of_what_it_reads() {
        let back = |value: &str, address: u32| {
            format!("\"pcode.return\"(%{value}) {{at = {address} : ui64}} : (i64) -> ()\n")
        };
        assert_eq!(empty_after(&back("u", 4096)), Some(4096));
        assert_eq!(empty_after(&back("u", 4100)), None);
        // The callee leaves this as it was.
        assert_eq!(empty_after(&back("half", 4096)), None);
        // The function goes on after the call.
        let on = "\"cf.br\"()[^on] {at = 4096 : ui64} : () -> ()\n^on:\n".to_owned();
        assert_eq!(empty_after(&(on + &back("u", 4096))), None);
    }

    #[test]
    fn the_halves_of_one_number_are_given_as_one() {
        let one = (Second::Pair, vec![vec![16]]);
        let halves = ["lo", "x", "hi"];
        assert_eq!(joined(&product(), &halves, false), one);
        assert_eq!(
            joined(&with_carry("int_add", "int_carry"), &halves, false),
            one
        );
        assert_eq!(
            joined(&with_carry("int_sub", "int_less"), &halves, false),
            one
        );
    }

    #[test]
    fn what_are_no_halves_of_one_number_stays_apart() {
        let first = (Second::Unsaid, vec![vec![8, 8]]);
        assert_eq!(joined(&product(), &["other", "x", "hi"], false), first);
        // A sum, and the borrow of a difference.
        let mixed = with_carry("int_add", "int_less");
        assert_eq!(joined(&mixed, &["lo", "x", "hi"], false), first);
        assert_eq!(joined("", &["rdi", "x", "rsi"], false), first);
    }

    #[test]
    fn a_caller_that_reads_the_second_register_is_given_it() {
        assert_eq!(
            joined("", &["rdi", "x", "rsi"], true),
            (Second::Pair, vec![vec![16]])
        );
        // What the register held before is what a caller reads after.
        assert_eq!(
            joined("", &["rdi", "x", "rdx"], true),
            (Second::Kept, vec![vec![8, 8]])
        );
        // One way out that sets it is enough.
        let two_ways = "%t = \"pcode.load\"(%rdi) : (i64) -> i1\ncf.cond_br %t, ^one, ^two\n^one:\n"
            .to_owned()
            + &back(&["rdi", "x", "rdx"]) + "^two:\n";
        let found = joined(&two_ways, &["rdi", "x", "rsi"], true);
        assert_eq!(found, (Second::Pair, vec![vec![16]; 2]));
    }

    #[test]
    fn a_return_of_one_register_says_nothing_of_a_second() {
        assert_eq!(joined("", &["rdi"], true), (Second::Unsaid, vec![vec![8]]));
    }

    /// A function that hands back the three registers of a call's result,
    /// or what `after` makes of them, once it stored one of them.
    fn called(call: &str, stored: &str) -> Function {
        x86_function(&format!(
            "{call}\"pcode.store\"(%rsi, %{stored}) : (i64, i64) -> ()\n{}",
            back(&["low", "real", "rdx"])
        ))
    }

    const CALL: &str = "%low, %real, %high = \"pcode.call\"(%rdi, %rdx) \
                        <{target = 4096 : ui64}> : (i64, i64) -> (i64, i64, i64)\n";
    /// The same call once it gives one number, and the halves of that.
    const PAIRED: &str = "%both = \"pcode.call\"(%rdi, %rdx) <{target = 4096 : ui64}> : (i64, i64) -> i128\n\
                          %from = \"pcode.const\"() <{value = 0 : i32}> : () -> i32\n\
                          %low = \"pcode.subpiece\"(%both, %from) : (i128, i32) -> i64\n\
                          %past = \"pcode.const\"() <{value = 8 : i32}> : () -> i32\n\
                          %high = \"pcode.subpiece\"(%both, %past) : (i128, i32) -> i64\n\
                          %real = \"pcode.undef\"() : () -> i64\n";

    /// The call of a function there is one of.
    fn call_of(function: &Function) -> OpId {
        let ops = function.ops_in_order().into_iter();
        let mut calls = ops.filter(|op| function[*op].kind.is_call());
        calls.next().unwrap()
    }

    #[test]
    fn a_call_whose_second_register_is_read_gives_one_number() {
        let mut function = called(CALL, "high");
        let targets = [(call_of(&function), 4096)].into_iter().collect();
        assert_eq!(find_pairs(&mut function, &targets), Ok(vec![4096]));
        assert_eq!(printed(&function), printed(&called(PAIRED, "high")));

        let mut function = called(CALL, "low");
        let before = printed(&function);
        assert_eq!(find_pairs(&mut function, &targets), Ok(vec![]));
        assert_eq!(printed(&function), before);
    }

    #[test]
    fn what_is_known_of_a_callee_settles_the_second_register() {
        let settled = |gives| {
            let mut function = called(CALL, "high");
            let call = call_of(&function);
            let before = function[call].operands[1];
            settle(&mut function, call, gives, Some(before)).unwrap();
            printed(&function)
        };
        assert_eq!(settled(Gives::Unknown), printed(&called(CALL, "high")));
        assert_eq!(settled(Gives::Pair), printed(&called(PAIRED, "high")));
        // What was in the register before the call is what is there after it.
        assert_eq!(settled(Gives::Kept), printed(&called(CALL, "rdx")));
        let lost = |name: &str| format!("%{name} = \"pcode.undef\"() : () -> i64\n");
        let call = CALL.replace("%high", "%rest");
        assert_eq!(
            settled(Gives::One),
            printed(&called(&(lost("high") + &call), "high"))
        );
        let call = "%a, %b, %c = ".to_owned() + CALL.split_once("= ").unwrap().1;
        let nothing = lost("low") + &lost("real") + &lost("high") + &call;
        assert_eq!(settled(Gives::Nothing), printed(&called(&nothing, "high")));
    }

    #[test]
    fn a_call_of_the_compilers_own_arithmetic_is_that_arithmetic() {
        let mut function = called(CALL, "high");
        let call = call_of(&function);
        let [rdi, rdx] = function[call].operands[..] else {
            panic!("the call reads two values");
        };
        do_arithmetic(&mut function, call, IntDiv, [rdi, rdx, rdx, rdi]).unwrap();
        let divided = "%one = \"pcode.piece\"(%rdx, %rdi) : (i64, i64) -> i128\n\
                       %other = \"pcode.piece\"(%rdi, %rdx) : (i64, i64) -> i128\n\
                       %both = \"pcode.int_div\"(%one, %other) : (i128, i128) -> i128\n";
        let halves = PAIRED.split_once('\n').unwrap().1;
        let expected = called(&(divided.to_owned() + halves), "high");
        assert_eq!(printed(&function), printed(&expected));
    }

    #[test]
    fn the_name_of_the_arithmetic_says_how_wide_it_is() {
        for (name, word, operation) in [
            ("__udivti3", 8, Some(IntDiv)),
            ("__modti3", 8, Some(IntSRem)),
            ("__divti3", 8, Some(IntSDiv)),
            ("__muldi3", 4, Some(IntMult)),
            ("compiler_rt.udivmodti4.__umodti3", 8, Some(IntRem)),
            ("__udivdi3", 8, None),
            ("__udivti3", 4, None),
            ("divti3", 8, None),
            ("__udivmodti4", 8, None),
            ("ti3", 8, None),
            ("é3", 8, None),
            ("", 8, None),
        ] {
            assert_eq!(
                arithmetic_of(name, word),
                operation,
                "{name} of {word} bytes"
            );
        }
    }

    #[test]
    fn only_the_second_register_after_a_call_is_left_over() {
        let function = called(CALL, "high");
        let left = |index| {
            let mut results = function.results(call_of(&function));
            is_leftover(&function, results.nth(index).unwrap())
        };
        assert_eq!([left(0), left(1), left(2)], [false, false, true]);
        assert!(!is_leftover(&function, ValueId::new(0)));
        assert!(is_untouched(&function, ValueId::new(4), Some(RDX)));
        assert!(!is_untouched(&function, ValueId::new(4), None));
    }

    /// The one type the next functions have: 64 bits.
    const QUAD: usize = 0;

    /// What `join_returns` makes of a return of `low`, something, and `high`
    /// of that and of a flag that `widened` widens.
    fn halves(high: Opcode, low: Opcode, widened: Kind) -> Result<Second, Stop> {
        let mut build = Build::new(&[64, 128]);
        let block = build.block(&[]);
        let varnode = register(0, 8);
        let a = build.op(block, Pcode::Input { varnode }, &[], QUAD);
        let flag_of = if low == IntSub { IntLess } else { IntCarry };
        let low = build.op(block, low, &[a, a], QUAD);
        let flag = build.op(block, flag_of, &[a, a], QUAD);
        let flag = build.op(block, widened, &[flag], QUAD);
        let high = build.op(block, high, &[a, flag], QUAD);
        build.append(block, NewOp::reading(Pcode::RETURN, &[low, a, high]));
        join_returns(&mut build.done(), &conventions(), false)
    }

    #[test]
    fn a_return_of_two_halves_hands_back_one_number() {
        for (high, low) in [(IntAdd, IntAdd), (IntSub, IntSub)] {
            assert_eq!(halves(high, low, IntZExt.into()), Ok(Second::Pair));
        }
        for (high, low, widened) in [
            (IntAdd, IntSub, IntZExt.into()),
            (IntAdd, IntAdd, Pcode::Load.into()),
            (SubPiece, IntAdd, IntZExt.into()),
            (IntMult, IntMult, IntZExt.into()),
        ] {
            assert_eq!(halves(high, low, widened), Ok(Second::Unsaid));
        }
    }

    #[test]
    fn a_return_hands_back_the_first_register_alone() {
        let mut build = Build::new(&[64]);
        let block = build.block(&[]);
        let call = NewOp::reading(High::call("f".into()), &[]).making(&[]);
        build.append(block, call);
        let values = [1, 2, 3].map(|number| build.constant(block, number, QUAD));
        build.append(block, NewOp::reading(Pcode::RETURN, &values));
        let mut function = build.done();
        let found = join_returns(&mut function, &conventions(), false);
        assert_eq!(found, Ok(Second::Unsaid));
        assert!(
            text(&function)[0].ends_with("return(v0, v1)"),
            "{:?}",
            text(&function)
        );
    }
}
