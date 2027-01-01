//! How the rules are applied all over a function.
//!
//! The order of work is part of the answer, because every change moves
//! readers about in their lists: which operation is looked at next, what a
//! replacement puts on the list, and in what order.

use smallvec::SmallVec;

use crate::answer::{Builder, Kept, Made};
use crate::function::{BlockId, Function, OpId, RegionId, ValueId};
use crate::worklist::Worklist;
use crate::{Group, Stop, mba, nested};
use ouro_core::Opcode::{self, IntSub, IntXor};
use ouro_core::number::ZERO;

/// How many computations back a rule of [`NEAR`] may look at what is read: at what
/// is read by the maker of an operand of the maker of an operand of the maker of
/// an operand of the one it is given.
const REACH: usize = 3;

/// The groups whose rules look no further back than [`REACH`], as in [`Op::quiet`].
/// Those of the others may look at all that an operation is computed from.
const NEAR: u8 = Group::Simplify.bit() | Group::DoublePrec.bit();

impl Group {
    /// The bit of the group in [`Op::quiet`]. What `mba` finds depends on how many
    /// variables it may use, so each number of them has its own.
    const fn bit(self) -> u8 {
        match self {
            Self::Simplify => 1,
            Self::DoublePrec => 2,
            Self::KnownBits => 4,
            Self::Mba {
                variables: fewer @ 0..mba::MOST,
            } => 8 << fewer,
            Self::Mba { .. } => 8 << mba::MOST,
        }
    }
}

/// The groups whose rules are asked, and what those rules keep.
pub(crate) struct Apply {
    /// The groups, in the order their rules are asked.
    groups: SmallVec<[Group; 4]>,
    /// What the group `mba` was told, if it is one of them.
    variables: usize,
    pub kept: Kept,
    /// How often the function had changed when no rule had an answer for any of
    /// its computations.
    rested: Option<usize>,
}

impl Apply {
    pub(crate) fn new(groups: &[Group]) -> Self {
        let variables = groups.iter().find_map(|group| match group {
            Group::Mba { variables } => Some(*variables),
            Group::Simplify | Group::KnownBits | Group::DoublePrec => None,
        });
        Self {
            groups: groups.into(),
            // Without the group, no rule reads it.
            variables: variables.unwrap_or(0),
            kept: Kept::default(),
            rested: None,
        }
    }

    /// Whether any rule is asked at all.
    pub(crate) fn asks_any(&self) -> bool {
        !self.groups.is_empty()
    }

    /// Whether the rules asked work out all that is computed from constants alone.
    pub(crate) fn folds_constants(&self) -> bool {
        self.groups.contains(&Group::Simplify)
    }

    /// Whether it is known that no rule has an answer for an operation, or for
    /// any in a block, by what is noted there.
    fn is_quiet(&self, noted: u8) -> bool {
        self.groups.iter().all(|group| noted & group.bit() != 0)
    }

    /// What is noted where no rule has an answer.
    fn quiet(&self) -> u8 {
        let bits = self.groups.iter().map(|group| group.bit());
        bits.fold(0, |all, bit| all | bit)
    }

    /// Note that no rule has an answer for an operation.
    ///
    /// For a group that looks far this is noted no sooner than for all that the
    /// operation is computed from. So where it is not noted, it is not for anything
    /// computed from there either, and [`ask_again`] need go no further.
    fn had_no_answer(&self, function: &mut Function, op: OpId) {
        function[op].quiet |= self.quiet() & (NEAR | noted_before(function, op));
        if let Some(block) = function[op].block {
            function[block].quiet &= function[op].quiet;
        }
    }

    /// The computation an operation is, when a group asked has a rule for
    /// it. Any other operation is passed over before anything is asked of it,
    /// its width least of all.
    fn asks_of(&self, function: &Function, op: OpId) -> Option<Opcode> {
        function[op].kind.opcode().filter(|opcode| {
            self.groups
                .iter()
                .any(|group| !group.rules(*opcode).is_empty())
        })
    }

    /// Whether a rule has an answer for an operation, which stays as it is.
    fn has_an_answer_for(&mut self, function: &mut Function, op: OpId) -> Result<bool, Stop> {
        let Some(opcode) = self.asks_of(function, op) else {
            return Ok(false);
        };
        let asked = (op, opcode);
        let mut builder = Builder::of(function, &mut self.kept, self.variables, asked)?;
        for rule in self.groups.iter().flat_map(|group| group.rules(opcode)) {
            let answer = rule(&mut builder, op)?;
            builder.take_back()?;
            if answer.is_some() {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Ask the rules for an operation, group after group and each group's in
    /// their order, and put the first answer in the operation's place. True if
    /// one answered.
    fn match_and_rewrite(
        &mut self,
        function: &mut Function,
        worklist: &mut Worklist,
        op: OpId,
    ) -> Result<bool, Stop> {
        if self.is_quiet(function[op].quiet) {
            return Ok(false);
        }
        let Some(opcode) = self.asks_of(function, op) else {
            return Ok(false);
        };
        let Some((made, answer)) = self.answer_for(function, (op, opcode))? else {
            self.had_no_answer(function, op);
            return Ok(false);
        };
        replace(function, worklist, op, &made, answer)?;
        Ok(true)
    }

    /// The first answer a rule has for an operation, and what was made for it.
    fn answer_for(
        &mut self,
        function: &mut Function,
        (op, opcode): (OpId, Opcode),
    ) -> Result<Option<(Made, ValueId)>, Stop> {
        let (result, quiet) = (function.result(op), function[op].quiet);
        let asked = (op, opcode);
        let mut builder = Builder::of(function, &mut self.kept, self.variables, asked)?;
        let groups = self.groups.iter().filter(|group| quiet & group.bit() == 0);
        for rule in groups.flat_map(|group| group.rules(opcode)) {
            let Some(answer) = rule(&mut builder, op)? else {
                builder.take_back()?;
                continue;
            };
            let Builder {
                function,
                made,
                kept,
                ..
            } = builder;
            if function[answer].ty != function[result].ty {
                return Err(Stop::NotRepeated(
                    "a rule answers with a value of another type",
                ));
            }
            kept.forget(function, result);
            return Ok(Some((made, answer)));
        }
        Ok(None)
    }

    /// The answer of the rules for an operation that was just made, and what was made for
    /// it. If there is none, that is noted.
    pub(crate) fn answer_when_made(
        &mut self,
        function: &mut Function,
        op: OpId,
    ) -> Result<Option<(Made, ValueId)>, Stop> {
        // From now on it matters what is given something else to read.
        function.changed.get_or_insert_default();
        let asked = self.asks_of(function, op).map(|opcode| (op, opcode));
        let answer = asked.map_or(Ok(None), |asked| self.answer_for(function, asked))?;
        if answer.is_none() {
            function[op].quiet = self.quiet() & NEAR;
        }
        Ok(answer)
    }

    /// Say that no rule has an answer for any operation of a block. Of the groups
    /// that look far only the operations themselves say so.
    pub(crate) fn is_done_with(&self, function: &mut Function, block: BlockId) {
        function[block].quiet = self.quiet() & NEAR;
    }
}

/// The groups that have no answer, as far as is noted, for anything that an
/// operation is computed from.
fn noted_before(function: &Function, op: OpId) -> u8 {
    let reads = function[op].operands.iter().copied();
    let there = reads.filter(|value| *value != ValueId::ERASED);
    let makers = there.filter_map(|value| function.maker(value));
    let computing = makers.filter(|maker| function[*maker].kind.opcode().is_some());
    computing.fold(u8::MAX, |noted, maker| noted & function[maker].quiet)
}

/// The computations that the rules of `simplify` were not asked of since they were made, or
/// since something that they read changed.
pub(crate) fn not_asked_yet(function: &Function) -> impl Iterator<Item = OpId> {
    let is_noted = |noted: u8| noted & Group::Simplify.bit() != 0;
    let changed = function.changed.iter().flatten().copied();
    let blocks = function.blocks_in_order();
    let blocks = blocks.filter(move |block| !is_noted(function[*block].quiet));
    let new = blocks.flat_map(|block| function.ops_of(block));
    let new = new.filter(move |op| !is_noted(function[*op].quiet));
    let is_computed = |op: &OpId| function[*op].kind.opcode().is_some();
    let all = changed.chain(new).filter(is_computed);
    all.filter(|op| function.is_in_a_block(*op))
}

/// Whether a rule of `groups` has an answer for some computation in the
/// function. Nothing is changed: what a rule builds on the way to its answer
/// is taken out again.
pub(crate) fn any_fits(function: &mut Function, groups: &[Group]) -> Result<bool, Stop> {
    // What the rules keep serves every operation asked, since none is changed.
    let mut apply = Apply::new(groups);
    for op in nested::walk(function, RegionId::TOP, false) {
        if apply.has_an_answer_for(function, op)? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Apply the rules of the groups asked all over the function until none
/// fits. True if any did.
pub(crate) fn run_rules(function: &mut Function, apply: &mut Apply) -> Result<bool, Stop> {
    if apply.rested == Some(function.changes) {
        return Ok(false);
    }
    // The function may have changed since something was kept of it.
    apply.kept.clear();
    ask_again(function);
    let mut worklist = Worklist::default();
    let any_fitted = one_pass(function, apply, &mut worklist)?;
    let mut fitted = any_fitted;
    while fitted {
        fitted = one_pass(function, apply, &mut worklist)?;
    }
    apply.rested = Some(function.changes);
    Ok(any_fitted)
}

/// Have the rules asked again of each computation that may look at one that was
/// given something else to read: those of [`NEAR`] at most [`REACH`] computations
/// after it, and the others of all that is computed from it.
fn ask_again(function: &mut Function) {
    let mut changed = function.changed.take().unwrap_or_default();
    let still_there = |op: &OpId| function.is_in_a_block(*op);
    let started = changed.drain(..).filter(still_there).map(|op| (op, 0));
    let mut waiting: SmallVec<[(OpId, usize); 16]> = started.collect();
    function.changed = Some(changed);
    while let Some((op, away)) = waiting.pop() {
        // If not, it is not for anything computed from this one: `had_no_answer`.
        let far_is_noted = function[op].quiet & !NEAR != 0;
        function.is_quiet_no_more(op, if away <= REACH { u8::MAX } else { !NEAR });
        // `is_equality` of the rules goes on through these as far as they go.
        let away = away + usize::from(!is_less_or_other_than_nothing(function, op));
        if away <= REACH || far_is_noted {
            let readers = function.readers(function.result(op));
            let computing = readers.filter(|reader| function[reader.op].kind.opcode().is_some());
            waiting.extend(computing.map(|reader| (reader.op, away)));
        }
    }
}

/// Whether an operation is `x - 0`, `0 - x`, `x ^ 0` or `0 ^ x`.
fn is_less_or_other_than_nothing(function: &Function, op: OpId) -> bool {
    let held = &function[op];
    let is_zero = |value: &ValueId| function.constant(*value) == Some(ZERO);
    (held.kind == IntSub || held.kind == IntXor) && held.operands.iter().any(is_zero)
}

/// Look at every operation a rule may have an answer for once, and at whatever
/// a change brings up again.
fn one_pass(
    function: &mut Function,
    apply: &mut Apply,
    worklist: &mut Worklist,
) -> Result<bool, Stop> {
    worklist.begin(function);
    let mut fitted = false;
    let mut turn = function.entry();
    while let Some(block) = turn {
        turn = function[block].next;
        if apply.is_quiet(function[block].quiet) {
            worklist.pass_over(block);
            continue;
        }
        // None in it will have an answer when it had its turn, or it is told of.
        function[block].quiet |= apply.quiet();
        worklist.enter(function, block);
        while let Some(op) = worklist.pop(function) {
            fitted |= apply.match_and_rewrite(function, worklist, op)?;
        }
    }
    Ok(fitted)
}

/// Put `answer`, and what was made for it, in the place of an operation, and on
/// the list whatever a rule may now have an answer for.
fn replace(
    function: &mut Function,
    worklist: &mut Worklist,
    op: OpId,
    made: &[OpId],
    answer: ValueId,
) -> Result<(), Stop> {
    // What was made goes before the operation, and is looked at in its turn.
    for new in made {
        function.insert_before(*new, op)?;
    }
    for new in made {
        worklist.push(function, *new);
    }
    // Whoever read the old result reads something new, and is looked at again.
    let old = function.result(op);
    for reader in function.readers(old) {
        worklist.push(function, reader.op);
    }
    function.replace_all_uses_with(old, answer);
    ask_again(function);
    // What only this operation read may now be dead or simpler. That is asked
    // while the operation still reads it.
    for index in 0..function[op].operands.len() {
        let operand = function[op].operands[index];
        if operand != ValueId::ERASED
            && function.has_one_reader(operand)
            && let Some(maker) = function.maker(operand)
        {
            worklist.push(function, maker);
        }
    }
    function.erase_op(op, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::Build;
    use ouro_core::Opcode::{IntAdd, IntAnd, IntNegative, IntOr};

    /// The groups that are still noted for each of a row of computations, each of
    /// the one before, when the first reads something else. It was `simplify` and
    /// `known_bits` for all. `kinds` are those of the computations, and each reads a
    /// zero besides.
    fn noted_still(kinds: &[Opcode]) -> Vec<u8> {
        let mut build = Build::new(&[32]);
        let block = build.block(&[0, 0]);
        let zero = build.constant(block, 0, 0);
        let mut row = vec![build.argument(block, 0)];
        for kind in kinds {
            let reads = [row[row.len() - 1], zero];
            row.push(build.op(block, *kind, &reads, 0));
        }
        let other = build.argument(block, 1);
        let mut function = build.done();
        let ops: Vec<OpId> = row
            .iter()
            .filter_map(|value| function.maker(*value))
            .collect();
        for op in &ops {
            function[*op].quiet = Group::Simplify.bit() | Group::KnownBits.bit();
        }
        function.changed = Some(Vec::new());
        function.set_operand(ops[0], 0, other);
        ask_again(&mut function);
        ops.iter().map(|op| function[*op].quiet).collect()
    }

    #[test]
    fn what_was_asked_when_it_was_made_is_asked_again_once_it_reads_something_else() {
        let mut build = Build::new(&[32]);
        let block = build.block(&[0, 0]);
        let zero = build.constant(block, 0, 0);
        let [x, y] = [0, 1].map(|index| build.argument(block, index));
        let mut function = build.done();
        let mut apply = Apply::new(&[Group::Simplify]);
        let ty = function[x].ty;
        let sum = function.make(IntAdd, &[x, y], ty);
        let answer = apply.answer_when_made(&mut function, sum).unwrap();
        assert!(answer.is_none());
        function.add_last(block, sum);
        // Nothing but x comes of it now.
        function.set_operand(sum, 1, zero);
        assert_eq!(run_rules(&mut function, &mut apply), Ok(true));
        assert!(!function.is_in_a_block(sum));
    }

    #[test]
    fn a_rule_that_looks_far_is_done_with_nothing_sooner_than_with_what_that_reads() {
        let mut build = Build::new(&[32]);
        let block = build.block(&[]);
        // No rule is asked of a number, so nothing is noted for it.
        let number = build.constant(block, 5, 0);
        let first = build.op(block, IntNegative, &[number], 0);
        let second = build.op(block, IntNegative, &[first], 0);
        let mut function = build.done();
        let [first, second] = [first, second].map(|value| function.maker(value).unwrap());
        let apply = Apply::new(&[Group::Simplify, Group::KnownBits]);
        let [near, both] = [Group::Simplify.bit(), apply.quiet()];
        function[block].quiet = both;
        apply.had_no_answer(&mut function, second);
        assert_eq!([function[second].quiet, function[block].quiet], [near; 2]);
        apply.had_no_answer(&mut function, first);
        apply.had_no_answer(&mut function, second);
        assert_eq!([first, second].map(|op| function[op].quiet), [both; 2]);
        // What is said of a whole block is no more than is known of each in it.
        apply.is_done_with(&mut function, block);
        assert_eq!(function[block].quiet, near);
    }

    #[test]
    fn mba_is_asked_again_when_it_may_use_more_variables() {
        let mut build = Build::new(&[32]);
        let block = build.block(&[0, 0]);
        let [x, y] = [0, 1].map(|index| build.argument(block, index));
        let [either, both] = [IntOr, IntAnd].map(|kind| build.op(block, kind, &[x, y], 0));
        let sum = build.op(block, IntAdd, &[either, both], 0);
        build.other(block, &[sum], &[]);
        let mut function = build.done();
        let fits = [1, 2].map(|variables| {
            let group = [Group::Mba { variables }];
            run_rules(&mut function, &mut Apply::new(&group))
        });
        assert_eq!(fits, [Ok(false), Ok(true)]);
    }

    #[test]
    fn the_rules_are_asked_again_as_far_as_they_look_back() {
        // Those of `known_bits` look back as far as there is something.
        let near = Group::Simplify.bit();
        assert_eq!(noted_still(&[IntNegative; 6]), [0, 0, 0, 0, near, near]);
        // What is less nothing is looked through.
        for first in [[IntNegative, IntSub, IntXor], [IntSub, IntSub, IntNegative]] {
            let kinds = [first, [IntNegative; 3]].concat();
            assert_eq!(noted_still(&kinds), [0; 6]);
        }
    }
}
