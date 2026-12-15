//! How the rules are applied all over a function: `run_rules` of
//! `passes/rules.py`, which runs on xDSL's pattern rewriter
//! (`xdsl/pattern_rewriter.py`).
//!
//! The order of work is part of the answer, because every change moves
//! readers about in their lists. So this repeats xDSL to the operation: which
//! is looked at next, what a replacement puts on the list, and in what order.

use smallvec::SmallVec;

use crate::function::{Function, OpId, ValueId};
use crate::kinds::{CONST, Kind};
use crate::rules;
use crate::worklist::Worklist;
use crate::{Host, Stop};

/// All ones, `size` bytes wide: `_mask` of `passes/simplify.py`. None when
/// that is more than the 128 bits a constant is held in, and so more than
/// any constant there is.
pub(crate) fn mask(size: u32) -> Option<u128> {
    match size {
        0..16 => Some((1 << (8 * size)) - 1),
        16 => Some(u128::MAX),
        _ => None,
    }
}

/// Makes the operations a rule's answer is built from: `Builder` of
/// `passes/rules.py`.
pub(crate) struct Builder<'a> {
    pub function: &'a mut Function,
    pub host: &'a mut dyn Host,
    /// The width in bytes of the computation being rewritten.
    pub size: u32,
    /// What was made, in the order it was made.
    pub made: SmallVec<[OpId; 4]>,
}

impl Builder<'_> {
    /// `b.const(value)`: a constant as wide as the computation.
    pub(crate) fn constant(&mut self, value: u128) -> Result<ValueId, Stop> {
        self.constant_of(value, self.size)
    }

    /// `b.const(value, size)`: `ConstOp.of`, which keeps the low `size` bytes.
    pub(crate) fn constant_of(&mut self, value: u128, size: u32) -> Result<ValueId, Stop> {
        let mask = mask(size).ok_or(Stop::NotRepeated("a constant wider than 128 bits is made"))?;
        let ty = self.function.int_type(size);
        let made = self.function.make(CONST, &[], ty, value & mask);
        self.made.push(made);
        Ok(self.function.result(made))
    }

    /// `b.op(name, *inputs)`: a computation as wide as the one being rewritten.
    pub(crate) fn op(&mut self, kind: Kind, inputs: &[ValueId]) -> ValueId {
        let ty = self.function.int_type(self.size);
        let made = self.function.make(kind, inputs, ty, 0);
        self.made.push(made);
        self.function.result(made)
    }
}

/// Apply the rules all over the function until none fits. True if any did.
/// `PatternRewriteWalker.rewrite_region`, with `apply_recursively`.
pub(crate) fn run_rules(function: &mut Function, host: &mut dyn Host) -> Result<bool, Stop> {
    let mut worklist = Worklist::default();
    let any_fitted = one_pass(function, host, &mut worklist)?;
    let mut fitted = any_fitted;
    while fitted {
        fitted = one_pass(function, host, &mut worklist)?;
    }
    Ok(any_fitted)
}

/// Look at every operation once, and at whatever a change brings up again.
fn one_pass(
    function: &mut Function,
    host: &mut dyn Host,
    worklist: &mut Worklist,
) -> Result<bool, Stop> {
    put_every_operation_on(function, worklist);
    let mut fitted = false;
    while let Some(op) = worklist.pop() {
        fitted |= apply(function, host, worklist, op)?;
    }
    Ok(fitted)
}

/// `_populate_worklist`: from the last operation of the last block back to
/// the first of the first, so that the first is taken off first.
fn put_every_operation_on(function: &Function, worklist: &mut Worklist) {
    let mut block = function.last_block;
    while let Some(at) = block {
        let mut op = function[at].last_op;
        while let Some(found) = op {
            worklist.push(found);
            op = function[found].prev;
        }
        block = function[at].prev;
    }
}

/// `_Apply.match_and_rewrite`: ask the rules of an operation's class in their
/// order, and put the first answer in the operation's place. True if one
/// answered.
fn apply(
    function: &mut Function,
    host: &mut dyn Host,
    worklist: &mut Worklist,
    op: OpId,
) -> Result<bool, Stop> {
    let rules = rules::of(function[op].kind);
    if rules.is_empty() {
        return Ok(false);
    }
    let result = function.result(op);
    let size = function.size_of(result)?;
    let mut builder = Builder {
        function,
        host,
        size,
        made: SmallVec::new(),
    };
    for rule in rules {
        let Some(answer) = (rule.apply)(&mut builder, op)? else {
            // What a rule built and then gave up on lets go of what it reads,
            // the last made first.
            while let Some(made) = builder.made.pop() {
                builder.function.erase_op(made, false)?;
            }
            continue;
        };
        let function = builder.function;
        if function[answer].ty != function[result].ty {
            return Err(Stop::NotRepeated(
                "a rule answers with a value of another type",
            ));
        }
        replace(function, worklist, op, &builder.made, answer)?;
        return Ok(true);
    }
    Ok(false)
}

/// `PatternRewriter.replace(op, made, [answer])`, with what the walker's
/// handlers put on the list along the way.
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
    // `_add_operands_to_worklist`: what only this operation read may now be
    // dead or simpler, and is asked while the operation still reads it.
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_mask_is_all_ones_of_its_width() {
        assert_eq!(mask(0), Some(0));
        assert_eq!(mask(1), Some(0xff));
        assert_eq!(mask(4), Some(0xffff_ffff));
        assert_eq!(mask(16), Some(u128::MAX));
        assert_eq!(mask(17), None);
    }
}
