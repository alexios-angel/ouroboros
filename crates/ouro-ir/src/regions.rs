//! The clean-ups of how control flows through a function: `clean_regions` of
//! `passes/graph/simplify_regions.py`.
//!
//! Four steps, in the Python's order: erase the blocks nothing reaches, take
//! away what nothing live reads ([`crate::liveness`]), merge the blocks that
//! do the same thing ([`crate::merge_blocks`]), and drop the arguments that
//! every branch hands the same value.

use rustc_hash::{FxHashMap, FxHashSet};

use crate::dominance::walk;
use crate::function::{BlockId, Edge, Function, ValueId};
use crate::liveness::{Liveness, delete_dead};
use crate::merge_blocks::merge_identical_blocks;
use crate::{Host, Stop};

/// What [`clean_regions`] answers.
pub(crate) struct Cleaned {
    /// Whether anything changed. An argument nobody read may have gone
    /// without counting, as long as no operation went with it.
    pub changed: bool,
    /// Whether just that happened.
    pub uncounted: bool,
}

/// `clean_regions`: drop what cannot run or is never read, and merge blocks
/// that do the same.
pub(crate) fn clean_regions(function: &mut Function, host: &mut dyn Host) -> Result<Cleaned, Stop> {
    let mut changed = erase_unreachable_blocks(function)?;
    let live = Liveness::of(function)?;
    let deleted = delete_dead(function, &live)?;
    changed |= deleted.erased;
    // A merge may leave blocks alike that were not before, so this goes on
    // until a pass merges nothing.
    while merge_identical_blocks(function, host)? {
        changed = true;
    }
    changed |= drop_redundant_arguments(function)?;
    Ok(Cleaned {
        changed,
        uncounted: deleted.dropped && !changed,
    })
}

/// `erase_unreachable_blocks`: true if a block went.
pub(crate) fn erase_unreachable_blocks(function: &mut Function) -> Result<bool, Stop> {
    let Some(entry) = function.entry() else {
        return Ok(false);
    };
    if function[entry].next.is_none() {
        return Ok(false);
    }
    let reached = walk(function, entry).reached;
    let dead: Vec<BlockId> = function
        .blocks_in_order()
        .filter(|block| !reached[block.index()])
        .collect();
    // The dead blocks may read each other's values, so all leave the
    // function before any is erased.
    for block in &dead {
        function.detach_block(*block);
    }
    for block in &dead {
        function.erase_block(*block);
    }
    if function.erased_reads != 0 {
        return Err(Stop::NotRepeated(
            "a value of a block nothing reaches is still read",
        ));
    }
    Ok(!dead.is_empty())
}

/// `drop_redundant_arguments`: an argument that every way to its block hands
/// the same value is that value, and so are arguments that blocks hand one
/// another in a circle that only one value enters. True if one went.
fn drop_redundant_arguments(function: &mut Function) -> Result<bool, Stop> {
    let fed = handed_on(function)?;
    let same = one_value(&fed);
    let redundant: Vec<(ValueId, ValueId)> = fed
        .iter()
        .filter_map(|(argument, _)| Some((*argument, *same.get(argument)?)))
        .filter(|(argument, value)| argument != value)
        .collect();
    for (argument, value) in &redundant {
        function.replace_all_uses_with(*argument, *value);
    }
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    for block in blocks {
        for index in (0..function[block].args.len()).rev() {
            let argument = function[block].args[index];
            if same.get(&argument).is_none_or(|value| *value == argument) {
                continue;
            }
            function.erase_arg(argument, true)?;
            for edge in function.predecessors(block)? {
                let mut handed = function.edge_operands(edge)?;
                handed.remove(index);
                function.assign(edge, &handed)?;
            }
        }
    }
    Ok(!redundant.is_empty())
}

/// What each argument is handed, a value for each way to its block, where all
/// of the ways are branches.
fn handed_on(function: &Function) -> Result<Vec<(ValueId, Vec<ValueId>)>, Stop> {
    let mut fed = Vec::new();
    for block in function.blocks_in_order() {
        if function[block].args.is_empty() {
            continue;
        }
        let edges = function.predecessors(block)?;
        let branches = |edge: &Edge| function.is_branch(function[edge.source].last_op);
        if edges.is_empty() || !edges.iter().all(branches) {
            continue;
        }
        let mut handed = Vec::with_capacity(edges.len());
        for edge in edges {
            handed.push(function.edge_operands(edge)?);
        }
        for (index, argument) in function[block].args.iter().enumerate() {
            let values: Option<Vec<ValueId>> = handed
                .iter()
                .map(|operands| operands.get(index).copied())
                .collect();
            fed.push((
                *argument,
                values.ok_or(Stop::NotRepeated(
                    "an edge hands on fewer values than its block takes",
                ))?,
            ));
        }
    }
    Ok(fed)
}

/// `_one_value`: the one value each argument has on every way to it, by what
/// it is handed, and itself where there are more. One that nothing is handed
/// yet is taken to be like the others.
fn one_value(fed: &[(ValueId, Vec<ValueId>)]) -> FxHashMap<ValueId, ValueId> {
    let arguments: FxHashSet<ValueId> = fed.iter().map(|(argument, _)| *argument).collect();
    let mut same: FxHashMap<ValueId, ValueId> = FxHashMap::default();
    let mut changed = true;
    while changed {
        changed = false;
        for (argument, handed) in fed {
            if same.get(argument) == Some(argument) {
                continue;
            }
            let mut found = handed.iter().filter_map(|value| match same.get(value) {
                Some(known) => Some(*known),
                None => (!arguments.contains(value)).then_some(*value),
            });
            let Some(first) = found.next() else {
                continue;
            };
            let value = if found.all(|other| other == first) {
                first
            } else {
                *argument
            };
            changed |= same.insert(*argument, value) != Some(value);
        }
    }
    same
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use ouro_core::Opcode::{self, IntAdd};

    /// A host nobody should have to ask in these tests.
    struct Unasked;

    impl Host for Unasked {
        fn evaluate(
            &mut self,
            _: Opcode,
            _: &[crate::Number],
            _: &[u32],
            _: u32,
        ) -> Result<Option<crate::Number>, Stop> {
            Err(Stop::NotRepeated("no computation is folded in this test"))
        }

        fn extras(&mut self, _: u32) -> Result<u32, Stop> {
            Ok(0)
        }
    }

    #[test]
    fn a_block_nothing_reaches_goes_with_what_it_handed_on() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let join = build.block(&[0]);
        let orphan = build.block(&[]);
        build.branch(entry, join, &[x]);
        let taken = build.argument(join, 0);
        build.other(join, &[taken], &[]);
        let sum = build.op(orphan, IntAdd, &[x, x], 0);
        build.branch(orphan, join, &[sum]);
        let mut function = build.done();

        let cleaned = clean_regions(&mut function, &mut Unasked).unwrap();
        assert!(cleaned.changed && !cleaned.uncounted);
        // With the orphan gone one branch is left, and what it hands over is
        // read where the argument was.
        assert_eq!(text(&function), ["^0(v0): br() -> ^1", "^1(): other0(v0)"]);

        let again = clean_regions(&mut function, &mut Unasked).unwrap();
        assert!(!again.changed && !again.uncounted);
    }

    #[test]
    fn an_argument_handed_two_values_stays() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 0, 1]);
        let (x, y, flag) = (
            build.argument(entry, 0),
            build.argument(entry, 1),
            build.argument(entry, 2),
        );
        let left = build.block(&[]);
        let right = build.block(&[]);
        let join = build.block(&[0, 0]);
        build.split(entry, flag, (left, &[]), (right, &[]));
        build.other(left, &[x], &[join]);
        build.branch(right, join, &[x, y]);
        let (first, second) = (build.argument(join, 0), build.argument(join, 1));
        build.other(join, &[first, second], &[]);
        let mut function = build.done();
        let before = text(&function);

        // One way into the join is no branch, so nobody knows what it hands on.
        let cleaned = clean_regions(&mut function, &mut Unasked).unwrap();
        assert!(!cleaned.changed && !cleaned.uncounted);
        assert_eq!(text(&function), before);
    }

    /// A loop of two blocks that changes the places of the two values it
    /// carries, which are the ones `entering` names, as it is after cleaning.
    fn swapping_loop(entering: [usize; 2]) -> Vec<String> {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 0, 1]);
        let flag = build.argument(entry, 2);
        let head = build.block(&[0, 0]);
        let tail = build.block(&[0, 0]);
        let out = build.block(&[]);
        let handed = entering.map(|place| build.argument(entry, place));
        build.branch(entry, head, &handed);
        let (a, b) = (build.argument(head, 0), build.argument(head, 1));
        build.split(head, flag, (tail, &[a, b]), (out, &[]));
        let (c, d) = (build.argument(tail, 0), build.argument(tail, 1));
        build.branch(tail, head, &[d, c]);
        build.other(out, &[a, b], &[]);
        let mut function = build.done();
        clean_regions(&mut function, &mut Unasked).unwrap();
        text(&function)
    }

    #[test]
    fn what_goes_round_a_loop_is_the_one_value_that_enters() {
        let one = swapping_loop([0, 0]);
        assert_eq!(one.last().unwrap(), "^3(): other0(v0, v0)");
        assert!(one[1].starts_with("^1():"), "{one:?}");
        // Two values enter, so each place holds now the one and now the other.
        let two = swapping_loop([0, 1]);
        assert!(two[1].starts_with("^1(v3, v4):"), "{two:?}");
    }

    #[test]
    fn an_argument_nobody_reads_goes_uncounted() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let join = build.block(&[0]);
        build.branch(entry, join, &[x]);
        build.other(join, &[], &[]);
        let mut function = build.done();

        let cleaned = clean_regions(&mut function, &mut Unasked).unwrap();
        assert!(!cleaned.changed && cleaned.uncounted);
        assert_eq!(text(&function), ["^0(v0): br() -> ^1", "^1(): other0()"]);
    }
}
