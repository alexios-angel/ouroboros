//! Takes a floating-point number out of the wide register it is kept in.
//!
//! A processor keeps a `double` in the low half of a 128-bit register and
//! carries the whole register along. Where nothing reads the upper half but to
//! carry it on, a variable is made as wide as the number in it. Two numbers
//! loaded at once and then taken apart are loaded one by one.

use ouro_core::Opcode::{
    self, Copy, IntAdd, IntAnd, IntLeft, IntMult, IntNegative, IntNot, IntOr, IntSExt, IntSub,
    IntXor, IntZExt, Piece, SubPiece,
};

use crate::Stop;
use crate::conventions::Conventions;
use crate::function::{BlockId, Def, Function, NewOp, OpId, Use, ValueId};
use crate::kinds::{Cf, Kind, Pcode};
use crate::make::{compute, constant_of, int_type};
use crate::reals::cut;
use crate::web::makes_real;
use ouro_core::number::{Number, below};

/// How many bytes wide such a register is, and each of the two numbers in it.
const WIDE: u32 = 16;
const HALF: u32 = 8;

/// Whether each low byte of a computation's result is made of no higher byte
/// of what it is given.
const fn carries_up(opcode: Opcode) -> bool {
    matches!(
        opcode,
        Copy | IntZExt
            | IntSExt
            | IntAdd
            | IntSub
            | IntMult
            | IntNegative
            | IntNot
            | IntAnd
            | IntOr
            | IntXor
    )
}

/// How many low bytes a reader reads of a value, given how many are read of
/// what it makes: `need`.
fn demand(function: &Function, (value, reader): (ValueId, Use), need: &[u32]) -> Result<u32, Stop> {
    let whole = function.size_of(value)?;
    let read_of = |value: ValueId| need[value.index()];
    let op = &function[reader.op];
    let is_first = reader.index == 0;
    let opcode = match op.kind {
        // What a branch goes by is read as it is, and what is handed on as it
        // is read there.
        Kind::Cf(Cf::CondBranch { .. } | Cf::Switch { .. }) if is_first => return Ok(whole),
        Kind::Cf(_) => return Ok(function.handed_on_as(reader).map_or(0, read_of)),
        Kind::Compute(opcode) => opcode,
        _ => return Ok(whole),
    };
    let wanted = read_of(function.result(reader.op));
    let read = match opcode {
        SubPiece if is_first => {
            let start = op
                .operands
                .get(1)
                .and_then(|start| function.constant(*start));
            match start.map(|start| below(start, whole)) {
                Some(Some(start)) if wanted > 0 => start + wanted,
                Some(_) if wanted == 0 => 0,
                _ => whole,
            }
        }
        // The upper part of what is made is only read past the lower one.
        Piece if is_first => match op.operands.get(1) {
            Some(low) => wanted.saturating_sub(function.size_of(*low)?),
            None => whole,
        },
        Piece => wanted,
        IntLeft if is_first => wanted,
        opcode if carries_up(opcode) => wanted,
        _ => whole,
    };
    Ok(read.min(whole))
}

/// How many of a value's low bytes its readers read, as far as is known.
fn demanded(function: &Function, value: ValueId, need: &[u32]) -> Result<u32, Stop> {
    let mut read = 0;
    for reader in function.readers(value) {
        read = read.max(demand(function, (value, reader), need)?);
    }
    Ok(read)
}

/// How many of each value's low bytes something reads, other than to carry
/// them on, by the number of the value.
pub(crate) fn demands(function: &Function) -> Result<Vec<u32>, Stop> {
    let mut need = vec![0; function.values.len()];
    let mut pending = Vec::new();
    for block in function.blocks_in_order() {
        pending.extend(&function[block].args);
        pending.extend(function.ops_of(block).flat_map(|op| function.results(op)));
    }
    // Which values are still to be looked at. The last comes first, as what
    // reads a value mostly comes after it.
    let mut waits = vec![true; function.values.len()];
    while let Some(value) = pending.pop() {
        waits[value.index()] = false;
        let read = demanded(function, value, &need)?;
        if read <= need[value.index()] {
            continue;
        }
        need[value.index()] = read;
        // More is read now of what the value is made of.
        let again = |from: &ValueId| !std::mem::replace(&mut waits[from.index()], true);
        match function[value].def {
            Def::Argument { block, index } => {
                pending.extend(function.arriving(block, index)?.into_iter().filter(again));
            }
            Def::Result { op, .. } => {
                pending.extend(function[op].operands.iter().copied().filter(again));
            }
        }
    }
    Ok(need)
}

/// Have every branch to a block hand on the low `width` bytes of the argument
/// at `index`, as the block's last one, in place of the whole.
fn hand_low_bytes(
    function: &mut Function,
    (block, index): (BlockId, u32),
    width: u32,
) -> Result<(), Stop> {
    for edge in function.predecessors(block)? {
        let mut given = function.edge_operands(edge)?;
        let last = function[edge.source].last_op;
        let (Some(last), Some(value)) = (last, given.get(index as usize).copied()) else {
            return Err(Stop::Malformed(
                "a branch that hands on less than its block takes",
            ));
        };
        given.remove(index as usize);
        given.push(cut(function, value, width, last)?);
        function.assign(edge, &given)?;
    }
    Ok(())
}

/// Hand a block only the low `width` bytes of an argument, as its last one.
fn narrow_argument(function: &mut Function, old: ValueId, width: u32) -> Result<(), Stop> {
    let Def::Argument { block, index } = function[old].def else {
        return Err(Stop::Malformed("an argument that is none"));
    };
    let ty = int_type(function, width.into())?;
    let new = function.add_arg(block, ty);
    hand_low_bytes(function, (block, index), width)?;
    let size = function.size_of(old)?;
    let wide = compute(function, IntZExt, &[new], size.into())?;
    let Some(first) = function[block].first_op else {
        return Err(Stop::Malformed("a block with no operation"));
    };
    function.insert_before(wide, first)?;
    function.replace_all_uses_with(old, function.result(wide));
    function.erase_arg(old, true)
}

/// The halves a wide value is cut to, each with where in it the half starts.
/// None where something else is read of it.
fn halves_of(function: &Function, value: ValueId) -> Result<Option<Vec<(OpId, u32)>>, Stop> {
    let mut halves = Vec::new();
    for reader in function.readers(value) {
        let cut = &function[reader.op];
        let start = match (&cut.kind, &cut.operands[..]) {
            (Kind::Compute(SubPiece), [_, start]) => function.constant(*start),
            _ => None,
        };
        let start = start.and_then(|start| below(start, WIDE));
        let Some(start @ (0 | HALF)) = start else {
            return Ok(None);
        };
        if function.size_of(function.result(reader.op))? != HALF {
            return Ok(None);
        }
        halves.push((reader.op, start));
    }
    // The readers of a value are in no order that means anything.
    halves.sort_by_key(|(_, start)| *start);
    Ok(Some(halves).filter(|halves| !halves.is_empty()))
}

/// The half of what `load` loads that starts at its byte `start`, loaded by
/// itself before it.
fn load_half(function: &mut Function, load: OpId, start: u32) -> Result<ValueId, Stop> {
    let (pointer, at) = (function[load].operands[0], function[load].at);
    let size = function.size_of(pointer)?;
    let offset = constant_of(function, Number::from(start), size)?;
    let inputs = [pointer, function.result(offset)];
    let address = compute(function, IntAdd, &inputs, size.into())?;
    let read = [function.result(address)];
    let ty = int_type(function, HALF.into())?;
    let part = function.create(NewOp::reading(Pcode::Load, &read).making(&[ty]).from(at));
    function.insert_all_before(&[offset, address, part], load)?;
    Ok(function.result(part))
}

/// Load the two halves of a wide value one by one, where only halves of it
/// are read. Says whether that was so.
fn split_load(function: &mut Function, load: OpId) -> Result<bool, Stop> {
    if function[load].kind != Pcode::Load || function.size_of(function.result(load))? != WIDE {
        return Ok(false);
    }
    let Some(halves) = halves_of(function, function.result(load))? else {
        return Ok(false);
    };
    for (half, start) in halves {
        let part = load_half(function, load, start)?;
        function.replace_all_uses_with(function.result(half), part);
        function.erase_op(half, true)?;
    }
    function.erase_op(load, true)?;
    Ok(true)
}

/// Make each variable that carries a floating-point number as wide as the
/// number. Says whether anything changed. A function with no such number is
/// left as it is.
pub(crate) fn take_from_lanes(
    function: &mut Function,
    conventions: &Conventions,
) -> Result<bool, Stop> {
    let ops = function.ops_in_order();
    let is_real = |op: &OpId| function[*op].kind.opcode().is_some_and(makes_real);
    if !ops.iter().any(is_real) {
        return Ok(false);
    }
    let mut changed = false;
    if !conventions.memory_bigendian {
        for op in ops {
            changed |= split_load(function, op)?;
        }
    }
    let blocks = function.blocks_in_order();
    let arguments: Vec<ValueId> = blocks
        .flat_map(|block| function[block].args.clone())
        .collect();
    let mut wide = Vec::new();
    for argument in arguments {
        if function.size_of(argument)? == WIDE {
            wide.push(argument);
        }
    }
    if wide.is_empty() {
        return Ok(changed);
    }
    let need = demands(function)?;
    for argument in wide {
        let read = need[argument.index()];
        if (1..=HALF).contains(&read) {
            narrow_argument(function, argument, if read <= 4 { 4 } else { HALF })?;
            changed = true;
        }
    }
    Ok(changed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{back, printed, x86, x86_function};

    const TWICE: &str = "%r = \"pcode.float_add\"(%x, %x) : (i64, i64) -> i64\n";

    /// The two halves of a wide value.
    fn halves(of: &str) -> String {
        format!(
            "%x = \"pcode.subpiece\"(%{of}, %zero) : (i128, i32) -> i64\n\
             %u = \"pcode.subpiece\"(%{of}, %eight) : (i128, i64) -> i64\n"
        )
    }

    fn taken(body: &str, conventions: &Conventions) -> (Function, bool) {
        let mut function = x86_function(body);
        let changed = take_from_lanes(&mut function, conventions).unwrap();
        (function, changed)
    }

    /// `do { x += x; } while (p);`, the upper half of the register carried
    /// along.
    fn turning() -> String {
        [
            "cf.br ^loop(%xmm0 : i128)\n^loop(%w: i128):\n",
            &halves("w"),
            TWICE,
            "%next = \"pcode.piece\"(%u, %r) : (i64, i64) -> i128\n\
          %t = \"pcode.load\"(%rdi) : (i64) -> i1\n\
          cf.cond_br %t, ^loop(%next : i128), ^end\n^end:\n",
            &back(&["rax", "r"]),
        ]
        .concat()
    }

    #[test]
    fn a_number_carried_in_a_wide_register_is_taken_out_of_it() {
        let (function, changed) = taken(&turning(), &x86());
        assert!(changed);
        // The upper half is still put above the lower one, though nobody
        // reads it now. What is tidied up later takes that out.
        let expected = turning()
            .replace(
                "cf.br ^loop(%xmm0 : i128)\n^loop(%w: i128):\n",
                "%none = \"pcode.const\"() <{value = 0 : i32}> : () -> i32\n\
                 %low = \"pcode.subpiece\"(%xmm0, %none) : (i128, i32) -> i64\n\
                 cf.br ^loop(%low : i64)\n^loop(%n: i64):\n\
                 %w = \"pcode.int_zext\"(%n) : (i64) -> i128\n",
            )
            .replace("^loop(%next : i128)", "^loop(%r : i64)");
        assert_eq!(printed(&function), printed(&x86_function(&expected)));
    }

    #[test]
    fn two_numbers_that_change_places_are_both_taken_out() {
        let body = [
            "cf.br ^loop(%xmm0, %xmm1 : i128, i128)\n^loop(%w: i128, %v: i128):\n\
             %x = \"pcode.subpiece\"(%w, %zero) : (i128, i32) -> i64\n",
            TWICE,
            "\"pcode.store\"(%rdi, %r) : (i64, i64) -> ()\n\
             %t = \"pcode.load\"(%rdi) : (i64) -> i1\n\
             cf.cond_br %t, ^loop(%v, %w : i128, i128), ^end\n^end:\n",
            &back(&["rax"]),
        ]
        .concat();
        let (function, changed) = taken(&body, &x86());
        assert!(changed);
        let mut arguments = function
            .blocks_in_order()
            .flat_map(|block| &function[block].args);
        assert!(arguments.all(|value| function.size_of(*value) == Ok(8)));
    }

    #[test]
    fn a_function_with_no_such_number_is_left_as_it_is() {
        let whole = turning().replace("float_add", "int_add");
        let (function, changed) = taken(&whole, &x86());
        assert!(!changed);
        assert_eq!(printed(&function), printed(&x86_function(&whole)));
    }

    #[test]
    fn a_register_whose_upper_half_is_read_stays_wide() {
        let body = [
            "cf.br ^next(%xmm0 : i128)\n^next(%w: i128):\n",
            &halves("w"),
            TWICE,
            "\"pcode.store\"(%rdi, %u) : (i64, i64) -> ()\n",
            &back(&["rax", "r"]),
        ]
        .concat();
        let (function, changed) = taken(&body, &x86());
        assert!(!changed);
        assert_eq!(printed(&function), printed(&x86_function(&body)));
    }

    /// Two numbers loaded at once, of which each half is read.
    fn loaded_at_once() -> String {
        [
            "%w = \"pcode.load\"(%rdi) {at = 4096 : ui64} : (i64) -> i128\n",
            &halves("w"),
            TWICE,
            "\"pcode.store\"(%rdi, %u) : (i64, i64) -> ()\n",
            &back(&["rax", "r"]),
        ]
        .concat()
    }

    #[test]
    fn two_numbers_loaded_at_once_are_loaded_one_by_one() {
        let (function, changed) = taken(&loaded_at_once(), &x86());
        assert!(changed);
        // The lower half is loaded first, though it was cut out first.
        let half = |name: &str, start: u32| {
            format!(
                "%a{name} = \"pcode.const\"() <{{value = {start} : i64}}> : () -> i64\n\
             %p{name} = \"pcode.int_add\"(%rdi, %a{name}) : (i64, i64) -> i64\n\
             %{name} = \"pcode.load\"(%p{name}) {{at = 4096 : ui64}} : (i64) -> i64\n"
            )
        };
        let expected = [
            &half("x", 0),
            &half("u", 8),
            TWICE,
            "\"pcode.store\"(%rdi, %u) : (i64, i64) -> ()\n",
            &back(&["rax", "r"]),
        ]
        .concat();
        assert_eq!(printed(&function), printed(&x86_function(&expected)));
    }

    #[test]
    fn a_wide_load_stays_where_more_than_its_halves_is_read_or_the_high_byte_comes_first() {
        let kept = |body: &str, conventions: &Conventions| {
            let (function, changed) = taken(body, conventions);
            assert!(!changed);
            assert_eq!(printed(&function), printed(&x86_function(body)));
        };
        let bigendian = Conventions {
            memory_bigendian: true,
            ..x86()
        };
        kept(&loaded_at_once(), &bigendian);
        // The value is stored whole besides.
        let end = back(&["rax", "r"]);
        let whole = "\"pcode.store\"(%rsi, %w) : (i64, i128) -> ()\n".to_owned() + &end;
        kept(&loaded_at_once().replace(&end, &whole), &x86());
        // The half starts at the fourth byte.
        let four = "%four = \"pcode.const\"() <{value = 4 : i64}> : () -> i64\n";
        let inside = four.to_owned() + &loaded_at_once().replace("%w, %eight", "%w, %four");
        kept(&inside, &x86());
    }

    /// How many bytes are read of each value named, in the order they are
    /// made in, by a function that stores the values of `kept`.
    fn read<const N: usize>(body: &str, kept: &[&str], places: [usize; N]) -> [u32; N] {
        let store = |value: &&str| format!("\"pcode.store\"(%rdi, %{value}) : (i64, i64) -> ()\n");
        let stores: String = kept.iter().map(store).collect();
        let function = x86_function(&[body, &stores, &back(&["rax"])].concat());
        let need = demands(&function).unwrap();
        let ops = function.ops_in_order();
        places.map(|place| need[function.result(ops[place]).index()])
    }

    /// Where [`x86_function`] puts these.
    const RSI: usize = 2;
    const XMM0: usize = 5;
    const ZERO: usize = 7;
    const EIGHT: usize = 9;
    /// The first operation after those.
    const FIRST: usize = 11;

    #[test]
    fn what_is_cut_out_of_a_value_is_read_up_to_its_end_if_at_all() {
        assert_eq!(read(&halves("xmm0"), &["x"], [XMM0]), [8]);
        assert_eq!(read(&halves("xmm0"), &["u"], [XMM0]), [16]);
        assert_eq!(read(&halves("xmm0"), &[], [XMM0]), [0]);
        // Where a part starts is always read.
        assert_eq!(read(&halves("xmm0"), &[], [ZERO, EIGHT]), [4, 8]);
        // A part from past the end says nothing.
        let past = "%far = \"pcode.const\"() <{value = 16 : i64}> : () -> i64\n".to_owned()
            + &halves("xmm0").replace("%eight", "%far");
        assert_eq!(read(&past, &["u"], [XMM0]), [16]);
    }

    #[test]
    fn of_two_values_side_by_side_each_is_read_as_far_as_the_whole_is() {
        // Four bytes are read of the sixteen the two make.
        let joined = "%w = \"pcode.piece\"(%rsi, %rdi) : (i64, i64) -> i128\n\
                      %x = \"pcode.subpiece\"(%w, %zero) : (i128, i32) -> i32\n\
                      %y = \"pcode.int_zext\"(%x) : (i32) -> i64\n";
        let low = joined.replace("%rdi", "%half");
        assert_eq!(read(&low, &["y"], [RSI, FIRST - 3]), [0, 4]);
        let twelve = low
            .replace("i32) -> i32", "i32) -> i96")
            .replace("(i32) -> i64", "(i96) -> i64");
        assert_eq!(read(&twelve, &[], [RSI, FIRST - 3]), [0, 0]);
        let whole = "%w = \"pcode.piece\"(%rsi, %half) : (i64, i64) -> i128\n\
                     %y = \"pcode.int_not\"(%rdi) : (i64) -> i64\n\
                     \"pcode.store\"(%y, %w) : (i64, i128) -> ()\n";
        assert_eq!(read(whole, &[], [RSI, FIRST - 3]), [8, 8]);
    }

    #[test]
    fn what_a_branch_goes_by_is_read_as_it_is() {
        let body = "%t = \"pcode.bool\"(%rsi) : (i64) -> i1\n\
                    cf.cond_br %t, ^one, ^two\n^one:\ncf.br ^two\n^two:\n";
        assert_eq!(read(body, &[], [FIRST, RSI]), [1, 8]);
        let body = "%u = \"pcode.subpiece\"(%xmm0, %eight) : (i128, i64) -> i32\n\
                    \"cf.switch\"(%u)[^two, ^one] <{case_operand_segments = array<i32: 0, 0>, \
                    case_values = array<i64: 1>}> : (i32) -> ()\n\
                    ^one:\ncf.br ^two\n^two:\n";
        assert_eq!(read(body, &[], [FIRST, XMM0]), [4, 12]);
    }

    #[test]
    fn what_a_loop_hands_on_is_read_as_far_as_it_is_in_the_next_turn() {
        // It turns on two ways. Four bytes are read of the one value, and of
        // the other, which is the same from the second turn on, all eight.
        let body = "%s = \"pcode.int_not\"(%rdi) : (i64) -> i64\n\
                    cf.br ^loop(%rdi, %s : i64, i64)\n^loop(%a: i64, %b: i64):\n\
                    %x = \"pcode.subpiece\"(%b, %zero) : (i64, i32) -> i32\n\
                    \"pcode.store\"(%rsi, %x) : (i64, i32) -> ()\n\
                    \"pcode.store\"(%rsi, %a) : (i64, i64) -> ()\n\
                    %n = \"pcode.int_add\"(%rsi, %b) : (i64, i64) -> i64\n\
                    %t = \"pcode.bool\"(%rsi) : (i64) -> i1\n\
                    cf.cond_br %t, ^loop(%n, %n : i64, i64), ^more\n^more:\n\
                    %m = \"pcode.int_add\"(%rdi, %b) : (i64, i64) -> i64\n\
                    cf.cond_br %t, ^loop(%m, %m : i64, i64), ^end\n^end:\n";
        assert_eq!(read(body, &[], [FIRST, FIRST + 5, FIRST + 8]), [8, 8, 8]);
    }

    #[test]
    fn a_computation_reads_as_much_of_a_value_as_is_read_of_what_it_makes() {
        // The low four bytes are read of what is made of two wide values.
        let read = |operation: &str| {
            let body = format!(
                "%m = \"pcode.{operation}\"(%xmm0, %xmm1) : (i128, i128) -> i128\n\
                 %x = \"pcode.subpiece\"(%m, %zero) : (i128, i32) -> i32\n\
                 \"pcode.store\"(%rdi, %x) : (i64, i32) -> ()\n{}",
                back(&["rax"])
            );
            let need = demands(&x86_function(&body)).unwrap();
            [need[5], need[6]]
        };
        for operation in [
            "int_add", "int_sub", "int_mult", "int_and", "int_or", "int_xor",
        ] {
            assert_eq!(read(operation), [4, 4], "{operation}");
        }
        // How far a value is shifted is read whole, and so is what is shifted
        // to the right or divided.
        assert_eq!(read("int_left"), [4, 16]);
        assert_eq!(read("int_right"), [16, 16]);
        assert_eq!(read("int_div"), [16, 16]);
    }
}
