//! The clean-ups of how control flows through a function: `clean_regions` of
//! `passes/simplify_regions.py`.
//!
//! Four steps, in the Python's order: erase the blocks nothing reaches, take
//! away what nothing live reads ([`crate::liveness`]), merge the blocks that
//! do the same thing ([`crate::merge_blocks`]), and drop the arguments that
//! every branch hands the same value.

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
    let Some(entry) = function.first_block else {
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

/// `_drop_redundant_arguments_in`: an argument that every branch into its
/// block hands the same value is that value. True if one went.
fn drop_redundant_arguments(function: &mut Function) -> Result<bool, Stop> {
    let mut changed = false;
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    for block in blocks {
        let edges = function.predecessors(block)?;
        let mut redundant: Vec<usize> = Vec::new();
        let arguments = function[block].args.clone();
        for (index, argument) in arguments.into_iter().enumerate() {
            // Asked anew for each argument: replacing the one before may have
            // changed what an edge hands this one.
            if let Some(common) = handed_by_every_edge(function, &edges, index)? {
                redundant.push(index);
                function.replace_all_uses_with(argument, common);
            }
        }
        for index in redundant.iter().rev() {
            let argument = function[block].args[*index];
            function.erase_arg(argument, true)?;
            for edge in function.predecessors(block)? {
                let mut handed = function.edge_operands(edge)?;
                if *index >= handed.len() {
                    return Err(Stop::NotRepeated(
                        "an edge hands on fewer values than its block takes",
                    ));
                }
                handed.remove(*index);
                function.assign(edge, &handed)?;
            }
        }
        changed |= !redundant.is_empty();
    }
    Ok(changed)
}

/// The one value every edge hands on at place `index`, if they are branches
/// all and there is one such value.
fn handed_by_every_edge(
    function: &Function,
    edges: &[Edge],
    index: usize,
) -> Result<Option<ValueId>, Stop> {
    let mut common = None;
    for edge in edges {
        if !function.is_branch(function[edge.source].last_op) {
            return Ok(None);
        }
        let handed = *function
            .edge_operands(*edge)?
            .get(index)
            .ok_or(Stop::NotRepeated(
                "an edge hands on fewer values than its block takes",
            ))?;
        match common {
            None => common = Some(handed),
            Some(found) if found != handed => return Ok(None),
            Some(_) => {}
        }
    }
    Ok(common)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use crate::kinds::opcode::INT_ADD;

    /// A host nobody should have to ask in these tests.
    struct Unasked;

    impl Host for Unasked {
        fn evaluate(
            &mut self,
            _: u32,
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
        let sum = build.op(orphan, INT_ADD, &[x, x], 0);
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
