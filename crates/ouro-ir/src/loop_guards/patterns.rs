//! The seven patterns that tidy an `scf.while`: `_PATTERNS` of
//! `passes/graph/loop_guards.py`, which are MLIR's for the operation.
//!
//! Each takes a loop and says whether it changed the function. They are
//! tried in the order they stand in here, and the first that changes
//! something ends the turn.

use indexmap::{IndexMap, IndexSet};
use rustc_hash::{FxBuildHasher, FxHashMap, FxHashSet};
use smallvec::{SmallVec, smallvec};

use super::rewriter::Rewriter;
use super::{ELSE, Parts, THEN, UNEVEN, arm_end, goes_by, handed_on, retyped};
use crate::Stop;
use crate::function::{BlockId, Def, Function, NewOp, OpId, Operands, RegionId, TypeId, ValueId};
use crate::kinds::{CONDITION, IF, WHILE};
use crate::nested::{Flag, arith_flag, walk};

/// One operand of one operation: where a value that a loop hands over can
/// come from.
type Source = (OpId, usize);

/// `_sources`: for each value a loop hands over, where it can come from.
/// They are what its test takes, what its body takes and what it gives, in
/// that order.
type Sources = IndexMap<ValueId, SmallVec<[Source; 2]>, FxBuildHasher>;

/// What a value is one of: the arguments of a block, or the results of an
/// operation.
#[derive(PartialEq, Eq, Hash)]
enum Owner {
    Block(BlockId),
    Op(OpId),
}

/// The values handed over from one place: the operands they come from, as
/// (operation, value), in one order whatever order they were found in.
type Signature = SmallVec<[(OpId, ValueId); 2]>;

fn sources(function: &Function, op: OpId) -> Result<Sources, Stop> {
    let parts = Parts::of(function, op)?;
    let back = function[parts.after]
        .last_op
        .ok_or(Stop::NotRepeated("a loop whose body is empty"))?;
    let mut sources = Sources::default();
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
    Ok(sources)
}

/// `_only_source`: the one value from outside the hand-overs that `value`
/// always is, if there is one.
fn only_source(
    function: &Function,
    value: ValueId,
    sources: &Sources,
) -> Result<Option<ValueId>, Stop> {
    let mut reached: Option<ValueId> = None;
    let mut seen: FxHashSet<ValueId> = FxHashSet::default();
    let mut pending = vec![value];
    while let Some(current) = pending.pop() {
        let Some(comes_from) = sources.get(&current) else {
            // It is handed over by nobody: a value from outside.
            if reached.is_some_and(|other| other != current) {
                return Ok(None);
            }
            reached = Some(current);
            continue;
        };
        for (from, index) in comes_from {
            let operand = function.operand_of(*from, *index)?;
            if seen.insert(operand) {
                pending.push(operand);
            }
        }
    }
    Ok(reached)
}

/// `_defined_before`: whether `value` can be read where `target` is. A
/// value made directly in one of the loop's regions can only stand in for
/// another argument of its own block.
fn defined_before(function: &Function, op: OpId, value: ValueId, target: ValueId) -> bool {
    let region = function.made_in(value);
    if region.and_then(|region| function[region].holder) != Some(op) {
        return true;
    }
    match (function[value].def, function[target].def) {
        (Def::Argument { block, .. }, Def::Argument { block: other, .. }) => block == other,
        _ => false,
    }
}

/// `_values_from`: the values made directly in `home` that operations inside
/// `region` read, in the order they are first read.
fn values_from(function: &Function, region: RegionId, home: RegionId) -> Vec<ValueId> {
    let mut found: IndexSet<ValueId, FxBuildHasher> = IndexSet::default();
    for op in walk(function, region, true) {
        for operand in &function[op].operands {
            if function.made_in(*operand) == Some(home) {
                found.insert(*operand);
            }
        }
    }
    found.into_iter().collect()
}

/// `_without`: the values whose places are not among `dropped`.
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

/// The types of these values.
fn types_of(function: &Function, values: &[ValueId]) -> Vec<TypeId> {
    values.iter().map(|value| function[*value].ty).collect()
}

impl Rewriter<'_> {
    /// Try the patterns on a loop, in the order MLIR tries them. Its
    /// `WhileCmpCond` is left out, as the Python leaves it out.
    pub(super) fn rewrite(&mut self, op: OpId) -> Result<bool, Stop> {
        Ok(self.condition_truth(op)?
            || self.align_before_arguments(op)?
            || self.move_if_down(op)?
            || self.forward_only_sources(op)?
            || self.merge_duplicates(op)?
            || self.drop_dead(op)?
            || self.inline_never_repeated(op)?)
    }

    /// `_condition_truth`: inside the body the loop's condition held, so a
    /// copy of it that the test hands on is true there.
    fn condition_truth(&mut self, op: OpId) -> Result<bool, Stop> {
        let parts = Parts::of(self.function, op)?;
        let handed = handed_on(self.function, parts.condition);
        let taken = self.function[parts.after].args.clone();
        if handed.len() != taken.len() {
            return Err(UNEVEN);
        }
        let held = goes_by(self.function, parts.condition);
        let mut truth: Option<ValueId> = None;
        for (yielded, argument) in handed.into_iter().zip(taken) {
            if yielded != held || !self.function.is_read(argument) {
                continue;
            }
            // One `true` is made, before the loop, when the first is needed.
            let truth = if let Some(made) = truth {
                made
            } else {
                let made = self.function.make_true();
                self.insert_before(made, op)?;
                *truth.insert(self.function.result(made))
            };
            self.replace_uses(argument, truth, None);
        }
        Ok(truth.is_some())
    }

    /// `_align_before_arguments`: when the test hands on what it takes in
    /// another order, put the results and what the body takes in the order
    /// the test takes them, so that it hands them on as they come.
    fn align_before_arguments(&mut self, op: OpId) -> Result<bool, Stop> {
        let old = Parts::of(self.function, op)?;
        let handed = handed_on(self.function, old.condition);
        let taken = self.function[old.before].args.clone();
        let each_once = (1..handed.len()).all(|at| !handed[..at].contains(&handed[at]));
        if handed[..] == taken[..] || !each_once || handed.len() != taken.len() {
            return Ok(false);
        }
        // Result `index` of the old loop is result `position[index]` of the
        // new one.
        let place_of = |value: &ValueId| taken.iter().position(|argument| argument == value);
        let Some(position) = handed.iter().map(place_of).collect::<Option<Vec<usize>>>() else {
            return Ok(false);
        };

        let mut reads: Operands = smallvec![goes_by(self.function, old.condition)];
        reads.extend_from_slice(&taken);
        let aligned = self.function.create(NewOp::reading(CONDITION, &reads));
        self.insert_before(aligned, old.condition)?;
        self.replace(old.condition, &[])?;

        let results: Vec<ValueId> = self.function.results(op).collect();
        if results.len() != position.len() {
            return Err(UNEVEN);
        }
        let mut kinds = types_of(self.function, &results);
        for (index, moved) in position.iter().enumerate() {
            kinds[*moved] = self.function[results[index]].ty;
        }
        let given = self.function[op].operands.clone();
        let takes = types_of(self.function, &given);
        let (test, before) = self.function.new_region_of(&takes);
        let (body, after) = self.function.new_region_of(&kinds);
        let made = self.function.create(
            NewOp::reading(WHILE, &given)
                .making(&kinds)
                .holding(&[test, body]),
        );
        self.insert_before(made, op)?;
        let stand_in = self.function[before].args.clone();
        self.inline_block(old.before, before, None, &stand_in)?;
        let stand_in = at_places(&self.function[after].args, &position);
        self.inline_block(old.after, after, None, &stand_in)?;
        let new_results: Vec<ValueId> = self.function.results(made).collect();
        let by: Vec<Option<ValueId>> = at_places(&new_results, &position)
            .into_iter()
            .map(Some)
            .collect();
        self.replace(op, &by)?;
        Ok(true)
    }

    /// The `scf.if` that the pattern below moves: the one a loop's test ends
    /// with before its condition, when it goes by what the loop goes by and
    /// its other arm does nothing.
    fn guard_of(&self, condition: OpId) -> Result<Option<OpId>, Stop> {
        let function = &*self.function;
        let is_branch = |before: &OpId| function[*before].kind == IF;
        let Some(branch) = function[condition].prev.filter(is_branch) else {
            return Ok(None);
        };
        if function.operand_of(branch, 0)? != goes_by(function, condition) {
            return Ok(None);
        }
        let other = function[branch].regions.get(ELSE);
        if other.is_some_and(|arm| function[*arm].first_block.is_some()) {
            let end = arm_end(function, branch, ELSE)?;
            if function[end].prev.is_some() {
                return Ok(None);
            }
        }
        Ok(Some(branch))
    }

    /// `_move_if_down`: a test that ends in `if (c) {...}` and then
    /// `condition(c)` runs the guarded part exactly when the loop goes round
    /// again, so that part becomes the body.
    fn move_if_down(&mut self, op: OpId) -> Result<bool, Stop> {
        let Parts {
            test,
            after,
            condition,
            ..
        } = Parts::of(self.function, op)?;
        let Some(branch) = self.guard_of(condition)? else {
            return Ok(false);
        };
        // What the test hands on of the guard's results is, in the body,
        // what the guarded part yields; after the loop, what the other arm
        // does.
        for index in 0..handed_on(self.function, condition).len() {
            let value = self.function[condition].operands[index + 1];
            let Def::Result {
                op: maker,
                index: which,
            } = self.function[value].def
            else {
                continue;
            };
            if maker != branch {
                continue;
            }
            let which = which as usize;
            let taken = (self.function).operand_of(arm_end(self.function, branch, THEN)?, which)?;
            let skipped =
                (self.function).operand_of(arm_end(self.function, branch, ELSE)?, which)?;
            self.replace_uses(value, skipped, None);
            let argument = *self.function[after].args.get(index).ok_or(UNEVEN)?;
            self.replace_uses(argument, taken, None);
        }

        // What the guarded part reads of the test has to be handed to the body.
        let guarded = self.function[branch].regions[THEN];
        let captured = values_from(self.function, guarded, test);
        let results: Vec<ValueId> = self.function.results(op).collect();
        let mut kinds = types_of(self.function, &results);
        kinds.extend(types_of(self.function, &captured));
        let made = retyped(self.function, op, &kinds)?;
        self.touch(made);
        let mut handed: Vec<ValueId> = Vec::new();
        for value in &captured {
            let ty = self.function[*value].ty;
            handed.push(self.function.add_arg(after, ty));
        }
        self.touch(made);
        let mut reads = self.function[condition].operands.clone();
        reads.extend_from_slice(&captured);
        self.function.set_operands(condition, &reads);
        self.touch(condition);
        for (value, argument) in captured.iter().zip(handed) {
            self.replace_uses(*value, argument, Some(guarded));
        }

        self.erase(arm_end(self.function, branch, THEN)?)?;
        let inside = self.function.only_block(guarded)?;
        let first = self.function[after].first_op;
        self.inline_block(inside, after, first, &[])?;
        self.erase(branch)?;
        let kept = self.function.results(made).take(results.len());
        let by: Vec<Option<ValueId>> = kept.map(Some).collect();
        self.replace(op, &by)?;
        Ok(true)
    }

    /// `_forward_only_sources`: a value handed over that is always the same
    /// value from outside is that value.
    fn forward_only_sources(&mut self, op: OpId) -> Result<bool, Stop> {
        let sources = sources(self.function, op)?;
        let mut changed = false;
        for value in sources.keys() {
            if !self.function.is_read(*value) {
                continue;
            }
            let Some(only) = only_source(self.function, *value, &sources)? else {
                continue;
            };
            if defined_before(self.function, op, only, *value) {
                self.replace_uses(*value, only, None);
                changed = true;
            }
        }
        Ok(changed)
    }

    /// `_merge_duplicates`: two values handed over from the very same
    /// operands are one value.
    fn merge_duplicates(&mut self, op: OpId) -> Result<bool, Stop> {
        let sources = sources(self.function, op)?;
        // By the place each has among what its block takes or its loop
        // gives. Those of one place keep the order the sources have them in.
        let mut values: Vec<ValueId> = sources.keys().copied().collect();
        values.sort_by_key(|value| match self.function[*value].def {
            Def::Argument { index, .. } | Def::Result { index, .. } => index,
        });
        let mut first: FxHashMap<(Signature, Owner), ValueId> = FxHashMap::default();
        let mut changed = false;
        for value in values {
            let mut signature = Signature::new();
            for (from, index) in &sources[&value] {
                signature.push((*from, self.function.operand_of(*from, *index)?));
            }
            signature.sort_unstable();
            let owner = match self.function[value].def {
                Def::Argument { block, .. } => Owner::Block(block),
                Def::Result { op: maker, .. } => Owner::Op(maker),
            };
            let canonical = *first.entry((signature, owner)).or_insert(value);
            if canonical != value && self.function.is_read(value) {
                self.replace_uses(value, canonical, None);
                changed = true;
            }
        }
        Ok(changed)
    }

    /// `_drop_dead`: stop handing over values nothing reads.
    fn drop_dead(&mut self, op: OpId) -> Result<bool, Stop> {
        let Parts {
            before,
            after,
            condition,
            ..
        } = Parts::of(self.function, op)?;
        let function = &*self.function;
        let back = function[after]
            .last_op
            .ok_or(Stop::NotRepeated("a loop whose body is empty"))?;
        let unread = |values: &[ValueId], index: &usize| !function.is_read(values[*index]);
        // What the test takes and does not read is carried round for nothing.
        let taken = &function[before].args;
        let carried: Vec<usize> = (0..taken.len()).filter(|at| unread(taken, at)).collect();
        // What neither the body nor anything after the loop reads is handed
        // on for nothing.
        let given = function[after].args.clone();
        let results: Vec<ValueId> = function.results(op).collect();
        if given.len() != results.len() {
            return Err(UNEVEN);
        }
        let passed: Vec<usize> = (0..given.len())
            .filter(|at| unread(&given, at) && unread(&results, at))
            .collect();
        if carried.is_empty() && passed.is_empty() {
            return Ok(false);
        }

        if !carried.is_empty() {
            let kept = without(&self.function[op].operands, &carried);
            self.function.set_operands(op, &kept);
            self.touch(op);
            let kept = without(&self.function[back].operands, &carried);
            self.function.set_operands(back, &kept);
            self.touch(back);
        }
        if !passed.is_empty() {
            let mut reads: Operands = smallvec![goes_by(self.function, condition)];
            reads.extend(without(&handed_on(self.function, condition), &passed));
            self.function.set_operands(condition, &reads);
            self.touch(condition);
        }
        for index in carried.iter().rev() {
            let argument = self.function[before].args[*index];
            self.function.erase_arg(argument, true)?;
        }
        if !carried.is_empty() {
            self.touch(op);
        }
        for index in passed.iter().rev() {
            let argument = self.function[after].args[*index];
            self.function.erase_arg(argument, true)?;
        }
        if !passed.is_empty() {
            self.touch(op);
            let kinds = types_of(self.function, &without(&results, &passed));
            let made = retyped(self.function, op, &kinds)?;
            self.touch(made);
            // Each result that stays is the next one of the new loop.
            let mut next = self.function.results(made);
            let by: Vec<Option<ValueId>> = (0..results.len())
                .map(|index| (!passed.contains(&index)).then(|| next.next()).flatten())
                .collect();
            self.replace(op, &by)?;
        }
        Ok(true)
    }

    /// `_inline_never_repeated`: a loop whose condition is the constant
    /// false runs its test once.
    fn inline_never_repeated(&mut self, op: OpId) -> Result<bool, Stop> {
        let Parts {
            before, condition, ..
        } = Parts::of(self.function, op)?;
        if arith_flag(self.function, goes_by(self.function, condition)) != Some(Flag::Zero) {
            return Ok(false);
        }
        let Some(home) = self.function[op].block else {
            return Err(Stop::NotRepeated("a loop in no block is rewritten"));
        };
        let given = self.function[op].operands.clone();
        self.inline_block(before, home, Some(op), &given)?;
        // What the test handed on is what the loop gave.
        let handed = handed_on(self.function, condition);
        let by: Vec<Option<ValueId>> = handed.into_iter().map(Some).collect();
        self.erase(condition)?;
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
    use crate::kinds::opcode::INT_ADD;
    use crate::kinds::{ARITH_CONSTANT, STORE};
    use crate::loop_guards::testing::{BIT, WORD, begun, ended, looping};
    use crate::nested::testing::{add, number, value};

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
        let stored = function.create(NewOp::reading(STORE, &taken));
        function.insert_before(stored, end).unwrap();
        let results: Vec<ValueId> = function.results(held).collect();
        let home = function[held].block.unwrap();
        add(function, home, STORE, &results, &[], &[]);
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
        let stored = function.create(NewOp::reading(STORE, &[taken[0], taken[2]]));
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
        let sum = value(&mut function, entry, INT_ADD, &[given, given], BIT);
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
                    value(function, after, INT_ADD, &[taken[1], taken[1]], WORD),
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
                let sum = value(function, after, INT_ADD, &[taken[0], taken[1]], WORD);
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
            let never = number(&mut function, entry, ARITH_CONSTANT, number_of, BIT);
            let held = looping(
                &mut function,
                entry,
                &[given],
                |function, before| {
                    let taken = function[before].args[0];
                    let sum = value(function, before, INT_ADD, &[taken, taken], WORD);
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
        let found = sources(&function, held).unwrap();
        let taken = function[parts.before].args[0];
        let handed = function[parts.after].args[0];
        let result = function.result(held);
        let keys: Vec<ValueId> = found.keys().copied().collect();
        assert_eq!(keys, [taken, handed, result]);
        assert_eq!(found[&taken][..], [(held, 0), (back, 0)]);
        assert_eq!(found[&handed][..], [(parts.condition, 1)]);
        assert_eq!(found[&result][..], [(parts.condition, 1)]);
        // All of it is the one value the loop was given.
        for value in keys {
            assert_eq!(only_source(&function, value, &found), Ok(Some(given)));
        }
        // A value from outside can be read anywhere in the loop. One of the
        // loop's own only stands in for another argument of its block.
        assert!(defined_before(&function, held, given, handed));
        assert!(!defined_before(&function, held, taken, handed));
        assert!(!defined_before(&function, held, taken, result));
        assert!(defined_before(&function, held, taken, taken));
    }
}
