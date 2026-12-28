//! Sums with an address of the stack frame: what is added to where an object
//! starts, and how far one more of each index moves on in it. The parts of
//! `passes/pcode/frame.py` that [`crate::frame`] asks before it cuts the frame into
//! objects.

use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::{SmallVec, smallvec};

use crate::Stop;
use crate::frame::{Addresses, keeps, signed};
use crate::function::{Def, Function, OpId, ValueId};
use crate::kinds::{Kind, Pcode};
use crate::make::{compute, constant_of};
use crate::rules::{at, inputs_of};
use crate::ssa::Conventions;
use ouro_core::Opcode::{IntAdd, IntMult, IntNegative, IntSExt, IntSub, IntZExt};
use ouro_core::number::Number;

/// How deep `weights` looks into what an index is worked out from.
const DEPTH: u32 = 12;

/// The least and the most of the steps an address moves on by, when it moves
/// at all.
pub(crate) type Steps = Option<(i64, i64)>;

/// Two sets of steps taken together.
pub(crate) fn both(a: Steps, b: Steps) -> Steps {
    match (a, b) {
        (Some((low, high)), Some((least, most))) => Some((low.min(least), high.max(most))),
        _ => a.or(b),
    }
}

/// `value` among `values`, once.
fn add_once(values: &mut Vec<ValueId>, value: ValueId) {
    if !values.contains(&value) {
        values.push(value);
    }
}

/// `terms_of`: the terms a sum is of, and the constants among them.
fn terms_of(function: &Function, value: ValueId) -> Result<(Vec<ValueId>, Vec<i64>), Stop> {
    let (mut terms, mut numbers, mut waiting) = (Vec::new(), Vec::new(), vec![value]);
    while let Some(term) = waiting.pop() {
        if let Some(known) = function.constant(term) {
            numbers.push(signed(known, function.size_of(term)?)?);
        } else if let Some(sides) = inputs_of(function, term, IntAdd) {
            waiting.extend(sides.iter().rev());
        } else {
            terms.push(term);
        }
    }
    Ok((terms, numbers))
}

/// What constants add up to. A sum of addresses goes round as the machine's does.
fn total_of(numbers: &[i64]) -> i64 {
    numbers.iter().copied().fold(0, i64::wrapping_add)
}

/// `_sums_with`: the sums `value` is a term of that something else than
/// another sum reads, put into `found`.
fn sums_with(function: &Function, value: ValueId, found: &mut Vec<ValueId>) {
    let mut sums = Vec::new();
    let mut by_itself = false;
    for reader in function.readers(value) {
        if function[reader.op].kind == IntAdd {
            add_once(&mut sums, function.result(reader.op));
        } else {
            by_itself = true;
        }
    }
    for total in sums {
        sums_with(function, total, found);
    }
    if by_itself {
        add_once(found, value);
    }
}

/// `gather_constants`: add what is constant in a sum with the stack pointer
/// to that first, but for a sum with an address that is used by itself.
/// Whether there was one.
pub(crate) fn gather_constants(
    function: &mut Function,
    conventions: &Conventions,
) -> Result<bool, Stop> {
    let mut entries = Vec::new();
    for block in function.blocks_in_order() {
        for op in function.ops_of(block) {
            let entry = Pcode::Input {
                varnode: conventions.pointer,
            };
            if function[op].kind == entry {
                entries.push(function.result(op));
            }
        }
    }
    let mut changed = false;
    for entry in entries {
        let mut totals = Vec::new();
        sums_with(function, entry, &mut totals);
        let mut apart = Vec::new();
        for one in totals.iter().copied().filter(|one| *one != entry) {
            if terms_of(function, one)?.0 == [entry] && !keeps(function, one, conventions) {
                sums_with(function, one, &mut apart);
            }
        }
        let apart: FxHashSet<ValueId> = apart.into_iter().collect();
        for total in totals {
            changed |= !apart.contains(&total) && gathered(function, total, entry)?;
        }
    }
    Ok(changed)
}

/// `_gathered`: write a sum with the stack pointer at `entry` as the other
/// terms, and that pointer and all the constants together. Whether they were
/// apart.
fn gathered(function: &mut Function, total: ValueId, entry: ValueId) -> Result<bool, Stop> {
    let (terms, numbers) = terms_of(function, total)?;
    let entries = terms.iter().filter(|term| **term == entry).count();
    if numbers.len() < 2 || terms.len() < 2 || entries != 1 {
        return Ok(false);
    }
    let owner = function
        .maker(total)
        .ok_or(Stop::Malformed("a sum no operation makes"))?;
    let size = function.size_of(total)?;
    // A step below zero is written as its own width writes it.
    let step = Number::from(total_of(&numbers) as u64);
    if size > 8 {
        return Err(Stop::NotRepeated("a stack address wider than 64 bits"));
    }
    let step = constant_of(function, step, size)?;
    let inputs = [entry, function.result(step)];
    let mut last = compute(function, IntAdd, &inputs, u64::from(size))?;
    let mut made = vec![step, last];
    for term in terms.into_iter().filter(|term| *term != entry) {
        let inputs = [function.result(last), term];
        last = compute(function, IntAdd, &inputs, u64::from(size))?;
        made.push(last);
    }
    function.insert_all_before(&made, owner)?;
    function.replace_all_uses_with(total, function.result(last));
    forget(function, owner)?;
    Ok(true)
}

/// `_forget`: take out a sum that nothing reads any more, and those it was
/// made of.
fn forget(function: &mut Function, op: OpId) -> Result<(), Stop> {
    if function[op].kind != IntAdd
        || !function.is_in_a_block(op)
        || function.is_read(function.result(op))
    {
        return Ok(());
    }
    let sides = function[op].operands.clone();
    function.erase_op(op, true)?;
    for side in sides {
        if let Some(maker) = function.maker(side) {
            forget(function, maker)?;
        }
    }
    Ok(())
}

/// `steps_from`: how many bytes one more of each index is that is added to an
/// address, and how far a loop moves on what began as that address.
pub(crate) fn steps_from(function: &Function, value: ValueId) -> Result<Steps, Stop> {
    let mut found = None;
    let mut reached = vec![value];
    let mut next = 0;
    while let Some(one) = reached.get(next).copied() {
        next += 1;
        let mut totals = Vec::new();
        sums_with(function, one, &mut totals);
        totals.retain(|total| *total != one);
        for total in &totals {
            for (index, step) in weights(function, *total, one, DEPTH)? {
                found = both(found, index.map(|_| (step, step)));
            }
        }
        for argument in carried(function, one)? {
            found = both(found, strides(function, argument)?);
            add_once(&mut reached, argument);
        }
        for total in totals {
            add_once(&mut reached, total);
        }
    }
    Ok(found)
}

/// `_carried`: the arguments of blocks that `value` is handed on as.
fn carried(function: &Function, value: ValueId) -> Result<Vec<ValueId>, Stop> {
    let mut found = Vec::new();
    for reader in function.readers(value) {
        let Some(block) = function[reader.op].block else {
            continue;
        };
        if function[reader.op].successors.is_empty() {
            continue;
        }
        for edge in function.successor_edges(block) {
            let arguments = &function[function.successor(edge)?].args;
            for (argument, handed) in arguments.iter().zip(function.edge_operands(edge)?) {
                if handed == value {
                    add_once(&mut found, *argument);
                }
            }
        }
    }
    Ok(found)
}

/// `_strides`: what is added to an argument of a block where it is handed on
/// as itself.
fn strides(function: &Function, argument: ValueId) -> Result<Steps, Stop> {
    let Def::Argument { block, index } = function[argument].def else {
        return Err(Stop::Malformed("an argument of no block"));
    };
    let mut found = None;
    for edge in function.predecessors(block)? {
        let handed = at(&function.edge_operands(edge)?, index as usize)?;
        let (terms, numbers) = terms_of(function, handed)?;
        if terms == [argument] && !numbers.is_empty() {
            let step = total_of(&numbers);
            found = both(found, Some((step, step)));
        }
    }
    Ok(found)
}

/// `walked_from`: where in the frame a pointer began that a loop moves on by
/// constants. None when it may have begun in more than one place, or outside
/// the frame.
pub(crate) fn walked_from(
    function: &Function,
    value: ValueId,
    addresses: &Addresses,
) -> Result<Option<i64>, Stop> {
    let mut began = Vec::new();
    let mut reached = vec![value];
    let mut next = 0;
    while let Some(one) = reached.get(next).copied() {
        next += 1;
        if let Some(offset) = addresses.offset(one) {
            began.push(offset);
            continue;
        }
        let Some(from) = came_from(function, one)? else {
            return Ok(None);
        };
        for new in from {
            add_once(&mut reached, new);
        }
    }
    let first = began.first().copied();
    Ok(first.filter(|first| began.iter().all(|other| other == first)))
}

/// What a pointer was before constants were added to it, or what is handed on
/// as it, when it is an argument of a block. None for any other value.
fn came_from(function: &Function, value: ValueId) -> Result<Option<Vec<ValueId>>, Stop> {
    let Def::Argument { block, index } = function[value].def else {
        let (terms, _) = terms_of(function, value)?;
        return Ok(Some(terms).filter(|terms| terms.len() == 1 && *terms != [value]));
    };
    let edges = function.predecessors(block)?.into_iter();
    let handed = edges.map(|edge| at(&function.edge_operands(edge)?, index as usize));
    handed.collect::<Result<_, _>>().map(Some)
}

/// `is_walked_down`: whether a loop begins at an address and only ever moves
/// back from there.
pub(crate) fn is_walked_down(function: &Function, address: ValueId) -> Result<bool, Stop> {
    for walk in carried(function, address)? {
        if strides(function, walk)?.is_some_and(|(_, most)| most < 0) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// `filled`: how many bytes a loop fills that moves on from `address` while
/// another number counts down, as x86's `rep stos` does.
pub(crate) fn filled(function: &Function, address: ValueId) -> Result<i64, Stop> {
    let mut most = 0;
    for walk in carried(function, address)? {
        most = run(function, walk, address)?.max(most);
    }
    Ok(most)
}

/// `_run`: how far `walk`, an argument of a block, moves on from `address`
/// until an argument beside it that is counted down is 0.
fn run(function: &Function, walk: ValueId, address: ValueId) -> Result<i64, Stop> {
    let Def::Argument { block, index } = function[walk].def else {
        return Err(Stop::Malformed("an argument of no block"));
    };
    let step = strides(function, walk)?.map_or(0, |(_, most)| most.max(0));
    let mut times = 0;
    for (count, argument) in function[block].args.iter().enumerate() {
        if strides(function, *argument)? != Some((-1, -1)) {
            continue;
        }
        for edge in function.predecessors(block)? {
            let handed = function.edge_operands(edge)?;
            if at(&handed, index as usize)? == address {
                let begun = function
                    .constant(at(&handed, count)?)
                    .unwrap_or(Number::ZERO);
                times = times.max(i64::try_from(begun).unwrap_or(i64::MAX));
            }
        }
    }
    Ok(step.saturating_mul(times))
}

/// `begun`: how many bytes from an address on an object goes at the least
/// that is indexed from it: `line[i + 80]` is past the first 80 of `line`.
pub(crate) fn begun(function: &Function, address: ValueId) -> Result<i64, Stop> {
    let mut totals = Vec::new();
    sums_with(function, address, &mut totals);
    let mut found = 0;
    for total in totals.into_iter().filter(|total| *total != address) {
        let past = weights(function, total, address, DEPTH)?.remove(&None);
        found = past.map_or(0, |past| past.saturating_add(1)).max(found);
    }
    Ok(found)
}

/// `weights`: by how much `value` grows with each thing it is worked out
/// from, `base` left out: `8 * k + k` by nine with `k`. The number it has
/// besides is that of None.
fn weights(
    function: &Function,
    value: ValueId,
    base: ValueId,
    depth: u32,
) -> Result<FxHashMap<Option<ValueId>, i64>, Stop> {
    let mut found = FxHashMap::default();
    if let Some(known) = function.constant(value) {
        found.insert(None, signed(known, function.size_of(value)?)?);
        return Ok(found);
    }
    if value == base {
        return Ok(found);
    }
    let parts = parts_of(function, value)?;
    if parts.is_empty() || depth == 0 {
        found.insert(Some(value), 1);
        return Ok(found);
    }
    for (part, times) in parts {
        for (one, step) in weights(function, part, base, depth - 1)? {
            let sum = found.entry(one).or_insert(0);
            *sum = sum.wrapping_add(step.wrapping_mul(times));
        }
    }
    Ok(found)
}

/// What a value is the sum of, each with how many times it counts. Empty for
/// what is no such sum.
fn parts_of(function: &Function, value: ValueId) -> Result<SmallVec<[(ValueId, i64); 2]>, Stop> {
    let Some(maker) = function.maker(value) else {
        return Ok(smallvec![]);
    };
    let made = &function[maker];
    let first = || at(&made.operands, 0);
    Ok(match made.kind {
        Kind::Compute(IntAdd) => smallvec![(first()?, 1), (at(&made.operands, 1)?, 1)],
        Kind::Compute(IntSub) => smallvec![(first()?, 1), (at(&made.operands, 1)?, -1)],
        Kind::Compute(IntSExt | IntZExt) => smallvec![(first()?, 1)],
        Kind::Compute(IntNegative) => smallvec![(first()?, -1)],
        Kind::Compute(IntMult) => match function.constant(at(&made.operands, 1)?) {
            Some(known) => smallvec![(first()?, signed(known, function.size_of(value)?)?)],
            None => smallvec![],
        },
        _ => smallvec![],
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{RSP, back, printed, x86, x86_function};

    fn number(name: &str, value: i64) -> String {
        format!("%{name} = \"pcode.const\"() <{{value = {value} : i64}}> : () -> i64\n")
    }

    fn add(name: &str, a: &str, b: &str) -> String {
        format!("%{name} = \"pcode.int_add\"(%{a}, %{b}) : (i64, i64) -> i64\n")
    }

    fn store(address: &str, value: &str) -> String {
        format!("\"pcode.store\"(%{address}, %{value}) : (i64, i64) -> ()\n")
    }

    /// `at`: a row of nine bytes, by its index, of a table that starts at
    /// `base`, and `last` bytes on from there.
    fn table(first: i64, last: i64) -> String {
        [
            number("down", first),
            number("back", last),
            add("base", "rsp", "down"),
            "%times = \"pcode.int_mult\"(%rsi, %eight) : (i64, i64) -> i64\n".into(),
            add("n", "times", "rsi"),
            add("row", "base", "n"),
            add("at", "row", "back"),
        ]
        .concat()
    }

    /// The stack pointer as the function was entered.
    fn pointer(function: &Function) -> ValueId {
        let input = Pcode::Input { varnode: RSP };
        let mut ops = function
            .blocks_in_order()
            .flat_map(|it| function.ops_of(it));
        let made = ops.find(|op| function[*op].kind == input).unwrap();
        function.result(made)
    }

    /// The address the last store of a function is to.
    fn stored_at(function: &Function) -> ValueId {
        let ops = function
            .blocks_in_order()
            .flat_map(|it| function.ops_of(it));
        let store = ops.filter(|op| function[*op].kind == Pcode::Store).last();
        function[store.unwrap()].operands[0]
    }

    /// What is added to the stack pointer first in the address of a table's
    /// row, once the constants in it are gathered.
    fn first_step(first: i64, last: i64) -> (Function, ValueId, Number) {
        let body = table(first, last) + &store("at", "rdi") + &back(&["rax"]);
        let mut function = x86_function(&body);
        assert_eq!(gather_constants(&mut function, &x86()), Ok(true));
        let mut start = stored_at(&function);
        // The terms are added one by one, the pointer and its constant first.
        for _ in 0..2 {
            start = inputs_of(&function, start, IntAdd).unwrap()[0];
        }
        let sides = inputs_of(&function, start, IntAdd).unwrap();
        assert_eq!(sides[0], pointer(&function));
        let step = function.constant(sides[1]).unwrap();
        (function, start, step)
    }

    #[test]
    fn what_is_constant_in_an_address_is_added_to_the_stack_pointer() {
        let (function, start, step) = first_step(-16, -104);
        assert_eq!(step, Number::from(-120_i64 as u64));
        // One more of the index is nine bytes, however that was worked out.
        let steps = weights(&function, stored_at(&function), start, DEPTH).unwrap();
        assert_eq!(steps.values().copied().collect::<Vec<_>>(), [9]);
    }

    #[test]
    fn a_sum_goes_round_as_an_address_does() {
        let (.., step) = first_step(i64::MIN, -8);
        assert_eq!(step, Number::from(i64::MAX as u64 - 7));
        let product = number("large", i64::MAX)
            + "%n = \"pcode.int_mult\"(%rsi, %large) : (i64, i64) -> i64\n"
            + "%m = \"pcode.int_mult\"(%n, %large) : (i64, i64) -> i64\n"
            + &add("at", "rsp", "m")
            + &store("at", "rdi")
            + &back(&["rax"]);
        let function = x86_function(&product);
        // The largest number twice over is one: it is one below nothing.
        assert_eq!(steps_from(&function, pointer(&function)), Ok(Some((1, 1))));
    }

    #[test]
    fn a_sum_with_an_address_that_is_used_by_itself_stays() {
        let gathers = |body: String| {
            let mut function = x86_function(&(table(-16, -104) + &body + &back(&["rax"])));
            let before = printed(&function);
            let changed = gather_constants(&mut function, &x86()).unwrap();
            assert_eq!(changed, printed(&function) != before);
            changed
        };
        assert!(!gathers(store("rdi", "base") + &store("at", "rdi")));
        // What the caller left in a register is kept where the frame's own
        // pointer points.
        assert!(gathers(store("base", "rdi") + &store("at", "rdi")));
    }

    #[test]
    fn a_loop_moves_an_address_on() {
        let body = number("nine", 9)
            + "%flag = \"pcode.trunc\"(%rdi) : (i64) -> i1\n"
            + "cf.br ^head(%rsp : i64)\n^head(%p : i64):\n"
            + &add("next", "p", "nine")
            + &store("p", "rdi")
            + "cf.cond_br %flag, ^head(%next : i64), ^done\n^done:\n"
            + &back(&["rax"]);
        let function = x86_function(&body);
        let steps = steps_from(&function, pointer(&function));
        assert_eq!(steps, Ok(Some((9, 9))));
    }
}
