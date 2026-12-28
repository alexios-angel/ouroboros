//! How the rules are applied all over a function.
//!
//! The order of work is part of the answer, because every change moves
//! readers about in their lists: which operation is looked at next, what a
//! replacement puts on the list, and in what order.

use smallvec::SmallVec;

use crate::function::{Function, OpId, RegionId, ValueId};
use crate::worklist::Worklist;
use crate::{Group, Stop, known_bits, mba, nested};
use ouro_core::Opcode;
use ouro_core::number::{Number, mask};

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
}

/// Makes the operations a rule's answer is built from.
pub(crate) struct Builder<'a> {
    pub function: &'a mut Function,
    /// The computation being rewritten.
    pub opcode: Opcode,
    /// Its width in bytes.
    pub size: u32,
    /// What was made, in the order it was made.
    pub made: SmallVec<[OpId; 4]>,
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
            made: SmallVec::new(),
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
        let Some(opcode) = self.asks_of(function, op) else {
            return Ok(false);
        };
        let result = function.result(op);
        let asked = (op, opcode);
        let mut builder = Builder::of(function, &mut self.kept, self.variables, asked)?;
        for rule in self.groups.iter().flat_map(|group| group.rules(opcode)) {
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
            replace(function, worklist, op, &made, answer)?;
            kept.clear();
            return Ok(true);
        }
        Ok(false)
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
    // The function may have changed since something was kept of it.
    apply.kept.clear();
    let mut worklist = Worklist::default();
    let any_fitted = one_pass(function, apply, &mut worklist)?;
    let mut fitted = any_fitted;
    while fitted {
        fitted = one_pass(function, apply, &mut worklist)?;
    }
    Ok(any_fitted)
}

/// Look at every operation once, and at whatever a change brings up again.
fn one_pass(
    function: &mut Function,
    apply: &mut Apply,
    worklist: &mut Worklist,
) -> Result<bool, Stop> {
    put_every_operation_on(function, worklist);
    let mut fitted = false;
    while let Some(op) = worklist.pop() {
        fitted |= apply.match_and_rewrite(function, worklist, op)?;
    }
    Ok(fitted)
}

/// Put every operation on the list, from the last of the last block back to
/// the first of the first, so that the first is taken off first.
fn put_every_operation_on(function: &Function, worklist: &mut Worklist) {
    let mut block = function[RegionId::TOP].last_block;
    while let Some(at) = block {
        let mut op = function[at].last_op;
        while let Some(found) = op {
            worklist.push(found);
            op = function[found].prev;
        }
        block = function[at].prev;
    }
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
        worklist.push(*new);
    }
    // Whoever read the old result reads something new, and is looked at again.
    let old = function.result(op);
    for reader in function.readers(old) {
        worklist.push(reader.op);
    }
    function.replace_all_uses_with(old, answer);
    // What only this operation read may now be dead or simpler. That is asked
    // while the operation still reads it.
    for index in 0..function[op].operands.len() {
        let operand = function[op].operands[index];
        if operand != ValueId::ERASED
            && function.has_one_reader(operand)
            && let Some(maker) = function.maker(operand)
        {
            worklist.push(maker);
        }
    }
    worklist.remove(op);
    function.erase_op(op, true)
}
