//! The seven patterns that tidy an `scf.while`, which are MLIR's for the
//! operation.
//!
//! Each takes a loop and says whether it changed the function. They are
//! tried in the order they stand in here, and the first that changes
//! something ends the turn.

use indexmap::{IndexMap, IndexSet};
use rustc_hash::{FxBuildHasher, FxHashMap, FxHashSet};
use smallvec::{SmallVec, smallvec};

use super::rewriter::{Rewriter, Spot};
use super::{ELSE, Outcome, Parts, THEN, UNEVEN};
use crate::Stop;
use crate::function::{BlockId, Def, Function, NewOp, OpId, Operands, RegionId, TypeId, ValueId};
use crate::kinds::Scf;
use crate::nested::{Flag, arith_flag, walk};

/// One operand of one operation: where a value that a loop hands over can
/// come from.
type Source = (OpId, usize);

/// The values that stand at some operands, as (operation, value).
type Signature = SmallVec<[(OpId, ValueId); 2]>;

/// For each value a loop hands over, where it can come from. They are what
/// its test takes, what its body takes and what it gives, in that order.
struct Sources(IndexMap<ValueId, SmallVec<[Source; 2]>, FxBuildHasher>);

impl Sources {
    fn of(function: &Function, op: OpId) -> Result<Self, Stop> {
        let parts = Parts::of(function, op)?;
        let back = parts.back(function)?;
        let mut sources = IndexMap::default();
        // What the test takes is what the loop is given, and then what the body
        // hands back.
        for (index, argument) in function[parts.before].args.iter().enumerate() {
            sources.insert(*argument, smallvec![(op, index), (back, index)]);
        }
        // What the body takes and what the loop gives is what the test hands on.
        let taken = function[parts.after].args.iter().copied().enumerate();
        for (index, value) in taken.chain(function.results(op).enumerate()) {
            sources.insert(value, smallvec![(parts.condition, index + 1)]);
        }
        Ok(Self(sources))
    }

    /// The one value from outside the hand-overs that `value` always is, if
    /// there is one.
    fn only(&self, function: &Function, value: ValueId) -> Result<Option<ValueId>, Stop> {
        let mut reached: Option<ValueId> = None;
        let mut seen: FxHashSet<ValueId> = FxHashSet::default();
        let mut pending = vec![value];
        while let Some(current) = pending.pop() {
            if let Some(comes_from) = self.0.get(&current) {
                let operands = function.values_at(comes_from)?.into_iter();
                let operands = operands.map(|(_, operand)| operand);
                pending.extend(operands.filter(|operand| seen.insert(*operand)));
            } else if *reached.get_or_insert(current) != current {
                // Nobody hands over the one or the other: both are from outside.
                return Ok(None);
            }
        }
        Ok(reached)
    }
}

/// What a value is one of: the arguments of a block, or the results of an
/// operation.
#[derive(PartialEq, Eq, Hash)]
enum Owner {
    Block(BlockId),
    Op(OpId),
}

/// The places of what a loop hands over for nothing.
struct Unread {
    /// What the test takes and does not read is carried round for nothing.
    carried: Vec<usize>,
    /// What neither the body nor anything after the loop reads is handed on
    /// for nothing.
    passed: Vec<usize>,
}

/// A loop whose two blocks are still empty.
struct Shell {
    op: OpId,
    before: BlockId,
    after: BlockId,
}

impl Parts {
    /// The operation the body ends in, which hands back what goes round.
    fn back(self, function: &Function) -> Result<OpId, Stop> {
        let last = function[self.after].last_op;
        last.ok_or(Stop::NotRepeated("a loop whose body is empty"))
    }

    /// Where the test takes each value that it hands on. None where it hands
    /// on what it takes as it comes, or not each of it once.
    fn order(self, function: &Function) -> Option<Vec<usize>> {
        let handed = self.handed_on(function);
        let taken = &function[self.before].args;
        let each_once = (1..handed.len()).all(|at| !handed[..at].contains(&handed[at]));
        if handed[..] == taken[..] || !each_once || handed.len() != taken.len() {
            return None;
        }
        let place_of = |value: &ValueId| taken.iter().position(|argument| argument == value);
        handed.iter().map(place_of).collect()
    }

    /// The `scf.if` whose guarded part can become the body: the one the test
    /// ends with before its condition, when it goes by what the loop goes by
    /// and its other arm does nothing.
    fn guard(self, function: &Function) -> Result<Option<OpId>, Stop> {
        let is_branch = |before: &OpId| function[*before].kind == Scf::If;
        let Some(branch) = function[self.condition].prev.filter(is_branch) else {
            return Ok(None);
        };
        if function.operand_of(branch, 0)? != self.goes_by(function) {
            return Ok(None);
        }
        let does_nothing = !function.has_other_arm(branch)
            || function[function.arm_end(branch, ELSE)?].prev.is_none();
        Ok(does_nothing.then_some(branch))
    }

    fn unread(self, function: &Function) -> Result<Unread, Stop> {
        let taken = &function[self.before].args;
        let given = &function[self.after].args;
        let results: Vec<ValueId> = function.results(self.op).collect();
        if given.len() != results.len() {
            return Err(UNEVEN);
        }
        let unread = |value: ValueId| !function.is_read(value);
        let carried = (0..taken.len()).filter(|at| unread(taken[*at]));
        let passed = (0..given.len()).filter(|at| unread(given[*at]) && unread(results[*at]));
        Ok(Unread {
            carried: carried.collect(),
            passed: passed.collect(),
        })
    }
}

impl Function {
    /// The values at these operands, each with the operation that reads it.
    fn values_at(&self, operands: &[Source]) -> Result<Signature, Stop> {
        let value_at = |(op, index): &Source| Ok((*op, self.operand_of(*op, *index)?));
        operands.iter().map(value_at).collect()
    }

    /// Whether `value` can be read where `target` is, which a loop hands over.
    /// A value made directly in one of that loop's regions can only stand in
    /// for another argument of its own block.
    fn defined_before(&self, value: ValueId, target: ValueId) -> bool {
        let holder_of = |value| self.made_in(value).and_then(|region| self[region].holder);
        match (self[value].def, self[target].def) {
            (Def::Argument { block: own, .. }, Def::Argument { block, .. }) if own == block => true,
            (_, Def::Argument { .. }) => holder_of(value) != holder_of(target),
            (_, Def::Result { op, .. }) => holder_of(value) != Some(op),
        }
    }

    /// The values made directly in `home` that operations inside `region`
    /// read, in the order they are first read.
    fn values_from(&self, home: RegionId, region: RegionId) -> Vec<ValueId> {
        let inside = walk(self, region, true).into_iter();
        let read = inside.flat_map(|op| self[op].operands.iter().copied());
        let found: IndexSet<ValueId, FxBuildHasher> = read
            .filter(|value| self.made_in(*value) == Some(home))
            .collect();
        found.into_iter().collect()
    }

    /// Have a block take nothing at these places, which nothing may read any
    /// more.
    fn drop_args(&mut self, block: BlockId, places: &[usize]) -> Result<(), Stop> {
        for place in places.iter().rev() {
            self.erase_arg(self[block].args[*place], true)?;
        }
        Ok(())
    }

    /// The types of these values.
    fn types_of(&self, values: &[ValueId]) -> Vec<TypeId> {
        values.iter().map(|value| self[*value].ty).collect()
    }
}

/// The values whose places are not among `dropped`.
fn without(values: &[ValueId], dropped: &[usize]) -> Operands {
    let kept = values.iter().enumerate();
    kept.filter(|(index, _)| !dropped.contains(index))
        .map(|(_, value)| *value)
        .collect()
}

/// The values at these places, in the order of the places.
fn at_places(values: &[ValueId], places: &[usize]) -> Vec<ValueId> {
    places.iter().map(|place| values[*place]).collect()
}

impl Rewriter<'_> {
    /// Try the patterns on a loop, in the order MLIR tries them. Its
    /// `WhileCmpCond` is left out: it needs a condition made by `arith.cmpi`,
    /// and nothing before structuring makes one.
    pub(super) fn rewrite(&mut self, op: OpId) -> Result<bool, Stop> {
        Ok(self.condition_truth(op)?
            || self.align_before_arguments(op)?
            || self.move_if_down(op)?
            || self.forward_only_sources(op)?
            || self.merge_duplicates(op)?
            || self.drop_dead(op)?
            || self.inline_never_repeated(op)?)
    }

    /// Inside the body the loop's condition held, so a copy of it that the
    /// test hands on is true there.
    fn condition_truth(&mut self, op: OpId) -> Result<bool, Stop> {
        let function = &*self.function;
        let parts = Parts::of(function, op)?;
        let (handed, taken) = (parts.handed_on(function), &function[parts.after].args);
        if handed.len() != taken.len() {
            return Err(UNEVEN);
        }
        let held = parts.goes_by(function);
        let copies: SmallVec<[ValueId; 2]> = (handed.iter().zip(taken))
            .filter(|(yielded, argument)| **yielded == held && function.is_read(**argument))
            .map(|(_, argument)| *argument)
            .collect();
        if copies.is_empty() {
            return Ok(false);
        }
        let made = self.function.make_true();
        self.insert_before(made, op)?;
        let truth = self.function.result(made);
        for copy in copies {
            self.replace_uses(copy, truth);
        }
        Ok(true)
    }

    /// When the test hands on what it takes in another order, put the results
    /// and what the body takes in the order the test takes them, so that it
    /// hands them on as they come.
    fn align_before_arguments(&mut self, op: OpId) -> Result<bool, Stop> {
        let old = Parts::of(self.function, op)?;
        // Result `index` of the old loop is result `position[index]` of the
        // new one.
        let Some(position) = old.order(self.function) else {
            return Ok(false);
        };
        self.hand_on_as_taken(old)?;
        let results: Vec<ValueId> = self.function.results(op).collect();
        if results.len() != position.len() {
            return Err(UNEVEN);
        }
        let mut kinds = self.function.types_of(&results);
        for (index, moved) in position.iter().enumerate() {
            kinds[*moved] = self.function[results[index]].ty;
        }
        let new = self.shell(op, &kinds)?;
        let stand_in = self.function[new.before].args.clone();
        self.give(old.before, &stand_in)?;
        self.empty_into(old.before, Spot::end_of(new.before))?;
        let stand_in = at_places(&self.function[new.after].args, &position);
        self.give(old.after, &stand_in)?;
        self.empty_into(old.after, Spot::end_of(new.after))?;
        let results: Vec<ValueId> = self.function.results(new.op).collect();
        let by = at_places(&results, &position).into_iter().map(Some);
        self.replace(op, &by.collect::<Vec<_>>())?;
        Ok(true)
    }

    /// Have a loop's test hand on what it takes, as it comes.
    fn hand_on_as_taken(&mut self, parts: Parts) -> Result<(), Stop> {
        let mut reads: Operands = smallvec![parts.goes_by(self.function)];
        reads.extend_from_slice(&self.function[parts.before].args);
        let aligned = self.function.create(NewOp::reading(Scf::Condition, &reads));
        self.insert_before(aligned, parts.condition)?;
        self.replace(parts.condition, &[])
    }

    /// A loop that is given what `op` is given and gives values of these types,
    /// put before `op`.
    fn shell(&mut self, op: OpId, gives: &[TypeId]) -> Result<Shell, Stop> {
        let given = self.function[op].operands.clone();
        let takes = self.function.types_of(&given);
        let (test, before) = self.function.new_region_of(&takes);
        let (body, after) = self.function.new_region_of(gives);
        let regions = [test, body];
        let made = NewOp::reading(Scf::While, &given).making(gives);
        let made = self.function.create(made.holding(&regions));
        self.insert_before(made, op)?;
        Ok(Shell {
            op: made,
            before,
            after,
        })
    }

    /// A test that ends in `if (c) {...}` and then `condition(c)` runs the
    /// guarded part exactly when the loop goes round again, so that part
    /// becomes the body.
    fn move_if_down(&mut self, op: OpId) -> Result<bool, Stop> {
        let parts = Parts::of(self.function, op)?;
        let Some(branch) = parts.guard(self.function)? else {
            return Ok(false);
        };
        self.tell_outcomes(parts, branch)?;
        let guarded = self.function[branch].regions[THEN];
        let made = self.hand_captured(parts, guarded)?;

        let end = self.function.arm_end(branch, THEN)?;
        self.erase(end)?;
        let inside = self.function.only_block(guarded)?;
        self.give(inside, &[])?;
        let top = Spot {
            block: parts.after,
            before: self.function[parts.after].first_op,
        };
        self.empty_into(inside, top)?;
        self.erase(branch)?;
        let kept = self.function[op].results as usize;
        let by = self.function.results(made).take(kept).map(Some);
        self.replace(op, &by.collect::<Vec<_>>())?;
        Ok(true)
    }

    /// What the test hands on of the results of `branch` is, in the body, what
    /// the guarded part yields; after the loop, what the other arm does.
    fn tell_outcomes(&mut self, parts: Parts, branch: OpId) -> Result<(), Stop> {
        for index in 0..parts.handed_on(self.function).len() {
            let value = parts.handed_on(self.function)[index];
            let outcome = Outcome::of(self.function, value);
            let Some(outcome) = outcome.filter(|outcome| outcome.branch == branch) else {
                continue;
            };
            let taken = outcome.yielded_by(self.function, THEN)?;
            let skipped = outcome.yielded_by(self.function, ELSE)?;
            self.replace_uses(value, skipped);
            let argument = *self.function[parts.after].args.get(index).ok_or(UNEVEN)?;
            self.replace_uses(argument, taken);
        }
        Ok(())
    }

    /// Hand the body what the guarded part reads of the test. Gives the loop
    /// that does, which is put before the old one.
    fn hand_captured(&mut self, parts: Parts, guarded: RegionId) -> Result<OpId, Stop> {
        let captured = self.function.values_from(parts.test, guarded);
        let gives = self.function.results(parts.op).chain(captured.clone());
        let kinds = self.function.types_of(&gives.collect::<Vec<_>>());
        let made = parts.retyped(self.function, &kinds)?;
        self.touch(made);
        let mut reads = self.function[parts.condition].operands.clone();
        reads.extend_from_slice(&captured);
        self.function.set_operands(parts.condition, &reads);
        self.touch(parts.condition);
        for value in captured {
            let ty = self.function[value].ty;
            let argument = self.function.add_arg(parts.after, ty);
            let inside = self.readers_inside(value, guarded);
            self.have_read(&inside, argument);
        }
        Ok(made)
    }

    /// A value handed over that is always the same value from outside is that
    /// value.
    fn forward_only_sources(&mut self, op: OpId) -> Result<bool, Stop> {
        let sources = Sources::of(self.function, op)?;
        let mut changed = false;
        for value in sources.0.keys() {
            if !self.function.is_read(*value) {
                continue;
            }
            let Some(only) = sources.only(self.function, *value)? else {
                continue;
            };
            if self.function.defined_before(only, *value) {
                self.replace_uses(*value, only);
                changed = true;
            }
        }
        Ok(changed)
    }

    /// Two values handed over from the very same operands are one value.
    fn merge_duplicates(&mut self, op: OpId) -> Result<bool, Stop> {
        let sources = Sources::of(self.function, op)?;
        // By the place each has among what its block takes or its loop
        // gives. Those of one place keep the order the sources have them in.
        let mut values: Vec<ValueId> = sources.0.keys().copied().collect();
        values.sort_by_key(|value| match self.function[*value].def {
            Def::Argument { index, .. } | Def::Result { index, .. } => index,
        });
        let mut first: FxHashMap<(Signature, Owner), ValueId> = FxHashMap::default();
        let mut changed = false;
        for value in values {
            // In one order, whatever order they were found in.
            let mut signature = self.function.values_at(&sources.0[&value])?;
            signature.sort_unstable();
            let owner = match self.function[value].def {
                Def::Argument { block, .. } => Owner::Block(block),
                Def::Result { op: maker, .. } => Owner::Op(maker),
            };
            let canonical = *first.entry((signature, owner)).or_insert(value);
            if canonical != value && self.function.is_read(value) {
                self.replace_uses(value, canonical);
                changed = true;
            }
        }
        Ok(changed)
    }

    /// Stop handing over values nothing reads.
    fn drop_dead(&mut self, op: OpId) -> Result<bool, Stop> {
        let parts = Parts::of(self.function, op)?;
        let Unread { carried, passed } = parts.unread(self.function)?;
        if !carried.is_empty() {
            self.drop_carried(parts, &carried)?;
        }
        if !passed.is_empty() {
            self.drop_passed(parts, &passed)?;
        }
        Ok(!carried.is_empty() || !passed.is_empty())
    }

    /// Carry nothing round at these places any more.
    fn drop_carried(&mut self, parts: Parts, places: &[usize]) -> Result<(), Stop> {
        for op in [parts.op, parts.back(self.function)?] {
            let kept = without(&self.function[op].operands, places);
            self.function.set_operands(op, &kept);
            self.touch(op);
        }
        self.function.drop_args(parts.before, places)
    }

    /// Hand nothing on at these places any more, neither to the body nor to
    /// what follows the loop, which is made anew.
    fn drop_passed(&mut self, parts: Parts, places: &[usize]) -> Result<(), Stop> {
        let mut reads: Operands = smallvec![parts.goes_by(self.function)];
        reads.extend(without(parts.handed_on(self.function), places));
        self.function.set_operands(parts.condition, &reads);
        self.touch(parts.condition);
        self.function.drop_args(parts.after, places)?;
        let results: Vec<ValueId> = self.function.results(parts.op).collect();
        let kinds = self.function.types_of(&without(&results, places));
        let made = parts.retyped(self.function, &kinds)?;
        self.touch(made);
        // Each result that stays is the next one of the new loop.
        let mut next = self.function.results(made);
        let by: Vec<Option<ValueId>> = (0..results.len())
            .map(|index| (!places.contains(&index)).then(|| next.next()).flatten())
            .collect();
        self.replace(parts.op, &by)
    }

    /// A loop whose condition is the constant false runs its test once.
    fn inline_never_repeated(&mut self, op: OpId) -> Result<bool, Stop> {
        let parts = Parts::of(self.function, op)?;
        if arith_flag(self.function, parts.goes_by(self.function)) != Some(Flag::Zero) {
            return Ok(false);
        }
        let Some(home) = self.function[op].block else {
            return Err(Stop::NotRepeated("a loop in no block is rewritten"));
        };
        let given = self.function[op].operands.clone();
        self.give(parts.before, &given)?;
        let here = Spot {
            block: home,
            before: Some(op),
        };
        self.empty_into(parts.before, here)?;
        // What the test handed on is what the loop gave.
        let handed = parts.handed_on(self.function).iter();
        let by: Vec<Option<ValueId>> = handed.copied().map(Some).collect();
        self.erase(parts.condition)?;
        self.replace(op, &by)?;
        Ok(true)
    }
}

#[cfg(test)]
#[expect(
    clippy::redundant_closure_for_method_calls,
    reason = "a method's path is for a rewriter of one lifetime, and `tried` takes any"
)]
mod tests {
    use super::*;
    use crate::function::testing::text;
    use crate::kinds::Pcode;
    use crate::loop_guards::testing::{BIT, WORD, begun, ended, looping};
    use crate::nested::testing::{add, number, structured, value};
    use ouro_core::Opcode::IntAdd;

    /// What `pattern` says of a function's one loop, and what it leaves.
    fn tried(
        mut function: Function,
        held: OpId,
        pattern: impl FnOnce(&mut Rewriter<'_>, OpId) -> Result<bool, Stop>,
    ) -> (Result<bool, Stop>, String) {
        let said = pattern(&mut Rewriter::new(&mut function), held);
        (said, text(&function).join(" | "))
    }

    /// What the body takes is stored there, and what the loop gives after it.
    fn stores(function: &mut Function, held: OpId) {
        let after = Parts::of(function, held).unwrap().after;
        let taken = function[after].args.clone();
        let end = function[after].last_op.unwrap();
        let stored = function.create(NewOp::reading(Pcode::Store, &taken));
        function.insert_before(stored, end).unwrap();
        let results: Vec<ValueId> = function.results(held).collect();
        let home = function[held].block.unwrap();
        add(function, home, Pcode::Store, &results, &[], &[]);
    }

    #[test]
    fn a_copy_of_the_condition_is_true_in_the_body() {
        let (mut function, entry, given, flag) = begun();
        // The test hands on what it goes by, twice, and a number.
        let held = looping(
            &mut function,
            entry,
            &[given],
            |function, before| (flag, vec![flag, function[before].args[0], flag]),
            |function, after| vec![function[after].args[1]],
        );
        let after = Parts::of(&function, held).unwrap().after;
        let taken = function[after].args.clone();
        let end = function[after].last_op.unwrap();
        let stored = function.create(NewOp::reading(Pcode::Store, &[taken[0], taken[2]]));
        function.insert_before(stored, end).unwrap();
        ended(&mut function, entry);
        let (said, left) = tried(function, held, |rewriter, op| rewriter.condition_truth(op));
        assert_eq!(said, Ok(true));
        // One `true` stands before the loop, and the body reads it. What the
        // loop gives is left as it is: after the loop the condition is false.
        assert_eq!(
            left,
            "^0(v0): v1 = bool(v0); v9 = arith.constant 1; \
             v6, v7, v8 = scf.while(v0) { ^1(v2): scf.condition(v1, v1, v2, v1) } \
             { ^2(v3, v4, v5): store(v9, v9); scf.yield(v4) }; other0()"
        );
    }

    #[test]
    fn a_condition_nobody_reads_a_copy_of_is_left() {
        let (mut function, entry, given, flag) = begun();
        let held = looping(
            &mut function,
            entry,
            &[given],
            |function, before| (flag, vec![flag, function[before].args[0]]),
            |function, after| vec![function[after].args[1]],
        );
        ended(&mut function, entry);
        let before = text(&function).join(" | ");
        assert_eq!(
            tried(function, held, |rewriter, op| rewriter.condition_truth(op)),
            (Ok(false), before)
        );
    }

    #[test]
    fn what_the_test_hands_on_in_another_order_is_put_in_its_order() {
        let (mut function, entry, given, flag) = begun();
        let sum = value(&mut function, entry, IntAdd, &[given, given], BIT);
        // The test takes a number and a bit, and hands them on the other way
        // round. The body hands back what it takes, turned round again.
        let held = looping(
            &mut function,
            entry,
            &[given, sum],
            |function, before| {
                let taken = function[before].args.clone();
                (flag, vec![taken[1], taken[0]])
            },
            |function, after| {
                let taken = function[after].args.clone();
                vec![taken[1], taken[0]]
            },
        );
        stores(&mut function, held);
        ended(&mut function, entry);
        let (said, left) = tried(function, held, |rewriter, op| {
            rewriter.align_before_arguments(op)
        });
        assert_eq!(said, Ok(true));
        // The new loop gives the number first and the bit second, as its test
        // takes them, and what read the old results reads them turned round.
        assert_eq!(
            left,
            "^0(v0): v1 = bool(v0); v2 = INT_ADD(v0, v0); \
             v13, v14 = scf.while(v0, v2) { ^3(v9, v10): scf.condition(v1, v9, v10) } \
             { ^4(v11, v12): store(v12, v11); scf.yield(v11, v12) }; \
             store(v14, v13); other0()"
        );
    }

    #[test]
    fn a_test_that_hands_on_as_it_takes_is_left() {
        let (mut function, entry, given, flag) = begun();
        let held = looping(
            &mut function,
            entry,
            &[given, given],
            |function, before| (flag, function[before].args.clone()),
            |function, after| function[after].args.clone(),
        );
        ended(&mut function, entry);
        let before = text(&function).join(" | ");
        assert_eq!(
            tried(function, held, |rewriter, op| rewriter
                .align_before_arguments(op)),
            (Ok(false), before)
        );
        // Neither is one that hands one value on twice, or a value it does
        // not take.
        for twice in [true, false] {
            let (mut function, entry, given, flag) = begun();
            let held = looping(
                &mut function,
                entry,
                &[given, given],
                |function, before| {
                    let taken = function[before].args.clone();
                    let second = if twice { taken[1] } else { given };
                    (flag, vec![taken[1], second])
                },
                |function, after| function[after].args.clone(),
            );
            ended(&mut function, entry);
            let said = tried(function, held, |rewriter, op| {
                rewriter.align_before_arguments(op)
            });
            assert_eq!(said.0, Ok(false), "{twice}");
        }
    }

    #[test]
    fn a_value_that_is_always_one_from_outside_is_that_value() {
        let (mut function, entry, given, flag) = begun();
        // The first place is handed round as it is, so it is always what the
        // loop was given. The second is a sum made anew each round.
        let held = looping(
            &mut function,
            entry,
            &[given, given],
            |function, before| (flag, function[before].args.clone()),
            |function, after| {
                let taken = function[after].args.clone();
                vec![
                    taken[0],
                    value(function, after, IntAdd, &[taken[1], taken[1]], WORD),
                ]
            },
        );
        stores(&mut function, held);
        ended(&mut function, entry);
        let (said, left) = tried(function, held, |rewriter, op| {
            rewriter.forward_only_sources(op)
        });
        assert_eq!(said, Ok(true));
        assert_eq!(
            left,
            "^0(v0): v1 = bool(v0); \
             v7, v8 = scf.while(v0, v0) { ^1(v2, v3): scf.condition(v1, v0, v3) } \
             { ^2(v4, v5): v6 = INT_ADD(v5, v5); store(v0, v5); scf.yield(v0, v6) }; \
             store(v0, v8); other0()"
        );
    }

    #[test]
    fn two_values_handed_over_from_the_same_operands_are_one() {
        let (mut function, entry, given, flag) = begun();
        // Both places are given the same value, handed on from the same
        // operand and handed back the same sum.
        let held = looping(
            &mut function,
            entry,
            &[given, given],
            |function, before| {
                let first = function[before].args[0];
                (flag, vec![first, first])
            },
            |function, after| {
                let taken = function[after].args.clone();
                let sum = value(function, after, IntAdd, &[taken[0], taken[1]], WORD);
                vec![sum, sum]
            },
        );
        stores(&mut function, held);
        ended(&mut function, entry);
        let (said, left) = tried(function, held, |rewriter, op| rewriter.merge_duplicates(op));
        assert_eq!(said, Ok(true));
        // What the body takes second is what it takes first, and so with
        // what the loop gives. What the test takes second nobody read.
        assert_eq!(
            left,
            "^0(v0): v1 = bool(v0); \
             v7, v8 = scf.while(v0, v0) { ^1(v2, v3): scf.condition(v1, v2, v2) } \
             { ^2(v4, v5): v6 = INT_ADD(v4, v4); store(v4, v4); scf.yield(v6, v6) }; \
             store(v7, v7); other0()"
        );
    }

    #[test]
    fn what_nothing_reads_is_handed_over_no_more() {
        let (mut function, entry, given, flag) = begun();
        // The test reads only the first of what it takes, and only the first
        // of what it hands on is read, by the body.
        let held = looping(
            &mut function,
            entry,
            &[given, given],
            |function, before| {
                let first = function[before].args[0];
                (flag, vec![first, first])
            },
            |function, after| {
                let first = function[after].args[0];
                vec![first, first]
            },
        );
        ended(&mut function, entry);
        let (said, left) = tried(function, held, |rewriter, op| rewriter.drop_dead(op));
        assert_eq!(said, Ok(true));
        assert_eq!(
            left,
            "^0(v0): v1 = bool(v0); \
             v8 = scf.while(v0) { ^1(v2): scf.condition(v1, v2) } \
             { ^2(v4): scf.yield(v4) }; other0()"
        );
    }

    #[test]
    fn a_loop_all_of_which_is_read_is_left() {
        let (mut function, entry, given, flag) = begun();
        let held = looping(
            &mut function,
            entry,
            &[given],
            |function, before| (flag, function[before].args.clone()),
            |function, after| function[after].args.clone(),
        );
        stores(&mut function, held);
        ended(&mut function, entry);
        let before = text(&function).join(" | ");
        assert_eq!(
            tried(function, held, |rewriter, op| rewriter.drop_dead(op)),
            (Ok(false), before)
        );
    }

    #[test]
    fn a_loop_whose_condition_is_false_is_its_test_run_once() {
        for number_of in [0, 1] {
            let (mut function, entry, given, _) = begun();
            let never = number(&mut function, entry, structured, number_of, BIT);
            let held = looping(
                &mut function,
                entry,
                &[given],
                |function, before| {
                    let taken = function[before].args[0];
                    let sum = value(function, before, IntAdd, &[taken, taken], WORD);
                    (never, vec![sum])
                },
                |function, after| function[after].args.clone(),
            );
            stores(&mut function, held);
            ended(&mut function, entry);
            let before = text(&function).join(" | ");
            let (said, left) = tried(function, held, |rewriter, op| {
                rewriter.inline_never_repeated(op)
            });
            if number_of == 1 {
                assert_eq!((said, left), (Ok(false), before));
                continue;
            }
            assert_eq!(said, Ok(true));
            // The sum is made of what the loop was given, and read where the
            // loop's result was.
            assert_eq!(
                left,
                "^0(v0): v1 = bool(v0); v2 = arith.constant 0; \
                 v4 = INT_ADD(v0, v0); store(v4); other0()"
            );
        }
    }

    #[test]
    fn the_sources_of_a_loop_are_told_in_their_order() {
        let (mut function, entry, given, flag) = begun();
        let held = looping(
            &mut function,
            entry,
            &[given],
            |function, before| (flag, function[before].args.clone()),
            |function, after| function[after].args.clone(),
        );
        ended(&mut function, entry);
        let parts = Parts::of(&function, held).unwrap();
        let back = function[parts.after].last_op.unwrap();
        let found = Sources::of(&function, held).unwrap();
        let taken = function[parts.before].args[0];
        let handed = function[parts.after].args[0];
        let result = function.result(held);
        let keys: Vec<ValueId> = found.0.keys().copied().collect();
        assert_eq!(keys, [taken, handed, result]);
        assert_eq!(found.0[&taken][..], [(held, 0), (back, 0)]);
        assert_eq!(found.0[&handed][..], [(parts.condition, 1)]);
        assert_eq!(found.0[&result][..], [(parts.condition, 1)]);
        // All of it is the one value the loop was given.
        for value in keys {
            assert_eq!(found.only(&function, value), Ok(Some(given)));
        }
        // A value from outside can be read anywhere in the loop. One of the
        // loop's own only stands in for another argument of its block.
        assert!(function.defined_before(given, handed));
        assert!(!function.defined_before(taken, handed));
        assert!(!function.defined_before(taken, result));
        assert!(function.defined_before(taken, taken));
    }
}
