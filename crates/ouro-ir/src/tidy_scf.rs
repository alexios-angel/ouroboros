//! The clearing away of the bookkeeping that lifting to structured control
//! flow leaves: `tidy` of `passes/pcode/tidy_scf.py`.
//!
//! The lifting gives every way out of a loop or a branch a number and a
//! flag, and hands back a value from every arm even where one arm has none
//! to give. Most of that is never read, and goes here.

use smallvec::SmallVec;

use crate::function::ValueId;
use crate::function::{BlockId, Function, NewOp, OpId, Operands, RegionId, TypeId, Use};
use crate::kinds::{Kind, Pcode, Scf, Upstream};
use crate::nested::{Flag, arith_flag, delete_dead, walk};
use crate::{Host, Stop};

/// How many times `tidy` goes over a function at the most.
const ROUNDS: usize = 32;

/// `tidy`: go over the function until a round changes nothing.
pub(crate) fn tidy(function: &mut Function, host: &mut dyn Host) -> Result<(), Stop> {
    for _ in 0..ROUNDS {
        let mut changed = false;
        // Innermost first, so that an outer operation sees its inner ones
        // tidied. An operation that went meanwhile is in no block.
        for op in walk(function, RegionId::TOP, false).into_iter().rev() {
            if !function.is_in_a_block(op) {
                continue;
            }
            changed |= match function[op].kind {
                Kind::Scf(Scf::If | Scf::IndexSwitch { .. }) => tidy_branch(function, op)?,
                Kind::Scf(Scf::While) => {
                    tidy_while(function, op)? || forward_loop_values(function, host, op)?
                }
                _ => false,
            };
        }
        changed |= delete_dead(function)?;
        if !changed {
            break;
        }
    }
    Ok(())
}

/// `_yield`: the `scf.yield` a region ends in.
fn yield_of(function: &Function, region: RegionId) -> Result<OpId, Stop> {
    function[region]
        .last_block
        .and_then(|block| function[block].last_op)
        .filter(|last| function[*last].kind == Scf::Yield)
        .ok_or(Stop::NotRepeated("a region that does not end in a yield"))
}

/// The value a branch or a loop's test goes by: its first operand.
fn decides(function: &Function, op: OpId) -> Result<ValueId, Stop> {
    function.operand_of(op, 0)
}

/// The two blocks of a loop: `before_region.blocks.first` and
/// `after_region.blocks.first`, which the Python takes to be there.
fn loop_blocks(function: &Function, op: OpId) -> Result<(BlockId, BlockId), Stop> {
    let missing = Stop::NotRepeated("a loop without its two blocks");
    let [before, after] = function[op].regions[..] else {
        return Err(missing);
    };
    match (function[before].first_block, function[after].first_block) {
        (Some(before), Some(after)) => Ok((before, after)),
        _ => Err(missing),
    }
}

/// `_is_poison`.
fn is_poison(function: &Function, value: ValueId) -> bool {
    function
        .maker(value)
        .is_some_and(|maker| function[maker].kind == Upstream::Poison)
}

/// `_only_yields`: whether a region is one block that only ends.
fn only_yields(function: &Function, region: RegionId) -> bool {
    function[region].first_block.is_some_and(|block| {
        function[block].next.is_none() && function[block].first_op == function[block].last_op
    })
}

/// `_replace`: put `new` where `old` is. Result `keep[position]` of `old` is
/// result `position` of `new` from now on, and nothing reads the others.
fn replace(function: &mut Function, old: OpId, new: OpId, keep: &[usize]) -> Result<(), Stop> {
    function.insert_before(new, old)?;
    let old_results: Vec<ValueId> = function.results(old).collect();
    let new_results: Vec<ValueId> = function.results(new).collect();
    for (index, by) in keep.iter().zip(new_results) {
        function.replace_all_uses_with(old_results[*index], by);
    }
    function.erase_op(old, true)
}

/// `keep_results`: rebuild a branch so that it hands back only the results
/// numbered in `keep`.
fn keep_results(function: &mut Function, op: OpId, keep: &[usize]) -> Result<OpId, Stop> {
    let results: Vec<ValueId> = function.results(op).collect();
    let kinds: Vec<TypeId> = keep
        .iter()
        .map(|index| function[results[*index]].ty)
        .collect();
    let regions = function.detach_regions(op);
    for region in &regions {
        let old = yield_of(function, *region)?;
        let mut kept = Operands::new();
        for index in keep {
            kept.push(function.operand_of(old, *index)?);
        }
        let forward = function.create(NewOp::reading(Scf::Yield, &kept));
        function.insert_before(forward, old)?;
        function.erase_op(old, true)?;
    }
    let kind = function[op].kind.clone();
    if kind == Scf::If && regions.len() != 2 {
        return Err(Stop::NotRepeated("an `scf.if` without its two regions"));
    }
    let reads = [decides(function, op)?];
    let made = function.create(
        NewOp::reading(kind, &reads)
            .making(&kinds)
            .holding(&regions),
    );
    replace(function, op, made, keep)?;
    Ok(made)
}

/// `tidy_branch`: have what reads a result read the one value every arm
/// gives for it, drop the results nothing reads, and drop a branch that is
/// left with nothing in it. True if something changed.
fn tidy_branch(function: &mut Function, op: OpId) -> Result<bool, Stop> {
    let mut changed = false;
    let regions = function[op].regions.clone();
    let mut yields: SmallVec<[OpId; 4]> = SmallVec::new();
    for region in &regions {
        yields.push(yield_of(function, *region)?);
    }
    let results: Vec<ValueId> = function.results(op).collect();
    for (index, result) in results.iter().enumerate() {
        if !function.is_read(*result) {
            continue;
        }
        let mut given: SmallVec<[ValueId; 4]> = SmallVec::new();
        for forward in &yields {
            given.push(function.operand_of(*forward, index)?);
        }
        // The values the arms give that are no poison, each once.
        let mut real: SmallVec<[ValueId; 4]> = SmallVec::new();
        for value in &given {
            if !is_poison(function, *value) && !real.contains(value) {
                real.push(*value);
            }
        }
        match real[..] {
            // One value from every arm that has one, and it can be read from
            // here.
            [only] if !function.is_made_within(only, op) => {
                function.replace_all_uses_with(*result, only);
                changed = true;
            }
            [] => {
                let first = *given
                    .first()
                    .ok_or(Stop::NotRepeated("a branch without an arm"))?;
                function.replace_all_uses_with(*result, first);
                changed = true;
            }
            _ => {}
        }
    }
    if function[op].kind == Scf::If {
        changed |= flags(function, op, &yields)?;
    }
    let keep: Vec<usize> = (0..results.len())
        .filter(|index| function.is_read(results[*index]))
        .collect();
    let mut left = op;
    if keep.len() < results.len() {
        left = keep_results(function, op, &keep)?;
        changed = true;
    }
    let held = &function[left];
    if held.results == 0
        && held
            .regions
            .iter()
            .all(|inner| only_yields(function, *inner))
    {
        if !function.is_in_a_block(left) {
            return Err(Stop::NotRepeated("a branch in no block is tidied"));
        }
        function.erase_op(left, true)?;
        changed = true;
    }
    Ok(changed)
}

/// `_flags`: a flag that is one in one arm and zero in the other is the
/// condition itself, or its opposite. What reads the flag cut down to one
/// bit reads that instead.
fn flags(function: &mut Function, op: OpId, yields: &[OpId]) -> Result<bool, Stop> {
    let [then_yield, else_yield] = yields[..] else {
        return Err(Stop::NotRepeated("an `scf.if` without its two regions"));
    };
    let mut changed = false;
    let results: Vec<ValueId> = function.results(op).collect();
    for (index, result) in results.iter().enumerate() {
        let then = arith_flag(function, function.operand_of(then_yield, index)?);
        let otherwise = arith_flag(function, function.operand_of(else_yield, index)?);
        let inverted = match (then, otherwise) {
            (Some(Flag::One), Some(Flag::Zero)) => false,
            (Some(Flag::Zero), Some(Flag::One)) => true,
            _ => continue,
        };
        let readers: SmallVec<[Use; 8]> = function.readers(*result).collect();
        for reader in readers {
            let user = reader.op;
            let cut = function.result(user);
            if function[user].kind != Upstream::TruncI
                || function.widths[function[cut].ty.index()] != 1
            {
                continue;
            }
            if !function.is_in_a_block(op) {
                return Err(Stop::NotRepeated("a branch in no block is tidied"));
            }
            let condition = decides(function, op)?;
            let mut flag = condition;
            if inverted {
                let truth = function.make_true();
                let reads = [condition, function.result(truth)];
                let inverse = function.make(Upstream::XOrI, &reads, function[condition].ty);
                function.insert_all_before(&[truth, inverse], op)?;
                flag = function.result(inverse);
            }
            function.replace_all_uses_with(cut, flag);
            changed = true;
        }
    }
    Ok(changed)
}

/// `tidy_while`: drop the values a loop carries round that nothing reads.
/// True if one went.
fn tidy_while(function: &mut Function, op: OpId) -> Result<bool, Stop> {
    let (before, after) = loop_blocks(function, op)?;
    let condition = function[before]
        .last_op
        .filter(|last| function[*last].kind == Scf::Condition)
        .ok_or(Stop::NotRepeated("a loop whose test does not end in one"))?;
    let forward = function[after]
        .last_op
        .filter(|last| function[*last].kind == Scf::Yield)
        .ok_or(Stop::NotRepeated(
            "a loop whose body does not end in a yield",
        ))?;
    let count = function[op].operands.len();
    decides(function, condition)?;
    let passed: Operands = function[condition].operands[1..].into();
    let carried = function[before].args.clone();
    let returned = function[after].args.clone();
    let results: Vec<ValueId> = function.results(op).collect();

    // Dropping a result must not move what the remaining results are tied
    // to, so only the carried values and results at the same position go
    // together.
    if results.len() != count || passed.len() != count {
        return Ok(false);
    }
    if function[forward].operands.len() != count {
        return Ok(false);
    }
    if carried.len() != count || returned.len() != count {
        return Err(Stop::NotRepeated(
            "a loop whose blocks take other than it carries",
        ));
    }
    // Two places handed the same value each turn, one of them never read
    // inside the loop: its result is the other's.
    for index in 0..count {
        for other in 0..index {
            if passed[index] == passed[other]
                && !function.is_read(carried[index])
                && !function.is_read(returned[index])
                && function.is_read(results[index])
            {
                function.replace_all_uses_with(results[index], results[other]);
            }
        }
    }
    let dead = |index: usize| {
        if function.is_read(results[index]) {
            return false;
        }
        if !function.is_read(returned[index]) && !function.is_read(carried[index]) {
            return true;
        }
        // The value goes round only to be handed round again, in its own
        // place: handed on in another place, it is what that place reads.
        let in_place =
            |reader: Use, by: OpId, at: usize| reader.op == by && reader.index as usize == at;
        function
            .readers(returned[index])
            .all(|reader| in_place(reader, forward, index))
            && function
                .readers(carried[index])
                .all(|reader| in_place(reader, condition, index + 1))
    };
    // A value handed round from one carried place to another keeps both
    // alive.
    let goes_alone = |index: usize| {
        !function.is_read(returned[index]) || function[forward].operands[index] == returned[index]
    };
    let drop: Vec<usize> = (0..count)
        .filter(|index| dead(*index) && goes_alone(*index))
        .collect();
    if drop.is_empty() {
        return Ok(false);
    }
    let keep: Vec<usize> = (0..count).filter(|index| !drop.contains(index)).collect();
    if !function.is_in_a_block(op) {
        return Err(Stop::NotRepeated("a loop in no block is tidied"));
    }

    let mut closes: Operands = SmallVec::from_slice(&[decides(function, condition)?]);
    closes.extend(keep.iter().map(|index| passed[*index]));
    let closing = function.create(NewOp::reading(Scf::Condition, &closes));
    function.insert_before(closing, condition)?;
    function.erase_op(condition, true)?;
    let handed: Operands = keep
        .iter()
        .map(|index| function[forward].operands[*index])
        .collect();
    let yielding = function.create(NewOp::reading(Scf::Yield, &handed));
    function.insert_before(yielding, forward)?;
    function.erase_op(forward, true)?;
    for index in drop.iter().rev() {
        function.erase_arg(function[before].args[*index], true)?;
        function.erase_arg(function[after].args[*index], true)?;
    }
    let regions = function.detach_regions(op);
    let arguments: Operands = keep
        .iter()
        .map(|index| function[op].operands[*index])
        .collect();
    let kinds: Vec<TypeId> = keep
        .iter()
        .map(|index| function[results[*index]].ty)
        .collect();
    let made = function.create(
        NewOp::reading(Scf::While, &arguments)
            .making(&kinds)
            .holding(&regions),
    );
    replace(function, op, made, &keep)?;
    Ok(true)
}

/// `owner.clone()`, for a `pcode.const`: a constant of the same number.
///
/// One of the Python's own tree may carry more than its number, which a copy
/// made here cannot. The Python is asked, and a constant that does is a stop.
fn copy_of_constant(
    function: &mut Function,
    host: &mut dyn Host,
    constant: OpId,
) -> Result<OpId, Stop> {
    let theirs = function.asks && constant.index() < function.written.ops;
    if theirs && host.extras(constant.0)? != 0 {
        return Err(Stop::NotRepeated(
            "a constant that carries more than its number is copied",
        ));
    }
    let ty = function[function.result(constant)].ty;
    // The Python makes a constant of whole bytes.
    if function.widths[ty.index()] <= 0 || function.widths[ty.index()] % 8 != 0 {
        return Err(Stop::NotRepeated("a constant of no whole bytes is copied"));
    }
    let (kind, at) = (function[constant].kind.clone(), function[constant].at);
    Ok(function.create(NewOp::reading(kind, &[]).making(&[ty]).from(at)))
}

/// The `pcode.const` that makes a value, when one does.
fn constant_that_makes(function: &Function, value: ValueId) -> Option<OpId> {
    let maker = function.maker(value)?;
    matches!(function[maker].kind, Kind::Pcode(Pcode::Const { .. })).then_some(maker)
}

/// `forward_loop_values`: let the work of a loop, and what follows it, read
/// directly what the test only hands on: a value from outside the loop, or a
/// constant. True if something changed.
fn forward_loop_values(
    function: &mut Function,
    host: &mut dyn Host,
    op: OpId,
) -> Result<bool, Stop> {
    let (before, after) = loop_blocks(function, op)?;
    let closing = function[before]
        .last_op
        .filter(|last| function[*last].kind == Scf::Condition);
    let Some(closing) = closing else {
        return Ok(false);
    };
    let mut changed = false;
    let handed_on: Operands = function[closing].operands.iter().skip(1).copied().collect();
    let missing = Stop::NotRepeated("a loop hands on more than it gives back");
    for (index, handed) in handed_on.into_iter().enumerate() {
        let argument = *function[after].args.get(index).ok_or(missing.clone())?;
        let result = function.results(op).nth(index).ok_or(missing.clone())?;
        let targets: SmallVec<[ValueId; 2]> = [argument, result]
            .into_iter()
            .filter(|target| function.is_read(*target))
            .collect();
        if targets.is_empty() {
            continue;
        }
        if let Some(constant) = constant_that_makes(function, handed) {
            for target in targets {
                let copy = copy_of_constant(function, host, constant)?;
                if target == result {
                    function.insert_after(copy, op)?;
                } else {
                    let first = function[after]
                        .first_op
                        .ok_or(Stop::NotRepeated("a loop whose body is empty"))?;
                    function.insert_before(copy, first)?;
                }
                function.replace_all_uses_with(target, function.result(copy));
            }
            changed = true;
        } else if !function.is_made_within(handed, op) {
            for target in targets {
                function.replace_all_uses_with(target, handed);
            }
            changed = true;
        }
    }
    Ok(changed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, OTHER, text};
    use crate::nested::testing::{add, number, plain, region, structured, value};
    use crate::testing::Arithmetic;
    use ouro_core::Opcode::{self, IntAdd};

    const WORD: TypeId = TypeId(0);
    const BIT: TypeId = TypeId(1);

    /// A function of one block that takes a number, with a flag made of it.
    fn begun() -> (Function, BlockId, ValueId, ValueId) {
        let mut build = Build::new(&[32, 1]);
        let entry = build.block(&[0]);
        let given = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[given], 1);
        (build.done(), entry, given, flag)
    }

    /// An `scf.if` on `flag` at the end of `block`, each arm of which yields
    /// what `arms` says of it.
    fn branch(
        function: &mut Function,
        block: BlockId,
        flag: ValueId,
        makes: &[TypeId],
        mut arms: impl FnMut(&mut Function, BlockId, bool) -> Vec<ValueId>,
    ) -> OpId {
        let mut regions = Vec::new();
        for then in [true, false] {
            let (arm, inside) = region(function, &[]);
            let yielded = arms(function, inside, then);
            add(function, inside, Scf::Yield, &yielded, &[], &[]);
            regions.push(arm);
        }
        add(function, block, Scf::If, &[flag], makes, &regions)
    }

    /// What `tidy` leaves of a function that is ended here.
    fn tidied(mut function: Function, entry: BlockId) -> Vec<String> {
        add(&mut function, entry, OTHER, &[], &[], &[]);
        tidy(&mut function, &mut Arithmetic).unwrap();
        text(&function)
    }

    #[test]
    fn the_one_value_every_arm_gives_is_read_directly() {
        let (mut function, entry, given, flag) = begun();
        let poison = value(&mut function, entry, Upstream::Poison, &[], WORD);
        let held = branch(&mut function, entry, flag, &[WORD, WORD], |_, _, then| {
            // The first result is the number given, whichever arm ran. The
            // second is that number in one arm and nothing in the other.
            vec![given, if then { given } else { poison }]
        });
        let results: Vec<ValueId> = function.results(held).collect();
        add(&mut function, entry, Pcode::Store, &results, &[], &[]);
        assert_eq!(tidied(function, entry), ["^0(v0): store(v0, v0); other0()"]);
    }

    #[test]
    fn a_value_made_in_an_arm_stays_a_result() {
        let (mut function, entry, given, flag) = begun();
        let held = branch(
            &mut function,
            entry,
            flag,
            &[WORD, WORD],
            |function, inside, _| {
                let sum = value(function, inside, IntAdd, &[given, given], WORD);
                vec![sum, given]
            },
        );
        let results: Vec<ValueId> = function.results(held).collect();
        add(&mut function, entry, Pcode::Store, &results, &[], &[]);
        // The second result is the number given and goes. The first is a sum
        // of either arm, and stays the one result of a branch made anew.
        assert_eq!(
            tidied(function, entry),
            ["^0(v0): v1 = bool(v0); \
              v6 = scf.if(v1) { ^1(): v2 = INT_ADD(v0, v0); scf.yield(v2) } \
              { ^2(): v3 = INT_ADD(v0, v0); scf.yield(v3) }; store(v6, v0); other0()"]
        );
    }

    #[test]
    fn a_flag_of_one_and_zero_is_the_condition() {
        for inverted in [false, true] {
            let (mut function, entry, given, flag) = begun();
            let one = number(&mut function, entry, structured, 1, WORD);
            let zero = number(&mut function, entry, structured, 0, WORD);
            let held = branch(
                &mut function,
                entry,
                flag,
                &[WORD],
                |function, inside, then| {
                    add(function, inside, Pcode::Store, &[given, given], &[], &[]);
                    vec![if then == inverted { zero } else { one }]
                },
            );
            let result = function.result(held);
            let cut = value(&mut function, entry, Upstream::TruncI, &[result], BIT);
            add(&mut function, entry, Pcode::Store, &[given, cut], &[], &[]);
            let arms = "scf.if(v1) { ^1(): store(v0, v0); scf.yield() } \
                        { ^2(): store(v0, v0); scf.yield() }";
            let expected = if inverted {
                // The opposite of the condition is made before the branch.
                format!(
                    "^0(v0): v1 = bool(v0); v6 = arith.constant 1; v7 = arith.xori(v1, v6); \
                     {arms}; store(v0, v7); other0()"
                )
            } else {
                format!("^0(v0): v1 = bool(v0); {arms}; store(v0, v1); other0()")
            };
            assert_eq!(tidied(function, entry), [expected]);
        }
    }

    /// A loop at the end of `block` that carries `initial` round. Its test
    /// ends in a condition on `flag` that hands on what `passes` says of the
    /// values it takes, and its body hands back what it takes.
    fn carrying(
        function: &mut Function,
        block: BlockId,
        flag: ValueId,
        initial: &[ValueId],
        passes: impl FnOnce(&mut Function, BlockId, &[ValueId]) -> Vec<ValueId>,
    ) -> OpId {
        let kinds: Vec<TypeId> = initial.iter().map(|value| function[*value].ty).collect();
        let (test, before) = region(function, &kinds);
        let taken = function[before].args.clone();
        let mut closes = vec![flag];
        closes.extend(passes(function, before, &taken));
        add(function, before, Scf::Condition, &closes, &[], &[]);
        let (body, after) = region(function, &kinds);
        let back = function[after].args.clone();
        add(function, after, Scf::Yield, &back, &[], &[]);
        add(function, block, Scf::While, initial, &kinds, &[test, body])
    }

    #[test]
    fn a_value_that_only_goes_round_is_dropped() {
        let (mut function, entry, given, flag) = begun();
        let sum = value(&mut function, entry, IntAdd, &[given, given], WORD);
        // The first place is stored in the test, so it stays. The second only
        // goes round, and nothing reads what the loop gives back for it.
        let held = carrying(
            &mut function,
            entry,
            flag,
            &[given, sum],
            |function, before, taken| {
                add(
                    function,
                    before,
                    Pcode::Store,
                    &[taken[0], taken[0]],
                    &[],
                    &[],
                );
                taken.to_vec()
            },
        );
        assert_eq!(function[held].results, 2);
        assert_eq!(
            tidied(function, entry),
            ["^0(v0): v1 = bool(v0); \
              v9 = scf.while(v0) { ^1(v3): store(v3, v3); scf.condition(v1, v3) } \
              { ^2(v5): scf.yield(v5) }; other0()"]
        );
    }

    #[test]
    fn what_a_test_only_hands_on_is_read_directly() {
        let (mut function, entry, given, flag) = begun();
        let five = number(&mut function, entry, plain, 5, WORD);
        // The test hands on a constant and a value from outside the loop,
        // whatever it was given. The body stores both, and so does what
        // follows the loop.
        let held = carrying(&mut function, entry, flag, &[given, given], |_, _, _| {
            vec![five, given]
        });
        let after = function.only_block(function[held].regions[1]).unwrap();
        let back = function[after].args.clone();
        let ending = function[after].last_op.unwrap();
        let stored = function.create(NewOp::reading(Pcode::Store, &back));
        function.insert_before(stored, ending).unwrap();
        let results: Vec<ValueId> = function.results(held).collect();
        add(&mut function, entry, Pcode::Store, &results, &[], &[]);
        // Each reader of the constant gets a copy of its own. With nothing
        // read of what the loop carries, it carries nothing.
        assert_eq!(
            tidied(function, entry),
            ["^0(v0): v1 = bool(v0); \
              scf.while() { ^1(): scf.condition(v1) } \
              { ^2(): v9 = const 5; store(v9, v0); scf.yield() }; \
              v10 = const 5; store(v10, v0); other0()"]
        );
    }

    /// A loop that hands `five` on, and a store of what it hands on.
    fn stored_after_a_loop(
        function: &mut Function,
        entry: BlockId,
        [given, flag, five]: [ValueId; 3],
    ) {
        let held = carrying(function, entry, flag, &[given], |_, _, _| vec![five]);
        let reads = [given, function.result(held)];
        add(function, entry, Pcode::Store, &reads, &[], &[]);
        add(function, entry, OTHER, &[], &[], &[]);
    }

    #[test]
    fn a_constant_that_carries_more_is_not_copied() {
        struct Carrying;
        impl Host for Carrying {
            fn evaluate(
                &mut self,
                _: Opcode,
                _: &[crate::Number],
                _: &[u32],
                _: u32,
            ) -> Result<Option<crate::Number>, Stop> {
                Ok(None)
            }

            fn extras(&mut self, _: u32) -> Result<u32, Stop> {
                Ok(1)
            }
        }
        let mut build = Build::new(&[32, 1]);
        let entry = build.block(&[0]);
        let given = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[given], 1);
        let five = build.constant(entry, 5, 0);
        let mut function = build.done();
        function.asks = true;
        stored_after_a_loop(&mut function, entry, [given, flag, five]);
        assert!(tidy(&mut function, &mut Carrying).is_err());
        // One that was made here carries nothing, and nobody is asked.
        let (mut function, entry, given, flag) = begun();
        function.asks = true;
        let five = number(&mut function, entry, plain, 5, WORD);
        stored_after_a_loop(&mut function, entry, [given, flag, five]);
        assert_eq!(tidy(&mut function, &mut Carrying), Ok(()));
    }

    #[test]
    fn a_branch_left_with_nothing_goes() {
        let (mut function, entry, _, flag) = begun();
        branch(&mut function, entry, flag, &[], |_, _, _| Vec::new());
        assert_eq!(tidied(function, entry), ["^0(v0): other0()"]);
    }

    #[test]
    fn a_switch_keeps_its_cases_when_it_is_made_anew() {
        let (mut function, entry, given, _) = begun();
        let index_type = function.index_type();
        let index = value(
            &mut function,
            entry,
            Upstream::IndexCast,
            &[given],
            index_type,
        );
        let mut regions = Vec::new();
        for _ in 0..2 {
            let (arm, inside) = region(&mut function, &[]);
            let sum = value(&mut function, inside, IntAdd, &[given, given], WORD);
            add(&mut function, inside, Pcode::Store, &[given, sum], &[], &[]);
            add(&mut function, inside, Scf::Yield, &[sum, sum], &[], &[]);
            regions.push(arm);
        }
        let held = add(
            &mut function,
            entry,
            Scf::IndexSwitch { cases: vec![7] },
            &[index],
            &[WORD, WORD],
            &regions,
        );
        let first = function.result(held);
        add(
            &mut function,
            entry,
            Pcode::Store,
            &[given, first],
            &[],
            &[],
        );
        let left = tidied(function, entry);
        assert!(left[0].contains("= scf.index_switch[7](v2)"), "{left:?}");
        assert!(left[0].contains("scf.yield(v3) }"), "{left:?}");
    }
}
