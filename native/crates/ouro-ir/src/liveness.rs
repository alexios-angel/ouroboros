//! What something with an effect depends on, and the taking away of the
//! rest: `_Liveness` and `_delete_dead` of `passes/simplify_regions.py`.
//!
//! An operation is live when it ends a block, when it does something besides
//! making its results, or when something live reads one of them. What a
//! branch hands on to a block's argument is read only if that argument is
//! live.

use crate::Stop;
use crate::dominance::{Walk, walk};
use crate::function::{BlockId, Def, Edge, Function, OpId, Operands, ValueId};

/// The operations and block arguments that are live.
pub(crate) struct Liveness {
    /// Whether an operation is live, by its number.
    ops: Vec<bool>,
    /// Whether a block's argument is live, by the number of the value.
    arguments: Vec<bool>,
}

impl Liveness {
    /// Find what is live in a function as it stands.
    pub(crate) fn of(function: &Function) -> Result<Self, Stop> {
        let live = Self {
            ops: vec![false; function.ops.len()],
            arguments: vec![false; function.values.len()],
        };
        let Some(entry) = function.first_block else {
            return Ok(live);
        };
        let Walk {
            postorder, reached, ..
        } = walk(function, entry);
        let mut marking = Marking {
            function,
            reached,
            entry,
            live,
            work: Vec::new(),
            waiting: Vec::new(),
        };
        marking.roots(&postorder);
        // Each thing found live passes the word to what it reads, once.
        // Marking only ever adds, so any order of work ends with the same set.
        loop {
            if let Some(op) = marking.work.pop() {
                marking.operation(op)?;
            } else if let Some(argument) = marking.waiting.pop() {
                marking.argument(argument)?;
            } else {
                return Ok(marking.live);
            }
        }
    }

    fn has_op(&self, op: OpId) -> bool {
        self.ops[op.index()]
    }

    fn has_argument(&self, argument: ValueId) -> bool {
        self.arguments[argument.index()]
    }
}

/// The finding of what is live, while it is under way.
struct Marking<'a> {
    function: &'a Function,
    /// Whether a block can be reached, by its number.
    reached: Vec<bool>,
    entry: BlockId,
    live: Liveness,
    /// What was found live and has not yet passed the word on.
    work: Vec<OpId>,
    waiting: Vec<ValueId>,
}

impl Marking<'_> {
    /// `_live`.
    fn mark(&mut self, op: OpId) {
        if !std::mem::replace(&mut self.live.ops[op.index()], true) {
            self.work.push(op);
        }
    }

    /// `_handed`.
    fn hand(&mut self, argument: ValueId) {
        if !std::mem::replace(&mut self.live.arguments[argument.index()], true) {
            self.waiting.push(argument);
        }
    }

    /// `_roots`: mark what is live whatever reads it, in every block that can
    /// be reached.
    fn roots(&mut self, reachable: &[BlockId]) {
        let function = self.function;
        for block in reachable {
            for op in function.ops_of(*block) {
                let facts = function.facts(op);
                if facts.ends {
                    self.mark(op);
                    if facts.hands == 0 {
                        // What an ending the crate knows nothing more of hands
                        // on cannot be told apart, so all it leads to is read.
                        for successor in &function[op].successors {
                            for argument in &function[*successor].args {
                                self.hand(*argument);
                            }
                        }
                    }
                } else if !facts.dead_unread {
                    self.mark(op);
                }
            }
        }
    }

    /// `_read`: something live reads `value`.
    fn read(&mut self, value: ValueId) -> Result<(), Stop> {
        if value == ValueId::ERASED {
            return Err(Stop::NotRepeated(
                "something live reads a value that was erased",
            ));
        }
        match self.function[value].def {
            // The arguments of the first block are handed over by nobody.
            Def::Argument { block, .. } => {
                if self.reached[block.index()] && block != self.entry {
                    self.hand(value);
                }
            }
            Def::Result { op, .. } => {
                let in_reach = self.function[op]
                    .block
                    .is_some_and(|block| self.reached[block.index()]);
                if in_reach {
                    self.mark(op);
                }
            }
        }
        Ok(())
    }

    /// `_operation`: a live operation reads its operands, but for those a
    /// branch hands on. Those are its last, and wait for the argument each
    /// goes to.
    fn operation(&mut self, op: OpId) -> Result<(), Stop> {
        let function = self.function;
        let operands = &function[op].operands;
        let handed_on: usize = function
            .handed(op)
            .map_or(0, |spans| spans.iter().map(|(_, count)| count).sum());
        let own = operands
            .len()
            .checked_sub(handed_on)
            .ok_or(Stop::NotRepeated(
                "a branch that says it hands more than it reads",
            ))?;
        for value in &operands[..own] {
            self.read(*value)?;
        }
        Ok(())
    }

    /// `_argument`: a live argument reads what every live branch into its
    /// block hands it.
    fn argument(&mut self, argument: ValueId) -> Result<(), Stop> {
        let function = self.function;
        let Def::Argument { block, index } = function[argument].def else {
            return Err(Stop::NotRepeated("a result waits where only arguments do"));
        };
        for branch in function.branches_to(block) {
            let Some(spans) = function.handed(branch.op) else {
                continue;
            };
            if !self.live.has_op(branch.op) {
                continue;
            }
            let too_few = Stop::NotRepeated("a branch hands on fewer values than its block takes");
            let (first, count) = *spans.get(branch.index as usize).ok_or(too_few.clone())?;
            if index as usize >= count {
                return Err(too_few);
            }
            let value = *function[branch.op]
                .operands
                .get(first + index as usize)
                .ok_or(too_few)?;
            self.read(value)?;
        }
        Ok(())
    }
}

/// What [`delete_dead`] took away.
pub(crate) struct Deleted {
    /// Whether an operation went.
    pub erased: bool,
    /// Whether a block's argument went: `live.dropped`.
    pub dropped: bool,
}

/// `_delete_dead`: take away every operation and every block's argument that
/// is not live.
pub(crate) fn delete_dead(function: &mut Function, live: &Liveness) -> Result<Deleted, Stop> {
    let mut deleted = Deleted {
        erased: false,
        dropped: false,
    };
    let Some(entry) = function.first_block else {
        return Ok(deleted);
    };
    let alone = function[entry].next.is_none();
    for block in walk(function, entry).postorder {
        if !alone && function.is_branch(function[block].last_op) {
            // A branch stops handing on what the block it leads to no longer takes.
            for index in (0..function.successors(block).len()).rev() {
                keep_what_is_taken(
                    function,
                    live,
                    Edge {
                        source: block,
                        index,
                    },
                )?;
            }
        }
        let mut at = function[block].last_op;
        while let Some(op) = at {
            at = function[op].prev;
            if !live.has_op(op) {
                deleted.erased = true;
                function.erase_op(op, false)?;
            }
        }
    }
    let rest: Vec<BlockId> = function.blocks_in_order().skip(1).collect();
    for block in rest {
        for argument in function[block].args.clone().into_iter().rev() {
            if !live.has_argument(argument) {
                function.erase_arg(argument, false)?;
                deleted.dropped = true;
            }
        }
    }
    if function.erased_reads != 0 {
        return Err(Stop::NotRepeated("something live reads what is not"));
    }
    Ok(deleted)
}

/// Have an edge hand on only the values whose arguments are live.
fn keep_what_is_taken(function: &mut Function, live: &Liveness, edge: Edge) -> Result<(), Stop> {
    let successor = function.successor(edge)?;
    let handed = function.edge_operands(edge)?;
    let arguments = &function[successor].args;
    if handed.len() != arguments.len() {
        return Err(Stop::NotRepeated(
            "an edge hands on other than its block takes",
        ));
    }
    let kept: Operands = handed
        .iter()
        .zip(arguments)
        .filter(|(_, argument)| live.has_argument(**argument))
        .map(|(operand, _)| *operand)
        .collect();
    if kept.len() != arguments.len() {
        function.assign(edge, &kept)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use crate::kinds::LOAD;
    use crate::kinds::opcode::INT_ADD;

    #[test]
    fn what_nothing_with_an_effect_reads_goes() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let join = build.block(&[0, 0]);
        let (used, unused) = (build.argument(join, 0), build.argument(join, 1));
        let sum = build.op(entry, INT_ADD, &[x, x], 0);
        let dead = build.op(entry, INT_ADD, &[sum, x], 0);
        build.branch(entry, join, &[sum, dead]);
        build.op(join, INT_ADD, &[unused, unused], 0);
        // A read of memory is kept whoever reads it: dropping it is not this step's.
        build.op(join, LOAD, &[used], 0);
        build.other(join, &[], &[]);
        let mut function = build.done();

        let live = Liveness::of(&function).unwrap();
        let deleted = delete_dead(&mut function, &live).unwrap();
        assert!(deleted.erased && deleted.dropped);
        assert_eq!(
            text(&function),
            [
                "^0(v0): v3 = INT_ADD(v0, v0); br(v3) -> ^1",
                "^1(v1): v6 = load(v1); other0()",
            ]
        );
    }

    #[test]
    fn an_argument_alone_may_go_without_an_operation() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let join = build.block(&[0]);
        build.branch(entry, join, &[x]);
        build.other(join, &[], &[]);
        let mut function = build.done();

        let live = Liveness::of(&function).unwrap();
        let deleted = delete_dead(&mut function, &live).unwrap();
        assert!(!deleted.erased && deleted.dropped);
        assert_eq!(text(&function), ["^0(v0): br() -> ^1", "^1(): other0()"]);
    }

    #[test]
    fn what_an_unknown_ending_leads_to_keeps_its_arguments() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let next = build.block(&[0]);
        build.other(entry, &[x], &[next]);
        build.other(next, &[], &[]);
        let mut function = build.done();

        let live = Liveness::of(&function).unwrap();
        let deleted = delete_dead(&mut function, &live).unwrap();
        assert!(!deleted.erased && !deleted.dropped);
    }
}
