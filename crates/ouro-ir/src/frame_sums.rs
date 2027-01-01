//! Sums with an address of the stack frame: what is added to where an object
//! starts, and how far one more of each index moves on in it. [`crate::frame`]
//! asks it before it cuts the frame into objects.

use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;

use crate::Stop;
use crate::conventions::Conventions;
use crate::frame::Entered;
use crate::function::{Def, Function, OpId, Use, ValueId};
use crate::inputs::{inputs_of, sides};
use crate::kinds::Pcode;
use crate::make::Before;
use crate::worklist::Values;
use ouro_core::Opcode::{self, IntAdd, IntMult, IntNegative, IntSExt, IntSub, IntZExt};
use ouro_core::number::{Number, signed};

/// How deep `weights` looks into what an index is worked out from.
const DEPTH: u32 = 12;

/// How many terms a sum is taken apart into. Where each sum is twice the one before,
/// a few lines of code make more of them than there is memory for.
const TERMS: usize = 1000;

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

/// The number a value is known to be, read as one that may be below zero. None
/// for one that 64 bits do not hold: no address goes that far, but a loop may
/// carry one in a wide register.
fn known(function: &Function, value: ValueId) -> Result<Option<i64>, Stop> {
    match function.constant(value) {
        Some(number) => Ok(signed(number, function.size_of(value)?)),
        None => Ok(None),
    }
}

/// The terms a sum is of, and the constants among them. Of a sum with more than
/// [`TERMS`] some are sums themselves.
fn terms_of(function: &Function, value: ValueId) -> Result<(Vec<ValueId>, Vec<i64>), Stop> {
    let (mut terms, mut numbers, mut waiting) = (Vec::new(), Vec::new(), vec![value]);
    while let Some(term) = waiting.pop() {
        let has_room = terms.len() + numbers.len() + waiting.len() < TERMS;
        if let Some(number) = known(function, term)? {
            numbers.push(number);
        } else if let Some(sides) = inputs_of(function, term, IntAdd).filter(|_| has_room) {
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

/// The sums with `value` in them that something else than another sum reads, each
/// after those that it is in.
fn sums_with(function: &Function, value: ValueId) -> Vec<ValueId> {
    let is_sum = |reader: &Use| function[reader.op].kind == IntAdd;
    let (mut found, mut seen) = (Vec::new(), FxHashSet::default());
    let mut waiting = vec![(value, false)];
    while let Some((one, is_found)) = waiting.pop() {
        if is_found {
            found.push(one);
            continue;
        }
        if !seen.insert(one) {
            continue;
        }
        let (sums, others): (Vec<_>, Vec<_>) = function.readers(one).partition(is_sum);
        if one != value && !others.is_empty() {
            waiting.push((one, true));
        }
        let sums = sums.iter().rev().map(|sum| function.result(sum.op));
        waiting.extend(sums.map(|sum| (sum, false)));
    }
    found
}

/// The stack pointer as the function was entered, wherever that is read.
pub(crate) fn pointers(function: &Function, conventions: &Conventions) -> Vec<ValueId> {
    let inputs = function.inputs().into_iter();
    let entries = inputs.filter(|(_, place)| *place == conventions.pointer);
    entries.map(|(op, _)| function.result(op)).collect()
}

/// Add what is constant in a sum with the stack pointer to that first, but for
/// a sum with an address that is used by itself. Whether there was one.
pub(crate) fn gather_constants(
    function: &mut Function,
    conventions: &Conventions,
) -> Result<bool, Stop> {
    let mut changed = false;
    for pointer in pointers(function, conventions) {
        let entered = Entered {
            function,
            conventions,
        };
        for total in sums_to_gather(entered, pointer)? {
            changed |= function.gathered(total, pointer)?;
        }
    }
    Ok(changed)
}

/// The sums with the stack pointer, without those with an address in them that
/// is used by itself.
fn sums_to_gather(entered: Entered<'_>, pointer: ValueId) -> Result<Vec<ValueId>, Stop> {
    let function = entered.function;
    let mut totals = sums_with(function, pointer);
    let mut apart = FxHashSet::default();
    for one in &totals {
        if terms_of(function, *one)?.0 == [pointer] && !entered.keeps(*one) {
            apart.extend(sums_with(function, *one));
        }
    }
    totals.retain(|total| !apart.contains(total));
    Ok(totals)
}

impl Function {
    /// Write a sum with the stack pointer as the other terms, and that pointer and
    /// all the constants together. Whether they were apart.
    fn gathered(&mut self, total: ValueId, pointer: ValueId) -> Result<bool, Stop> {
        let (terms, numbers) = terms_of(self, total)?;
        let is_pointer = |term: &ValueId| *term == pointer;
        let (pointers, others): (Vec<_>, Vec<_>) = terms.into_iter().partition(is_pointer);
        if numbers.len() < 2 || others.is_empty() || pointers.len() != 1 {
            return Ok(false);
        }
        let mut before = before(self, total)?;
        let first = moved_on(&mut before, (pointer, total_of(&numbers)))?;
        let mut others = others.into_iter();
        let last = others.try_fold(first, |sum, term| before.compute(IntAdd, [sum, term]))?;
        let op = before.op;
        self.replace_all_uses_with(total, last);
        forget(self, op)?;
        Ok(true)
    }
}

/// Makes operations where an address is worked out, right before that.
pub(crate) fn before(function: &mut Function, address: ValueId) -> Result<Before<'_>, Stop> {
    let maker = function.maker(address);
    let op = maker.ok_or(Stop::Malformed("a stack address no operation makes"))?;
    Ok(Before { function, op })
}

/// The address `step` bytes on from `base`.
pub(crate) fn moved_on(
    before: &mut Before<'_>,
    (base, step): (ValueId, i64),
) -> Result<ValueId, Stop> {
    let size = before.function.size_of(base)?;
    if size > 8 {
        return Err(Stop::NotRepeated("a stack address wider than 64 bits"));
    }
    // A step below zero is written as its own width writes it.
    let step = before.constant(Number::from(step as u64), size)?;
    before.compute(IntAdd, [base, step])
}

/// Take out a sum that nothing reads any more, and those it was made of.
fn forget(function: &mut Function, op: OpId) -> Result<(), Stop> {
    let mut waiting = vec![op];
    while let Some(op) = waiting.pop() {
        let is_sum = function[op].kind == IntAdd && function.is_in_a_block(op);
        if is_sum && !function.is_read(function.result(op)) {
            let sides = function[op].operands.iter().rev();
            waiting.extend(sides.filter_map(|side| function.maker(*side)));
            function.erase_op(op, true)?;
        }
    }
    Ok(())
}

/// How many bytes one more of each index is that is added to an address, and
/// how far a loop moves on what began as that address.
pub(crate) fn steps_from(function: &Function, value: ValueId) -> Result<Steps, Stop> {
    let mut found = None;
    let mut reached = Values::from(value);
    while let Some(one) = reached.next() {
        for total in sums_with(function, one) {
            found = both(found, function.steps_in(total, one)?);
            reached.add([total]);
        }
        for argument in carried(function, one) {
            found = both(found, strides(function, argument)?);
            reached.add([argument]);
        }
    }
    Ok(found)
}

impl Function {
    /// How many bytes one more of each index is in a sum with an address.
    fn steps_in(&self, total: ValueId, address: ValueId) -> Result<Steps, Stop> {
        let mut weights = self.weights(total, address)?;
        weights.remove(&None);
        let steps = weights.into_values().map(|step| Some((step, step)));
        Ok(steps.fold(None, both))
    }
}

/// The arguments of blocks that `value` is handed on as.
fn carried(function: &Function, value: ValueId) -> Values {
    let mut found = Values::default();
    let readers = function.readers(value);
    found.add(readers.filter_map(|reader| function.handed_on_as(reader)));
    found
}

/// What branches hand on as an argument of a block.
fn handed_as(function: &Function, argument: ValueId) -> Result<Vec<ValueId>, Stop> {
    match function[argument].def {
        Def::Argument { block, index } => function.arriving(block, index),
        Def::Result { .. } => Err(Stop::Malformed("an argument of no block")),
    }
}

/// What is added to an argument of a block where it is handed on as itself.
fn strides(function: &Function, argument: ValueId) -> Result<Steps, Stop> {
    let mut found = None;
    for handed in handed_as(function, argument)? {
        let (terms, numbers) = terms_of(function, handed)?;
        if terms == [argument] && !numbers.is_empty() {
            let step = total_of(&numbers);
            found = both(found, Some((step, step)));
        }
    }
    Ok(found)
}

/// What a pointer was before constants were added to it, or what is handed on
/// as it, when it is an argument of a block. None for any other value.
pub(crate) fn came_from(function: &Function, value: ValueId) -> Result<Option<Vec<ValueId>>, Stop> {
    if function.maker(value).is_none() {
        return handed_as(function, value).map(Some);
    }
    let (terms, _) = terms_of(function, value)?;
    Ok(Some(terms).filter(|terms| terms.len() == 1 && *terms != [value]))
}

/// By how much at the most a loop moves back at a time that begins at an
/// address and only ever moves back from there. It may begin where other
/// addresses come to as well.
pub(crate) fn walked_down(function: &Function, address: ValueId) -> Result<Option<i64>, Stop> {
    let mut reached = Values::default();
    let mut next = Some(address);
    while let Some(one) = next {
        for walk in carried(function, one) {
            match strides(function, walk)? {
                Some((least, most)) if most < 0 => return Ok(Some(least.saturating_neg())),
                Some(_) => {}
                None => reached.add([walk]),
            }
        }
        next = reached.next();
    }
    Ok(None)
}

impl Function {
    /// The address that a reader makes of another one: one further on, or an
    /// argument of a block. None where it does something else with it.
    fn leads_on(&self, reader: Use) -> Option<ValueId> {
        let is_sum = self[reader.op].kind == IntAdd;
        let sum = is_sum.then(|| self.result(reader.op));
        self.handed_on_as(reader).or(sum)
    }

    /// Whether anything makes another address of one.
    pub(crate) fn leads_to_others(&self, address: ValueId) -> bool {
        let mut readers = self.readers(address);
        readers.any(|reader| self.leads_on(reader).is_some())
    }

    /// Whether an address, or one that is worked out from it, is loaded from,
    /// and nothing else is done with any of them.
    pub(crate) fn is_only_read(&self, address: ValueId) -> bool {
        let mut is_read = false;
        let mut reached = Values::default();
        let mut next = Some(address);
        while let Some(one) = next {
            for reader in self.readers(one) {
                match self.leads_on(reader) {
                    Some(another) => reached.add([another]),
                    None if self[reader.op].kind == Pcode::Load => is_read = true,
                    None => return false,
                }
            }
            next = reached.next();
        }
        is_read
    }
}

/// How many bytes a loop fills that moves on from `address` while another
/// number counts down, as x86's `rep stos` does.
pub(crate) fn filled(function: &Function, address: ValueId) -> Result<i64, Stop> {
    let mut most = 0;
    for walk in carried(function, address) {
        let step = strides(function, walk)?.map_or(0, |(_, most)| most.max(0));
        let times = function.times(walk, address)?;
        most = step.saturating_mul(times).max(most);
    }
    Ok(most)
}

impl Function {
    /// How often a loop goes round that `walk`, an argument of its first block, is
    /// in and began at `address`: until an argument beside it that is counted down
    /// is 0.
    fn times(&self, walk: ValueId, address: ValueId) -> Result<i64, Stop> {
        let begun = handed_as(self, walk)?;
        let block = self.home(walk);
        let mut most = 0;
        for count in block.iter().flat_map(|block| &self[*block].args) {
            if strides(self, *count)? != Some((-1, -1)) {
                continue;
            }
            let both = begun.iter().zip(handed_as(self, *count)?);
            for (_, first) in both.filter(|(begun, _)| **begun == address) {
                most = number_of(self, first).max(most);
            }
        }
        Ok(most)
    }
}

/// The number a value is known to be. Nought for one that is not known.
fn number_of(function: &Function, value: ValueId) -> i64 {
    let known = function.constant(value).unwrap_or(Number::ZERO);
    i64::try_from(known).unwrap_or(i64::MAX)
}

/// How many bytes from an address on an object goes at the least that is
/// indexed from it: `line[i + 80]` is past the first 80 of `line`. What
/// `is_known` to be an address by itself says nothing of that.
pub(crate) fn begun(
    function: &Function,
    address: ValueId,
    is_known: impl Fn(ValueId) -> bool,
) -> Result<i64, Stop> {
    let mut totals = sums_with(function, address);
    totals.retain(|total| !is_known(*total));
    let mut found = 0;
    for total in totals {
        let past = function.weights(total, address)?.remove(&None);
        found = past.map_or(0, |past| past.saturating_add(1)).max(found);
    }
    Ok(found)
}

/// Whether what is added to an address says where something of `width` bytes ends
/// and not which one of several it is: it counts single bytes, and no loop does.
pub(crate) fn adds_length(
    function: &Function,
    (sum, address): (ValueId, ValueId),
    width: i64,
) -> Result<bool, Stop> {
    let mut has_length = false;
    for (thing, times) in function.weights(sum, address)? {
        let Some(thing) = thing else { continue };
        let is_argument = function.maker(thing).is_none();
        if times < 0 || (is_argument && strides(function, thing)?.is_some()) {
            return Ok(false);
        }
        has_length |= times % width != 0;
    }
    Ok(has_length)
}

/// Whether nothing but numbers is ever added to a value.
pub(crate) fn is_number(function: &Function, value: ValueId) -> Result<bool, Stop> {
    for sum in sums_with(function, value) {
        if terms_of(function, sum)?.0 != [value] {
            return Ok(false);
        }
    }
    Ok(true)
}

/// Things a value grows with, each with by how much, and with None a number it
/// has besides.
type Weighed = FxHashMap<Option<ValueId>, i64>;

impl Function {
    /// By how much `value` grows with each thing it is worked out from, `base`
    /// left out if there is one: `8 * k + k` by nine with `k`.
    fn weights(&self, value: ValueId, base: impl Into<Option<ValueId>>) -> Result<Weighed, Stop> {
        let mut weights = Weights {
            function: self,
            base: base.into(),
            found: Weighed::default(),
        };
        weights.add((value, 1), DEPTH)?;
        Ok(weights.found)
    }
}

/// What a size is so many times, and how many times: `n` and 8 for `8 * n + 16`.
/// None for one that is less than that, or that other things say as well.
pub(crate) fn times_of(function: &Function, size: ValueId) -> Result<Option<(ValueId, i64)>, Stop> {
    let mut weights = function.weights(size, None)?;
    let is_less = weights.remove(&None).is_some_and(|more| more < 0);
    let mut things = weights.into_iter();
    let only = things.next().filter(|(_, times)| *times > 0 && !is_less);
    let only = only.filter(|_| things.next().is_none());
    Ok(only.and_then(|(thing, times)| Some((thing?, times))))
}

/// What was found so far of what a value grows with.
struct Weights<'f> {
    function: &'f Function,
    base: Option<ValueId>,
    found: Weighed,
}

impl Weights<'_> {
    /// Count a value that counts `times` times itself, by what it is worked
    /// out from. After `depth` steps back it is taken for one thing.
    fn add(&mut self, (value, times): (ValueId, i64), depth: u32) -> Result<(), Stop> {
        if let Some(number) = known(self.function, value)? {
            self.count(None, number.wrapping_mul(times));
        } else if Some(value) != self.base {
            self.add_parts((value, times), depth)?;
        }
        Ok(())
    }

    fn add_parts(&mut self, (value, times): (ValueId, i64), depth: u32) -> Result<(), Stop> {
        let parts = parts_of(self.function, value)?;
        if parts.is_empty() || depth == 0 {
            self.count(Some(value), times);
            return Ok(());
        }
        let mut parts = parts.into_iter();
        parts.try_for_each(|(part, each)| self.add((part, each.wrapping_mul(times)), depth - 1))
    }

    fn count(&mut self, one: Option<ValueId>, step: i64) {
        let sum = self.found.entry(one).or_insert(0);
        *sum = sum.wrapping_add(step);
    }
}

/// What a value is the sum of, each with how many times it counts. Empty for
/// what is no such sum.
fn parts_of(function: &Function, value: ValueId) -> Result<SmallVec<[(ValueId, i64); 2]>, Stop> {
    if let Some((one, times)) = sides(function, value, IntMult)? {
        let times = known(function, times)?;
        return Ok(times.map(|times| (one, times)).into_iter().collect());
    }
    let Some(made) = function.maker(value).map(|maker| &function[maker]) else {
        return Ok(SmallVec::new());
    };
    let counts = made.kind.opcode().map_or(&[][..], counts_of);
    Ok(made
        .operands
        .iter()
        .copied()
        .zip(counts.iter().copied())
        .collect())
}

/// How many times each input counts in what a computation adds up.
const fn counts_of(opcode: Opcode) -> &'static [i64] {
    match opcode {
        IntAdd => &[1, 1],
        IntSub => &[1, -1],
        IntSExt | IntZExt => &[1],
        IntNegative => &[-1],
        _ => &[],
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::Build;
    use crate::testing::{RSP, back, printed, x86, x86_function};

    /// Sums in a row, after what the first is of. In each is the one before, and that
    /// twice if so asked.
    fn in_a_row(count: usize, twice: bool) -> (Function, Vec<ValueId>) {
        let mut build = Build::new(&[64]);
        let entry = build.block(&[0, 0, 0]);
        let [first, x, y] = [0, 1, 2].map(|index| build.argument(entry, index));
        let mut sums = vec![first];
        for place in 0..count {
            let mut add = |one, other| build.op(entry, IntAdd, &[one, other], 0);
            let mut sum = add(sums[place], x);
            if twice {
                let other = add(sums[place], y);
                sum = add(sum, other);
            }
            sums.push(sum);
        }
        build.other(entry, &[sums[count]], &[]);
        (build.done(), sums)
    }

    #[test]
    fn a_sum_is_found_after_those_that_it_is_in() {
        let mut build = Build::new(&[64]);
        let entry = build.block(&[0, 0]);
        let [value, x] = [0, 1].map(|index| build.argument(entry, index));
        let mut add = |one, other| build.op(entry, IntAdd, &[one, other], 0);
        let (read, unread) = (add(value, x), add(value, x));
        let (both, more) = (add(read, unread), add(read, x));
        build.other(entry, &[value, read, both, more], &[]);
        assert_eq!(sums_with(&build.done(), value), [both, more, read]);
    }

    #[test]
    fn however_long_a_sum_is_it_is_followed_and_taken_out() {
        for (count, twice) in [(100_000, false), (64, true)] {
            let (mut function, sums) = in_a_row(count, twice);
            let (first, last) = (sums[0], sums[count]);
            assert_eq!(sums_with(&function, first), [last]);
            assert!(terms_of(&function, last).unwrap().0.len() <= TERMS + 1);

            function.replace_all_uses_with(last, first);
            let maker = function.maker(last).unwrap();
            forget(&mut function, maker).unwrap();
            assert_eq!(function.ops_in_order().len(), 1);
        }
    }

    #[test]
    fn a_sum_that_is_worked_out_from_itself_has_an_end() {
        // Only in code that never runs is there such a circle.
        let (mut function, sums) = in_a_row(3, false);
        let first = function.maker(sums[1]).unwrap();
        function.set_operand(first, 0, sums[3]);
        assert_eq!(sums_with(&function, sums[1]), [sums[3]]);
        assert!(terms_of(&function, sums[3]).unwrap().0.len() <= TERMS + 1);
    }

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
        let steps = function.weights(stored_at(&function), start).unwrap();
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

    #[test]
    fn a_loop_may_carry_what_is_wider_than_an_address() {
        let [one, down, many] = [("one", 1), ("down", -1), ("many", 5)].map(|(a, b)| number(a, b));
        let wide = 1_u128 << 100;
        let body = [one, down, many].concat()
            + &format!("%v = \"pcode.const\"() <{{value = {wide} : i128}}> : () -> i128\n")
            + "%flag = \"pcode.trunc\"(%rdi) : (i64) -> i1\n"
            + "cf.br ^head(%rsp, %many, %v : i64, i64, i128)\n"
            + "^head(%p : i64, %n : i64, %w : i128):\n"
            + &add("next", "p", "one")
            + &add("left", "n", "down")
            + &store("p", "rdi")
            + "cf.cond_br %flag, ^head(%next, %left, %v : i64, i64, i128), ^done\n^done:\n"
            + &back(&["rax"]);
        let function = x86_function(&body);
        assert_eq!(filled(&function, pointer(&function)), Ok(5));
    }
}
