//! Each lifted loop turned back into a `while` whose body is the guarded
//! part.
//!
//! Lifting writes a loop as a do-while: the test runs an `scf.if` that yields
//! one or zero, and the loop goes round again while that flag, cut down to
//! one bit, is set. Here the flag is replaced by the `scf.if`'s own
//! condition. Then the patterns move the guarded part into the loop's second
//! region, and drop the values nothing reads any more.
//!
//! | Module     | What is in it                                          |
//! |------------|--------------------------------------------------------|
//! | here       | the condition, and whether the patterns may be used    |
//! | `rewriter` | the operations to look at again, in order              |
//! | `patterns` | the seven patterns, in the order they are tried        |
//!
//! The patterns are MLIR's for `scf.while`, from
//! mlir/lib/Dialect/SCF/IR/SCF.cpp and
//! mlir/lib/Interfaces/ControlFlowInterfaces.cpp. The rest came here by way
//! of ctcompile (compile-time-browser), from `recoverLoopGuards` of its
//! lib/CTJS/Lowering/LiftToSCF.cpp.

mod patterns;
mod rewriter;

use crate::Stop;
use crate::function::{BlockId, Def, Function, NewOp, OpId, RegionId, TypeId, ValueId};
use crate::kinds::{Scf, Upstream};
use crate::nested::{Flag, arith_flag, walk};
use rewriter::Rewriter;

/// Which region of an `scf.if` is run when its condition holds, and which
/// when it does not.
const THEN: usize = 0;
const ELSE: usize = 1;

/// What is said of a loop that hands on other than is taken.
const UNEVEN: Stop = Stop::NotRepeated("a loop hands over other than is taken");

/// A loop, and the parts of it that the steps here ask for.
#[derive(Clone, Copy)]
struct Parts {
    /// The loop itself.
    op: OpId,
    /// Its first region, which says whether to go round again.
    test: RegionId,
    /// The one block of that region.
    before: BlockId,
    /// The one block of its second region, which is run before each further
    /// round.
    after: BlockId,
    /// The `scf.condition` its first region ends in.
    condition: OpId,
}

impl Parts {
    /// The parts of a loop. Each of its regions is one block, and its test
    /// ends in an `scf.condition`.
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
            op,
            test,
            before,
            after,
            condition,
        })
    }

    /// The value the test goes by.
    fn goes_by(self, function: &Function) -> ValueId {
        function[self.condition].operands[0]
    }

    /// The values the test hands on, to the body and to what follows the
    /// loop.
    fn handed_on(self, function: &Function) -> &[ValueId] {
        &function[self.condition].operands[1..]
    }

    /// A loop that gives values of these types, put before this one, which
    /// gives up its two blocks to it.
    fn retyped(self, function: &mut Function, result_types: &[TypeId]) -> Result<OpId, Stop> {
        function.detach_block(self.before);
        function.detach_block(self.after);
        let regions = [function.new_region(), function.new_region()];
        function.add_block(regions[0], self.before);
        function.add_block(regions[1], self.after);
        let reads = function[self.op].operands.clone();
        let made = function.create(
            NewOp::reading(Scf::While, &reads)
                .making(result_types)
                .holding(&regions),
        );
        function.insert_before(made, self.op)?;
        Ok(made)
    }

    /// The pattern that moves the guarded part puts what that part yields
    /// straight into the body. A value made in the test cannot be read there. So
    /// this gives what an `scf.if` yields for the value the test hands on at
    /// `index`, when that is made in the test and the body reads it.
    fn escaping(self, function: &Function, index: usize) -> Result<Option<ValueId>, Stop> {
        let Some(outcome) = Outcome::of(function, self.handed_on(function)[index]) else {
            return Ok(None);
        };
        let yielded = outcome.yielded_by(function, THEN)?;
        let taken = function[self.after].args.get(index).ok_or(UNEVEN)?;
        let escapes = function.is_read(*taken) && function.made_in(yielded) == Some(self.test);
        Ok(escapes.then_some(yielded))
    }

    /// The values of the test that would escape to the body through `branch`.
    /// None where the loop has to be left as it is: its test hands on a result of
    /// another `scf.if`, or one result twice.
    fn captures(self, function: &Function, branch: OpId) -> Result<Vec<Capture>, Stop> {
        let handed = self.handed_on(function);
        let mut captures = Vec::new();
        for (index, value) in handed.iter().enumerate() {
            let Some(outcome) = Outcome::of(function, *value) else {
                continue;
            };
            if outcome.branch != branch || handed[..index].contains(value) {
                return Ok(Vec::new());
            }
            let escaping = self.escaping(function, index)?;
            captures.extend(escaping.map(|value| Capture { value, index }));
        }
        Ok(captures)
    }

    /// Hand each value of the test that would escape to the body as an argument
    /// of its own, so that the pattern that moves the guarded part finds nothing
    /// in the body that reads the old one. Gives the loop as it then is: this
    /// one, or the one made in its place.
    fn forward_captures(self, function: &mut Function, branch: OpId) -> Result<OpId, Stop> {
        let captures = self.captures(function, branch)?;
        if captures.is_empty() {
            return Ok(self.op);
        }
        let old: Vec<ValueId> = function.results(self.op).collect();
        let gives = old.iter().chain(captures.iter().map(|each| &each.value));
        let kinds: Vec<TypeId> = gives.map(|value| function[*value].ty).collect();
        // The blocks and the condition are the new loop's from here on.
        let made = self.retyped(function, &kinds)?;
        for capture in captures {
            self.hand_over(function, &capture);
        }
        for (old, new) in old.into_iter().zip(function.results(made)) {
            function.replace_all_uses_with(old, new);
        }
        function.erase(self.op)?;
        Ok(made)
    }

    /// Have the body take a value of the test as its last argument, and read it
    /// there.
    fn hand_over(self, function: &mut Function, capture: &Capture) {
        let argument = function.add_arg(self.after, function[capture.value].ty);
        let mut reads = function[self.condition].operands.clone();
        reads.push(capture.value);
        function.set_operands(self.condition, &reads);
        let old = function[self.after].args[capture.index];
        function.replace_all_uses_with(old, argument);
    }
}

/// A value of a loop's test that would escape to the body.
struct Capture {
    value: ValueId,
    /// The place at which the test hands on the result that stands for it.
    index: usize,
}

/// A result of an `scf.if`.
#[derive(Clone, Copy)]
struct Outcome {
    branch: OpId,
    /// Which of the results it is.
    which: usize,
}

impl Outcome {
    /// The result of an `scf.if` that a value is, if it is one.
    fn of(function: &Function, value: ValueId) -> Option<Self> {
        let Def::Result { op: branch, index } = function[value].def else {
            return None;
        };
        let which = index as usize;
        (function[branch].kind == Scf::If).then_some(Self { branch, which })
    }

    /// What an arm of the `scf.if` yields for it.
    fn yielded_by(self, function: &Function, arm: usize) -> Result<ValueId, Stop> {
        function.operand_of(function.arm_end(self.branch, arm)?, self.which)
    }
}

impl Function {
    /// The operation an arm of an `scf.if` ends in.
    fn arm_end(&self, branch: OpId, arm: usize) -> Result<OpId, Stop> {
        let region = self[branch].regions.get(arm);
        let region = region.ok_or(Stop::NotRepeated("an `scf.if` without its two regions"))?;
        let block = self.only_block(*region)?;
        self[block]
            .last_op
            .ok_or(Stop::NotRepeated("an arm of an `scf.if` that is empty"))
    }

    /// Whether an `scf.if` says what to run when its condition does not hold.
    fn has_other_arm(&self, branch: OpId) -> bool {
        let other = self[branch].regions.get(ELSE);
        other.is_some_and(|arm| self[*arm].first_block.is_some())
    }

    /// Take an operation out of the block it is in. Nothing may read it any
    /// more.
    fn erase(&mut self, op: OpId) -> Result<(), Stop> {
        if !self.is_in_a_block(op) {
            return Err(Stop::NotRepeated("an operation in no block is erased"));
        }
        self.erase_op(op, true)
    }
}

/// Whether the patterns are sound on this loop. The one that moves the
/// guarded part loses the second of two readings of one result of an
/// `scf.if`, and lets values of the test escape.
fn safe_while_inputs(function: &Function, op: OpId) -> Result<bool, Stop> {
    let parts = Parts::of(function, op)?;
    let handed = parts.handed_on(function);
    for (index, value) in handed.iter().enumerate() {
        if Outcome::of(function, *value).is_none() {
            continue;
        }
        if handed[..index].contains(value) || parts.escaping(function, index)?.is_some() {
            return Ok(false);
        }
    }
    Ok(true)
}

/// What the lifting has a loop go by: a flag that an `scf.if` yields, cut down
/// to one bit.
struct Guard {
    flag: Outcome,
    /// The operation that cuts it down.
    truncate: OpId,
}

impl Guard {
    /// The flag a loop goes by, if it goes by one.
    fn of(function: &Function, parts: Parts) -> Result<Option<Self>, Stop> {
        let cut = parts.goes_by(function);
        let is_truncation = |maker: &OpId| function[*maker].kind == Upstream::TruncI;
        let Some(truncate) = function.maker(cut).filter(is_truncation) else {
            return Ok(None);
        };
        if !function.is_one_bit(cut) {
            return Ok(None);
        }
        let flag = Outcome::of(function, function.operand_of(truncate, 0)?);
        Ok(flag.map(|flag| Self { flag, truncate }))
    }

    /// Whether the `scf.if`, the cut and the condition come one after the
    /// other, with nothing reading them but each other.
    fn is_by_itself(&self, function: &Function, condition: OpId) -> bool {
        let Outcome { branch, .. } = self.flag;
        let mut results = function.results(branch);
        function.has_one_reader(function.result(self.truncate))
            && function[self.truncate].next == Some(condition)
            && function[branch].next == Some(self.truncate)
            && results.all(|result| {
                let mut readers = function.readers(result);
                readers.all(|reader| [self.truncate, condition].contains(&reader.op))
            })
    }

    /// Whether the flag is one where the condition of the `scf.if` holds and
    /// zero where it does not.
    fn is_the_condition(&self, function: &Function) -> Result<bool, Stop> {
        if !function.has_other_arm(self.flag.branch) {
            return Ok(false);
        }
        for (arm, expected) in [(THEN, Flag::One), (ELSE, Flag::Zero)] {
            let yielded = self.flag.yielded_by(function, arm)?;
            if arith_flag(function, yielded) != Some(expected) {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

/// Have a loop go by the condition of the `scf.if` its test ends with, where
/// it goes by the flag that `scf.if` yields. True if it does now.
fn recover(function: &mut Function, op: OpId) -> Result<bool, Stop> {
    let parts = Parts::of(function, op)?;
    let Some(guard) = Guard::of(function, parts)? else {
        return Ok(false);
    };
    if !guard.is_by_itself(function, parts.condition) || !guard.is_the_condition(function)? {
        return Ok(false);
    }
    let Outcome { branch, .. } = guard.flag;
    let forwarded = parts.forward_captures(function, branch)?;
    if !safe_while_inputs(function, forwarded)? {
        return Ok(false);
    }
    let decides = function.operand_of(branch, 0)?;
    function.replace_all_uses_with(function.result(guard.truncate), decides);
    function.erase(guard.truncate)?;
    Ok(true)
}

/// Rewrite the loops of a lifted function. True if one changed.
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
                let end = function.arm_end(branch, arm).unwrap();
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
        let old = Parts::of(&function, held).unwrap();
        let made = old.forward_captures(&mut function, branch).unwrap();
        assert_ne!(made, held);
        assert!(!function.is_in_a_block(held));
        // The loop gives one value more, the test hands the sum on, and the
        // body reads it as an argument of its own.
        assert_eq!(function[made].results, 2);
        let parts = Parts::of(&function, made).unwrap();
        assert_eq!(function[parts.after].args.len(), 2);
        assert_eq!(parts.handed_on(&function).len(), 2);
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
        let made = old.retyped(&mut function, &[WORD, WORD]).unwrap();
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
