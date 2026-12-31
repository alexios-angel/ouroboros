//! How the rules are applied all over a function.
//!
//! The order of work is part of the answer, because every change moves
//! readers about in their lists: which operation is looked at next, what a
//! replacement puts on the list, and in what order.

use smallvec::SmallVec;

use crate::function::{BlockId, Function, OpId, RegionId, ValueId};
use crate::worklist::Worklist;
use crate::{Group, Stop, known_bits, mba, nested};
use ouro_core::Opcode::{self, IntSub, IntXor};
use ouro_core::number::{Number, ZERO, mask};

/// How many computations back a rule may look at what is read, when its group
/// has a bit in [`Op::quiet`]: at what is read by the maker of an operand of the
/// maker of an operand of the maker of an operand of the one it is given.
const REACH: usize = 3;

impl Group {
    /// The bit of the group in [`Op::quiet`]. The rules of `known_bits` and
    /// `mba` look back further than [`REACH`], so theirs is none.
    const fn bit(self) -> u8 {
        match self {
            Self::Simplify => 1,
            Self::DoublePrec => 2,
            Self::KnownBits | Self::Mba { .. } => 0,
        }
    }
}

/// What rules have worked out about the function as it stands, for the next
/// rule that asks. Each group keeps its own.
#[derive(Default)]
pub(crate) struct Kept {
    /// What the rules of `known_bits` keep.
    pub bits: known_bits::Kept,
    /// What the rule of `mba` keeps.
    pub shapes: mba::Kept,
}

impl Kept {
    /// Forget what is about the function, which is another now.
    fn clear(&mut self) {
        self.bits.clear();
        self.shapes.clear();
    }

    /// Forget what was worked out from a value, whose readers are to read another.
    fn forget(&mut self, function: &Function, value: ValueId) {
        self.bits.forget(function, value);
        self.shapes.clear();
    }
}

/// What a rule answers: a value to stand in for the computation, or nothing.
pub(crate) type Answer = Result<Option<ValueId>, Stop>;

/// The operations a rule made for its answer, in the order it made them.
type Made = SmallVec<[OpId; 4]>;

/// One rule.
pub(crate) type Rule = fn(&mut Builder<'_>, OpId) -> Answer;

/// Makes the operations a rule's answer is built from.
pub(crate) struct Builder<'a> {
    pub function: &'a mut Function,
    /// The computation being rewritten.
    pub opcode: Opcode,
    /// Its width in bytes.
    pub size: u32,
    /// What was made, in the order it was made.
    pub made: Made,
    /// What the rules keep for as long as the function stays as it is.
    pub kept: &'a mut Kept,
    /// The most variables an expression may have. Only the rule of the group
    /// `mba` reads it.
    pub variables: usize,
}

impl<'a> Builder<'a> {
    /// The one builder that serves every rule asked of an operation.
    fn of(
        function: &'a mut Function,
        kept: &'a mut Kept,
        variables: usize,
        (op, opcode): (OpId, Opcode),
    ) -> Result<Self, Stop> {
        let size = function.size_of(function.result(op))?;
        Ok(Self {
            function,
            opcode,
            size,
            made: Made::new(),
            kept,
            variables,
        })
    }

    /// A constant as wide as the computation.
    pub(crate) fn constant(&mut self, value: Number) -> ValueId {
        self.constant_of(value, self.size)
    }

    /// A constant of the low `size` bytes of a number. One wider than a number
    /// is the number as it is, so whoever asks for one sees to it that nothing
    /// went round at 512 bits.
    pub(crate) fn constant_of(&mut self, value: Number, size: u32) -> ValueId {
        let value = mask(size).map_or(value, |mask| value & mask);
        let ty = self.function.int_type(size);
        let made = self.function.make_constant(ty, value);
        self.made.push(made);
        self.function.result(made)
    }

    /// A computation as wide as the one being rewritten.
    pub(crate) fn op(&mut self, opcode: Opcode, inputs: &[ValueId]) -> ValueId {
        self.op_of(opcode, inputs, self.size)
    }

    /// A computation `size` bytes wide.
    pub(crate) fn op_of(&mut self, opcode: Opcode, inputs: &[ValueId], size: u32) -> ValueId {
        let ty = self.function.int_type(size);
        let made = self.function.make(opcode, inputs, ty);
        self.made.push(made);
        self.function.result(made)
    }

    /// Take out again what a rule built and then gave up on, or built on the
    /// way to an answer nobody takes: each lets go of what it reads, the last
    /// made first.
    fn take_back(&mut self) -> Result<(), Stop> {
        while let Some(made) = self.made.pop() {
            self.function.erase_op(made, false)?;
        }
        Ok(())
    }
}

/// The groups whose rules are asked, and what those rules keep.
pub(crate) struct Apply {
    /// The groups, in the order their rules are asked.
    groups: SmallVec<[Group; 4]>,
    /// What the group `mba` was told, if it is one of them.
    variables: usize,
    kept: Kept,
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
            function[op].quiet |= self.quiet();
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

    /// Put an operation that was just made last in a block, or what the rules
    /// make of it. Gives the value it comes to.
    ///
    /// Nobody reads it yet, so this takes much less than to put it there and
    /// have [`run_rules`] find it.
    pub(crate) fn add_last(
        &mut self,
        function: &mut Function,
        block: BlockId,
        op: OpId,
    ) -> Result<ValueId, Stop> {
        // From now on it matters what is given something else to read.
        function.changed.get_or_insert_default();
        let result = function.result(op);
        let Some(opcode) = self.asks_of(function, op) else {
            function.add_last(block, op);
            return Ok(result);
        };
        let Some((made, mut answer)) = self.answer_for(function, (op, opcode))? else {
            function.add_last(block, op);
            function[op].quiet = self.quiet();
            return Ok(result);
        };
        // Only others that were made for the same answer may read it.
        function.replace_all_uses_with(result, answer);
        function.erase_op(op, true)?;
        for new in made {
            let comes_to = self.add_last(function, block, new)?;
            if function.result(new) == answer {
                answer = comes_to;
            }
        }
        Ok(answer)
    }

    /// Say that no rule has an answer for any operation of a block.
    pub(crate) fn is_done_with(&self, function: &mut Function, block: BlockId) {
        function[block].quiet = self.quiet();
    }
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
/// given something else to read: at most [`REACH`] computations after it.
fn ask_again(function: &mut Function) {
    let mut changed = function.changed.take().unwrap_or_default();
    let still_there = |op: &OpId| function.is_in_a_block(*op);
    let started = changed.drain(..).filter(still_there).map(|op| (op, 0));
    let mut waiting: SmallVec<[(OpId, usize); 16]> = started.collect();
    function.changed = Some(changed);
    while let Some((op, away)) = waiting.pop() {
        function.is_quiet_no_more(op);
        // `is_equality` of the rules goes on through these as far as they go.
        let away = away + usize::from(!is_less_or_other_than_nothing(function, op));
        if away <= REACH {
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
    use ouro_core::Opcode::{IntAdd, IntNegative};

    /// Which of a row of computations, each of the one before, the rules are asked
    /// of again when the first reads something else. `kinds` are those of the
    /// computations, and each reads a zero besides.
    fn asked_again(kinds: &[Opcode]) -> Vec<bool> {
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
            function[*op].quiet = Group::Simplify.bit();
        }
        function.changed = Some(Vec::new());
        function.set_operand(ops[0], 0, other);
        ask_again(&mut function);
        ops.iter().map(|op| function[*op].quiet == 0).collect()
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
        let made = apply.add_last(&mut function, block, sum).unwrap();
        assert_eq!(made, function.result(sum));
        // Nothing but x comes of it now.
        function.set_operand(sum, 1, zero);
        assert_eq!(run_rules(&mut function, &mut apply), Ok(true));
        assert!(!function.is_in_a_block(sum));
    }

    #[test]
    fn the_rules_are_asked_again_as_far_as_they_look_back() {
        let far = |kinds: &[Opcode]| asked_again(kinds).iter().filter(|asked| **asked).count();
        assert_eq!(
            asked_again(&[IntNegative; 6]),
            [true, true, true, true, false, false]
        );
        // What is less nothing is looked through.
        assert_eq!(
            far(&[
                IntNegative,
                IntSub,
                IntXor,
                IntNegative,
                IntNegative,
                IntNegative
            ]),
            6
        );
        assert_eq!(
            far(&[
                IntSub,
                IntSub,
                IntNegative,
                IntNegative,
                IntNegative,
                IntNegative
            ]),
            6
        );
    }
}
