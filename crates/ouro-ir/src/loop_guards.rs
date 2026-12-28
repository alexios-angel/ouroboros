//! Each lifted loop turned back into a `while` whose body is the guarded
//! part: `recover_loop_guards` of `passes/graph/loop_guards.py`.
//!
//! Lifting writes a loop as a do-while: the test runs an `scf.if` that yields
//! one or zero, and the loop goes round again while that flag, cut down to
//! one bit, is set. Here the flag is replaced by the `scf.if`'s own
//! condition. Then the patterns move the guarded part into the loop's second
//! region, and drop the values nothing reads any more.
//!
//! | Module     | Repeats                                                |
//! |------------|--------------------------------------------------------|
//! | here       | `_recover`, `safe_while_inputs`, `_retyped`            |
//! | `rewriter` | `_Rewriter`: the operations to look at again, in order |
//! | `patterns` | the seven patterns, in the order they are tried        |

mod patterns;
mod rewriter;

use smallvec::SmallVec;

use crate::Stop;
use crate::function::{BlockId, Def, Function, NewOp, OpId, Operands, RegionId, TypeId, ValueId};
use crate::kinds::{Scf, Upstream};
use crate::nested::{Flag, arith_flag, walk};
use rewriter::Rewriter;

/// Which region of an `scf.if` is run when its condition holds, and which
/// when it does not.
const THEN: usize = 0;
const ELSE: usize = 1;

/// What is said where two lists the Python goes over side by side are not
/// of one length, which it takes them to be.
const UNEVEN: Stop = Stop::NotRepeated("a loop hands over other than is taken");

/// The parts of a loop that the steps here ask for.
#[derive(Clone, Copy)]
struct Parts {
    /// Its first region, which says whether to go round again.
    test: RegionId,
    /// The one block of that region.
    before: BlockId,
    /// The one block of its second region, which is run before each further
    /// round.
    after: BlockId,
    /// `_condition`: the `scf.condition` its first region ends in.
    condition: OpId,
}

impl Parts {
    /// The parts of a loop, each of whose regions is one block. The Python
    /// fails for any other loop, and for one whose test does not end in an
    /// `scf.condition`.
    fn of(function: &Function, op: OpId) -> Result<Self, Stop> {
        let [test, body] = function[op].regions[..] else {
            return Err(Stop::NotRepeated("a loop without its two regions"));
        };
        let before = function.only_block(test)?;
        let after = function.only_block(body)?;
        let condition = function[before]
            .last_op
            .filter(|last| function[*last].kind == Scf::Condition)
            // What the loop goes by is the first value it reads.
            .filter(|last| !function[*last].operands.is_empty())
            .ok_or(Stop::NotRepeated(
                "a loop whose test does not end in a condition",
            ))?;
        Ok(Self {
            test,
            before,
            after,
            condition,
        })
    }
}

/// `condition.condition`: the value a loop's test goes by.
fn goes_by(function: &Function, condition: OpId) -> ValueId {
    function[condition].operands[0]
}

/// `condition.args`: the values a loop's test hands on, to the body and to
/// what follows the loop.
fn handed_on(function: &Function, condition: OpId) -> Operands {
    function[condition].operands[1..].into()
}

/// `_then_yield` and `_else_yield`: the operation an arm of an `scf.if` ends
/// in.
fn arm_end(function: &Function, branch: OpId, arm: usize) -> Result<OpId, Stop> {
    let region = function[branch].regions.get(arm);
    let region = region.ok_or(Stop::NotRepeated("an `scf.if` without its two regions"))?;
    let block = function.only_block(*region)?;
    function[block]
        .last_op
        .ok_or(Stop::NotRepeated("an arm of an `scf.if` that is empty"))
}

/// `_erase`: take an operation out of the block it is in. Nothing may read
/// it any more.
fn erase(function: &mut Function, op: OpId) -> Result<(), Stop> {
    if !function.is_in_a_block(op) {
        return Err(Stop::NotRepeated("an operation in no block is erased"));
    }
    function.erase_op(op, true)
}

/// `_retyped`: a loop that gives values of these types, put before `op`,
/// which gives up its two blocks to it.
fn retyped(function: &mut Function, op: OpId, result_types: &[TypeId]) -> Result<OpId, Stop> {
    let parts = Parts::of(function, op)?;
    function.detach_block(parts.before);
    function.detach_block(parts.after);
    let regions = [function.new_region(), function.new_region()];
    function.add_block(regions[0], parts.before);
    function.add_block(regions[1], parts.after);
    let reads = function[op].operands.clone();
    let made = function.create(
        NewOp::reading(Scf::While, &reads)
            .making(result_types)
            .holding(&regions),
    );
    function.insert_before(made, op)?;
    Ok(made)
}

/// `_escaping_capture`: the pattern that moves the guarded part puts what
/// that part yields straight into the body. A value made in the test cannot
/// be read there. So this gives what the `scf.if` yields for the value the
/// test hands on at `index`, when that is made in the test and the body
/// reads it.
fn escaping_capture(
    function: &Function,
    parts: Parts,
    branch: OpId,
    value: ValueId,
    index: usize,
) -> Result<Option<ValueId>, Stop> {
    let Def::Result { index: which, .. } = function[value].def else {
        return Err(Stop::NotRepeated("an argument is taken for a result"));
    };
    let yielded = function.operand_of(arm_end(function, branch, THEN)?, which as usize)?;
    let taken = function[parts.after].args.get(index).ok_or(UNEVEN)?;
    let escapes = function.is_read(*taken) && function.made_in(yielded) == Some(parts.test);
    Ok(escapes.then_some(yielded))
}

/// `safe_while_inputs`: whether the patterns are sound on this loop. The one
/// that moves the guarded part loses the second of two readings of one
/// result of an `scf.if`, and lets values of the test escape.
fn safe_while_inputs(function: &Function, op: OpId) -> Result<bool, Stop> {
    let parts = Parts::of(function, op)?;
    let mut forwarded: SmallVec<[ValueId; 8]> = SmallVec::new();
    for (index, value) in handed_on(function, parts.condition).into_iter().enumerate() {
        let made_by_branch = |maker: &OpId| function[*maker].kind == Scf::If;
        let Some(branch) = function.maker(value).filter(made_by_branch) else {
            continue;
        };
        if forwarded.contains(&value)
            || escaping_capture(function, parts, branch, value, index)?.is_some()
        {
            return Ok(false);
        }
        forwarded.push(value);
    }
    Ok(true)
}

/// `_forward_header_captures`: hand each value of the test that would escape
/// to the body as an argument of its own, so that the pattern that moves the
/// guarded part finds nothing in the body that reads the old one. Gives the
/// loop as it then is: `op`, or the one made in its place.
fn forward_header_captures(function: &mut Function, op: OpId, branch: OpId) -> Result<OpId, Stop> {
    let parts = Parts::of(function, op)?;
    let mut forwarded: SmallVec<[ValueId; 8]> = SmallVec::new();
    let mut captures: SmallVec<[(usize, ValueId); 4]> = SmallVec::new();
    for (index, value) in handed_on(function, parts.condition).into_iter().enumerate() {
        let maker = function.maker(value);
        if maker != Some(branch) {
            // A result of another `scf.if` is left as it is, and so is the loop.
            if maker.is_some_and(|maker| function[maker].kind == Scf::If) {
                return Ok(op);
            }
            continue;
        }
        if forwarded.contains(&value) {
            return Ok(op);
        }
        forwarded.push(value);
        if let Some(yielded) = escaping_capture(function, parts, branch, value, index)? {
            captures.push((index, yielded));
        }
    }
    if captures.is_empty() {
        return Ok(op);
    }
    let mut kinds: Vec<TypeId> = function.results(op).map(|old| function[old].ty).collect();
    kinds.extend(captures.iter().map(|(_, value)| function[*value].ty));
    // The blocks and the condition are the new loop's from here on.
    let made = retyped(function, op, &kinds)?;
    for (index, value) in captures {
        let argument = function.add_arg(parts.after, function[value].ty);
        let mut reads = function[parts.condition].operands.clone();
        reads.push(value);
        function.set_operands(parts.condition, &reads);
        let old = function[parts.after].args[index];
        function.replace_all_uses_with(old, argument);
    }
    let old: Vec<ValueId> = function.results(op).collect();
    for (old, new) in old.into_iter().zip(function.results(made)) {
        function.replace_all_uses_with(old, new);
    }
    erase(function, op)?;
    Ok(made)
}

/// `_is_flag`: whether what an arm of an `scf.if` yields at `index` is the
/// number `expected`, made by an `arith.constant`.
fn is_flag(function: &Function, end: OpId, index: u32, expected: Flag) -> Result<bool, Stop> {
    let yielded = function.operand_of(end, index as usize)?;
    Ok(arith_flag(function, yielded) == Some(expected))
}

/// `_recover`: have a loop go by the condition of the `scf.if` its test ends
/// with, where it goes by the flag that `scf.if` yields. True if it does now.
fn recover(function: &mut Function, op: OpId) -> Result<bool, Stop> {
    let condition = Parts::of(function, op)?.condition;
    let cut = goes_by(function, condition);
    // The loop goes by a number cut down to one bit...
    let is_truncation = |maker: &OpId| function[*maker].kind == Upstream::TruncI;
    let Some(truncate) = function.maker(cut).filter(is_truncation) else {
        return Ok(false);
    };
    if function.widths[function[cut].ty.index()] != 1 {
        return Ok(false);
    }
    // ...which is a result of an `scf.if`...
    let flag = function.operand_of(truncate, 0)?;
    let Def::Result {
        op: branch,
        index: which,
    } = function[flag].def
    else {
        return Ok(false);
    };
    if function[branch].kind != Scf::If {
        return Ok(false);
    }
    // ...and the three come one after the other, with nothing reading them
    // but each other.
    if !function.has_one_reader(cut) || function[truncate].next != Some(condition) {
        return Ok(false);
    }
    let other_arm = function[branch].regions.get(ELSE);
    let has_other_arm = other_arm.is_some_and(|arm| function[*arm].first_block.is_some());
    if function[branch].next != Some(truncate) || !has_other_arm {
        return Ok(false);
    }
    let mut readers = function
        .results(branch)
        .flat_map(|result| function.readers(result));
    if !readers.all(|reader| reader.op == truncate || reader.op == condition) {
        return Ok(false);
    }
    // The flag is one where the condition holds and zero where it does not.
    if !is_flag(function, arm_end(function, branch, THEN)?, which, Flag::One)?
        || !is_flag(
            function,
            arm_end(function, branch, ELSE)?,
            which,
            Flag::Zero,
        )?
    {
        return Ok(false);
    }
    let forwarded = forward_header_captures(function, op, branch)?;
    if !safe_while_inputs(function, forwarded)? {
        return Ok(false);
    }
    let decides = function.operand_of(branch, 0)?;
    function.replace_all_uses_with(cut, decides);
    erase(function, truncate)?;
    Ok(true)
}

/// `recover_loop_guards`: rewrite the loops of a lifted function. True if
/// one changed.
pub(crate) fn recover_loop_guards(function: &mut Function) -> Result<bool, Stop> {
    let mut loops = walk(function, RegionId::TOP, true);
    loops.retain(|op| function[*op].kind == Scf::While);
    let mut recovered = false;
    // Every loop is tried, whatever came of the ones before it.
    for op in loops {
        recovered |= recover(function, op)?;
    }
    if recovered {
        Rewriter::new(function).run()?;
    }
    Ok(recovered)
}

/// What the tests of the loops' guards build their functions with.
#[cfg(test)]
mod testing {
    use crate::function::testing::{Build, OTHER};
    use crate::function::{BlockId, Function, OpId, TypeId, ValueId};
    use crate::kinds::{Pcode, Scf, Upstream};
    use crate::nested::testing::{add, number, region, structured, value};

    pub(super) const WORD: TypeId = TypeId(0);
    pub(super) const BIT: TypeId = TypeId(1);

    /// A function of one block that takes a number, with a flag made of it.
    pub(super) fn begun() -> (Function, BlockId, ValueId, ValueId) {
        let mut build = Build::new(&[32, 1]);
        let entry = build.block(&[0]);
        let given = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[given], 1);
        (build.done(), entry, given, flag)
    }

    /// The end of a function's one block.
    pub(super) fn ended(function: &mut Function, entry: BlockId) {
        add(function, entry, OTHER, &[], &[], &[]);
    }

    /// A loop at the end of `block` that carries `initial` round, with what
    /// `test` and `body` put into its two blocks. `test` gives what the test
    /// goes by and what it hands on, and `body` what it hands back.
    pub(super) fn looping(
        function: &mut Function,
        block: BlockId,
        initial: &[ValueId],
        test: impl FnOnce(&mut Function, BlockId) -> (ValueId, Vec<ValueId>),
        body: impl FnOnce(&mut Function, BlockId) -> Vec<ValueId>,
    ) -> OpId {
        let kinds: Vec<TypeId> = initial.iter().map(|value| function[*value].ty).collect();
        let (first, before) = region(function, &kinds);
        let (by, handed) = test(function, before);
        let gives: Vec<TypeId> = handed.iter().map(|value| function[*value].ty).collect();
        let reads: Vec<ValueId> = [&[by][..], &handed[..]].concat();
        add(function, before, Scf::Condition, &reads, &[], &[]);
        let (second, after) = region(function, &gives);
        let back = body(function, after);
        add(function, after, Scf::Yield, &back, &[], &[]);
        add(
            function,
            block,
            Scf::While,
            initial,
            &gives,
            &[first, second],
        )
    }

    /// What the lifting leaves at the end of a loop's test: an `scf.if` on
    /// `decides` whose first arm stores `stored` and yields one, and whose
    /// other arm yields zero; and that flag cut down to one bit, which is
    /// given. Each arm also yields what `also` says of it.
    pub(super) fn guard(
        function: &mut Function,
        block: BlockId,
        decides: ValueId,
        stored: ValueId,
        mut also: impl FnMut(&mut Function, BlockId, bool) -> Vec<ValueId>,
    ) -> (OpId, ValueId) {
        let one = number(function, block, structured, 1, WORD);
        let zero = number(function, block, structured, 0, WORD);
        let mut regions = Vec::new();
        let mut makes = vec![WORD];
        for then in [true, false] {
            let (arm, inside) = region(function, &[]);
            if then {
                add(function, inside, Pcode::Store, &[stored, stored], &[], &[]);
            }
            let mut yielded = vec![if then { one } else { zero }];
            yielded.extend(also(function, inside, then));
            makes.truncate(1);
            makes.extend(yielded[1..].iter().map(|value| function[*value].ty));
            add(function, inside, Scf::Yield, &yielded, &[], &[]);
            regions.push(arm);
        }
        let branch = add(function, block, Scf::If, &[decides], &makes, &regions);
        let flag = function.result(branch);
        (
            branch,
            value(function, block, Upstream::TruncI, &[flag], BIT),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::testing::{WORD, begun, ended, guard, looping};
    use super::*;
    use crate::function::testing::text;
    use crate::kinds::{Kind, Pcode};
    use crate::nested::testing::{add, number, structured, value};
    use ouro_core::Opcode::IntAdd;

    /// A loop as the lifting leaves one: its test stores what it takes while
    /// a flag is set, and the body hands back what it is handed.
    fn lifted() -> (Function, OpId) {
        let (mut function, entry, given, flag) = begun();
        let held = looping(
            &mut function,
            entry,
            &[given],
            |function, before| {
                let taken = function[before].args[0];
                let (_, cut) = guard(function, before, flag, taken, |_, _, _| Vec::new());
                (cut, vec![taken])
            },
            |function, after| function[after].args.clone(),
        );
        ended(&mut function, entry);
        (function, held)
    }

    #[test]
    fn a_loop_goes_by_the_condition_of_its_guard() {
        let (mut function, held) = lifted();
        assert_eq!(recover(&mut function, held), Ok(true));
        // The cut is gone, and the test goes by the flag the `scf.if` goes by.
        assert_eq!(
            text(&function),
            ["^0(v0): v1 = bool(v0); \
              v8 = scf.while(v0) { ^1(v2): v3 = arith.constant 1; v4 = arith.constant 0; \
              v5 = scf.if(v1) { ^2(): store(v2, v2); scf.yield(v3) } { ^3(): scf.yield(v4) }; \
              scf.condition(v1, v2) } { ^4(v7): scf.yield(v7) }; other0()"]
        );
    }

    #[test]
    fn the_guarded_part_becomes_the_body() {
        let (mut function, _) = lifted();
        assert_eq!(recover_loop_guards(&mut function), Ok(true));
        // The store is in the body now. What it stores only ever went round,
        // so it is what the loop was given, and nothing is handed over.
        assert_eq!(
            text(&function),
            [
                "^0(v0): v1 = bool(v0); scf.while() { ^1(): scf.condition(v1) } \
              { ^4(): store(v0, v0); scf.yield() }; other0()"
            ]
        );
    }

    #[test]
    fn a_loop_that_goes_by_no_guard_is_left() {
        // The test goes by the flag itself.
        let (mut function, entry, given, flag) = begun();
        looping(
            &mut function,
            entry,
            &[given],
            |function, before| (flag, function[before].args.clone()),
            |function, after| function[after].args.clone(),
        );
        ended(&mut function, entry);
        let before = text(&function);
        assert_eq!(recover_loop_guards(&mut function), Ok(false));
        assert_eq!(text(&function), before);
    }

    /// What `recover` says of a lifted loop that `spoil` changed first, and
    /// whether it left the function as it was.
    fn spoiled(spoil: impl FnOnce(&mut Function, OpId)) -> (Result<bool, Stop>, bool) {
        let (mut function, held) = lifted();
        spoil(&mut function, held);
        let before = text(&function);
        let said = recover(&mut function, held);
        (said, text(&function) == before)
    }

    /// The `scf.if`, the cut and the condition a lifted loop's test ends in.
    fn ending(function: &Function, held: OpId) -> (OpId, OpId, OpId) {
        let condition = Parts::of(function, held).unwrap().condition;
        let truncate = function[condition].prev.unwrap();
        (function[truncate].prev.unwrap(), truncate, condition)
    }

    #[test]
    fn a_guard_that_is_read_elsewhere_is_left() {
        // Something between the cut and the condition.
        let between = spoiled(|function, held| {
            let (_, _, condition) = ending(function, held);
            let sum = function.make(IntAdd, &[ValueId(0), ValueId(0)], WORD);
            function.insert_before(sum, condition).unwrap();
        });
        assert_eq!(between, (Ok(false), true));
        // Something between the `scf.if` and the cut.
        let before_the_cut = spoiled(|function, held| {
            let (_, truncate, _) = ending(function, held);
            let sum = function.make(IntAdd, &[ValueId(0), ValueId(0)], WORD);
            function.insert_before(sum, truncate).unwrap();
        });
        assert_eq!(before_the_cut, (Ok(false), true));
        // A second reader of the cut.
        let read_twice = spoiled(|function, held| {
            let (_, truncate, condition) = ending(function, held);
            let cut = function.result(truncate);
            let mut reads = function[condition].operands.clone();
            reads.push(cut);
            function.set_operands(condition, &reads);
        });
        assert_eq!(read_twice.0, Ok(false));
        // A reader of the flag that is neither the cut nor the condition.
        let flag_read = spoiled(|function, held| {
            let (branch, _, _) = ending(function, held);
            let flag = function.result(branch);
            let entry = function[held].block.unwrap();
            let stored = function.create(NewOp::reading(Pcode::Store, &[flag, flag]));
            function.add_last(entry, stored);
        });
        assert_eq!(flag_read.0, Ok(false));
    }

    #[test]
    fn a_flag_that_is_not_one_and_zero_is_left() {
        for (arm, becomes) in [(THEN, 0), (THEN, 2), (ELSE, 1)] {
            let said = spoiled(|function, held| {
                let (branch, _, _) = ending(function, held);
                let end = arm_end(function, branch, arm).unwrap();
                let maker = function.maker(function[end].operands[0]).unwrap();
                let was = &mut function[maker].kind;
                assert!(matches!(was, Kind::Upstream(Upstream::Constant { .. })));
                *was = structured(crate::Number::from(becomes));
            });
            assert_eq!(said.0, Ok(false), "{arm} {becomes}");
        }
    }

    /// A lifted loop whose guard also yields a value made in the test, which
    /// the test hands on and the body stores.
    fn escaping() -> (Function, OpId) {
        let (mut function, entry, given, flag) = begun();
        let held = looping(
            &mut function,
            entry,
            &[given],
            |function, before| {
                let taken = function[before].args[0];
                let sum = value(function, before, IntAdd, &[taken, taken], WORD);
                let (branch, cut) = guard(function, before, flag, taken, |_, _, _| vec![sum]);
                let yielded = function.results(branch).nth(1).unwrap();
                (cut, vec![yielded])
            },
            |function, after| {
                let handed = function[after].args[0];
                add(function, after, Pcode::Store, &[handed, handed], &[], &[]);
                vec![handed]
            },
        );
        ended(&mut function, entry);
        (function, held)
    }

    #[test]
    fn a_value_of_the_test_that_the_body_reads_is_handed_to_it() {
        let (mut function, held) = escaping();
        // The body reads what the `scf.if` yields, which is made in the test.
        assert_eq!(safe_while_inputs(&function, held), Ok(false));
        let (branch, _, _) = ending(&function, held);
        let made = forward_header_captures(&mut function, held, branch).unwrap();
        assert_ne!(made, held);
        assert!(!function.is_in_a_block(held));
        // The loop gives one value more, the test hands the sum on, and the
        // body reads it as an argument of its own.
        assert_eq!(function[made].results, 2);
        let parts = Parts::of(&function, made).unwrap();
        assert_eq!(function[parts.after].args.len(), 2);
        assert_eq!(handed_on(&function, parts.condition).len(), 2);
        let first = function[parts.after].args[0];
        assert!(!function.is_read(first));
        assert_eq!(safe_while_inputs(&function, made), Ok(true));
    }

    #[test]
    fn one_result_of_a_guard_handed_on_twice_is_not_sound() {
        let (mut function, entry, given, flag) = begun();
        let zero = number(&mut function, entry, structured, 0, WORD);
        let held = looping(
            &mut function,
            entry,
            &[given, given],
            |function, before| {
                let taken = function[before].args[0];
                let (branch, cut) = guard(function, before, flag, taken, |_, _, _| vec![zero]);
                let yielded = function.results(branch).nth(1).unwrap();
                (cut, vec![yielded, yielded])
            },
            |function, after| function[after].args.clone(),
        );
        ended(&mut function, entry);
        assert_eq!(safe_while_inputs(&function, held), Ok(false));
        let before = text(&function);
        assert_eq!(recover_loop_guards(&mut function), Ok(false));
        assert_eq!(text(&function), before);
    }

    #[test]
    fn a_loop_made_anew_keeps_its_blocks() {
        let (mut function, held) = lifted();
        let old = Parts::of(&function, held).unwrap();
        let made = retyped(&mut function, held, &[WORD, WORD]).unwrap();
        let new = Parts::of(&function, made).unwrap();
        assert_eq!((new.before, new.after), (old.before, old.after));
        assert_eq!(new.condition, old.condition);
        assert_ne!(new.test, old.test);
        assert_eq!(function[made].results, 2);
        assert_eq!(function[made].next, Some(held));
        // The old loop holds two regions with nothing in them.
        assert!(Parts::of(&function, held).is_err());
        assert_eq!(function[held].regions.len(), 2);
    }
}
