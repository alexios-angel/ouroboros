//! Blocks that do the same thing made one: `_merge_identical_blocks_in` and
//! `_Cluster` of `passes/graph/simplify_regions.py`.
//!
//! Two blocks do the same thing when they lead to the same places and their
//! operations pair up, each pair alike but for what it reads from outside
//! its block. Where a pair reads two different values from outside, the block
//! that is kept takes the value as a new argument, and every branch into it
//! hands over its own.

use std::collections::BTreeSet;

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::Stop;
use crate::function::{BlockId, Def, Function, OpId, Use, ValueId};

/// One pass over the function. True if blocks were merged, and then another
/// pass may find more.
pub(crate) fn merge_identical_blocks(function: &mut Function) -> Result<bool, Stop> {
    let Some(entry) = function.entry() else {
        return Ok(false);
    };
    if function[entry].next.is_none() || !function.due.ends {
        return Ok(false);
    }
    if !any_two_end_alike(function) {
        function.due.ends = false;
        return Ok(false);
    }
    merge_in_groups(function)
}

/// The same, whether or not two blocks end alike.
fn merge_in_groups(function: &mut Function) -> Result<bool, Stop> {
    let mut groups = grouped_by_where_they_lead(function);
    for blocks in &mut groups {
        keep_what_may_be_alike(function, blocks);
    }
    let mut merged = false;
    for blocks in groups {
        merged |= merge_those_alike(function, &blocks)?;
    }
    Ok(merged)
}

/// Merge what does the same among blocks that lead to the same places. True if
/// some did.
fn merge_those_alike(function: &mut Function, blocks: &[BlockId]) -> Result<bool, Stop> {
    let mut merged = false;
    for cluster in clusters_of(function, blocks)? {
        merged |= cluster.merge(function)?;
        if function.erased_reads != 0 {
            return Err(Stop::NotRepeated("a value of a merged block is still read"));
        }
    }
    Ok(merged)
}

/// Blocks that lead to the same places, those that do the same together.
fn clusters_of(function: &Function, blocks: &[BlockId]) -> Result<Vec<Cluster>, Stop> {
    let mut clusters: Vec<Cluster> = Vec::new();
    for block in blocks {
        if function.used_outside(&function[*block].args, *block) {
            continue;
        }
        let mut joined = false;
        for cluster in &mut clusters {
            joined = joined || cluster.add(function, *block)?;
        }
        if !joined {
            clusters.push(Cluster::led_by(function, *block));
        }
    }
    Ok(clusters)
}

/// Of blocks that lead to the same places, keep those whose last operations come from
/// one address with that of another. A thousand blocks may lead to one place, and each
/// that is left is compared with all that differ before it.
fn keep_what_may_be_alike(function: &Function, blocks: &mut Vec<BlockId>) {
    let mut count: FxHashMap<Option<u64>, u32> = FxHashMap::default();
    for block in &*blocks {
        *count.entry(function.ends_at(*block)).or_default() += 1;
    }
    blocks.retain(|block| count[&function.ends_at(*block)] > 1);
}

/// Whether the last operations of two blocks come from one address and lead to
/// the same places, as they do in blocks that do the same. Nearly always each
/// block has an end of its own, and nothing else has to be compared.
fn any_two_end_alike(function: &Function) -> bool {
    let end = |block: BlockId| (function.ends_at(block), function.successors(block));
    let mut ends: Vec<_> = function.blocks_in_order().skip(1).map(end).collect();
    ends.sort_unstable();
    ends.windows(2).any(|pair| pair[0] == pair[1])
}

/// Every block but the first, grouped by the blocks its last operation leads
/// to, the groups in the order of their first blocks.
///
/// The groups are made before any block is merged and not made again, as in
/// the Python: a merge in one group may change where a block of a later
/// group leads, and that block stays in the group it was put in.
fn grouped_by_where_they_lead(function: &Function) -> Vec<Vec<BlockId>> {
    let mut groups: Vec<Vec<BlockId>> = Vec::new();
    let mut group_of: FxHashMap<&[BlockId], usize> = FxHashMap::default();
    for block in function.blocks_in_order().skip(1) {
        let group = *group_of
            .entry(function.successors(block))
            .or_insert(groups.len());
        if group == groups.len() {
            groups.push(Vec::new());
        }
        groups[group].push(block);
    }
    groups
}

impl Function {
    /// The address that the last operation of a block comes from.
    fn ends_at(&self, block: BlockId) -> Option<u64> {
        self[self[block].last_op?].at
    }

    /// `_used_outside`: whether an operation of another block reads one of
    /// `values`.
    fn used_outside(&self, values: &[ValueId], block: BlockId) -> bool {
        values
            .iter()
            .flat_map(|value| self.readers(*value))
            .any(|reader| self[reader.op].block != Some(block))
    }

    /// Whether an operation of another block reads what one of `block` makes.
    fn is_read_outside(&self, op: OpId, block: BlockId) -> bool {
        let results: SmallVec<[ValueId; 1]> = self.results(op).collect();
        self.used_outside(&results, block)
    }
}

/// `_order_in_block`: each value the block makes, numbered in the order it
/// makes them.
fn order_in(function: &Function, block: BlockId) -> FxHashMap<ValueId, usize> {
    let arguments = function[block].args.iter().copied();
    let results = function.ops_of(block).flat_map(|op| function.results(op));
    arguments
        .chain(results)
        .enumerate()
        .map(|(index, value)| (value, index))
        .collect()
}

impl Function {
    /// `_valid_successor_argument`: false for a value that the last operation of
    /// a block leading to `block` makes, which that operation cannot hand on.
    fn can_be_handed_to(&self, block: BlockId, operand: ValueId) -> Result<bool, Stop> {
        let Def::Result { op, .. } = self[operand].def else {
            return Ok(true);
        };
        let Some(home) = self[op].block else {
            return Ok(true);
        };
        if self[home].last_op != Some(op) {
            return Ok(true);
        }
        Ok(self
            .predecessors(block)?
            .iter()
            .all(|edge| edge.source != home))
    }
}

/// `_signature`: whether two operations differ in their operands at most.
fn alike(function: &Function, left: OpId, right: OpId) -> bool {
    function.do_the_same(left, right) && function[left].at == function[right].at
}

/// What two blocks read at one place.
enum Read {
    /// One value, or what each makes itself at one place.
    Alike,
    /// Two values from outside, which each block can be handed.
    Outside,
    /// Anything else.
    Other,
}

/// A block and the blocks found to do the same thing: `_Cluster`.
struct Cluster {
    leader: BlockId,
    /// Each value the leader makes, numbered in the order it makes them.
    order: FxHashMap<ValueId, usize>,
    /// The blocks that do what the leader does.
    blocks: Vec<BlockId>,
    /// (operation, operand), by their places, of each operand that differs
    /// between the blocks and so becomes an argument of the leader.
    operands: BTreeSet<(usize, usize)>,
}

impl Cluster {
    fn led_by(function: &Function, leader: BlockId) -> Self {
        Self {
            leader,
            order: order_in(function, leader),
            blocks: Vec::new(),
            operands: BTreeSet::new(),
        }
    }

    /// `_Cluster.add`: take `block` in if it does what the leader does. True
    /// if it was taken.
    fn add(&mut self, function: &Function, block: BlockId) -> Result<bool, Stop> {
        let types = |block: BlockId| function[block].args.iter().map(|one| function[*one].ty);
        if function.ends_at(self.leader) != function.ends_at(block)
            || !types(self.leader).eq(types(block))
        {
            return Ok(false);
        }
        let Some(differing) = self.what_differs(function, block)? else {
            return Ok(false);
        };
        self.operands.extend(differing);
        if !self.blocks.contains(&block) {
            self.blocks.push(block);
        }
        Ok(true)
    }

    /// (operation, operand), by their places, of each operand that differs between
    /// `block` and the leader. None if `block` does something else.
    fn what_differs(
        &self,
        function: &Function,
        block: BlockId,
    ) -> Result<Option<Vec<(usize, usize)>>, Stop> {
        let order = order_in(function, block);
        let [ours, theirs] = [self.leader, block].map(|block| function.ops_of(block).collect());
        let (ours, theirs): (Vec<OpId>, Vec<OpId>) = (ours, theirs);
        if ours.len() != theirs.len() {
            return Ok(None);
        }
        let mut differing = Vec::new();
        for (op_index, (left, right)) in ours.iter().zip(&theirs).enumerate() {
            if !alike(function, *left, *right) {
                return Ok(None);
            }
            let reads = [left, right].map(|op| function[*op].operands.iter().copied());
            let [ours, theirs] = reads;
            for (operand_index, pair) in ours.zip(theirs).enumerate() {
                match self.compare(function, pair, (block, &order))? {
                    Read::Alike => {}
                    Read::Outside => differing.push((op_index, operand_index)),
                    Read::Other => return Ok(None),
                }
            }
            if function.is_read_outside(*right, block)
                || function.is_read_outside(*left, self.leader)
            {
                return Ok(None);
            }
        }
        Ok(Some(differing))
    }

    /// Compare what the leader reads at a place with what `block` reads there, whose values
    /// are numbered by `order`.
    fn compare(
        &self,
        function: &Function,
        (ours, theirs): (ValueId, ValueId),
        (block, order): (BlockId, &FxHashMap<ValueId, usize>),
    ) -> Result<Read, Stop> {
        if ours == theirs {
            return Ok(Read::Alike);
        }
        let is_inside = function.home(ours) == Some(self.leader);
        if function[ours].ty != function[theirs].ty
            || is_inside != (function.home(theirs) == Some(block))
        {
            return Ok(Read::Other);
        }
        if !is_inside {
            let can_be_handed = function.can_be_handed_to(self.leader, ours)?
                && function.can_be_handed_to(block, theirs)?;
            return Ok(if can_be_handed {
                Read::Outside
            } else {
                Read::Other
            });
        }
        // Both are made in their own blocks: at the same place?
        let (Some(here), Some(there)) = (self.order.get(&ours), order.get(&theirs)) else {
            return Err(Stop::NotRepeated(
                "a block makes a value it did not make before",
            ));
        };
        Ok(if here == there {
            Read::Alike
        } else {
            Read::Other
        })
    }

    /// `_Cluster.merge`: have every branch into one of the blocks lead to the
    /// leader, and erase the others. True if there were others.
    fn merge(self, function: &mut Function) -> Result<bool, Stop> {
        if self.blocks.is_empty() {
            return Ok(false);
        }
        let leader = self.leader;
        let mut members = vec![leader];
        members.extend(&self.blocks);
        if !self.operands.is_empty() {
            // Only a branch can hand a value on.
            for member in &members {
                for edge in function.predecessors(*member)? {
                    if !function.is_branch(function[edge.source].last_op) {
                        return Ok(false);
                    }
                }
            }
            let old_count = function[leader].args.len();
            let handed = self.differing_operands_become_arguments(function, &members)?;
            let handed = fold_what_is_always_the_same(function, handed, old_count, leader)?;
            for (block, values) in members.iter().zip(&handed) {
                for edge in function.predecessors(*block)? {
                    let mut all = function.edge_operands(edge)?;
                    all.extend_from_slice(values);
                    function.assign(edge, &all)?;
                }
            }
        }
        for block in &self.blocks {
            let branches: SmallVec<[Use; 4]> = function.branches_to(*block).collect();
            for branch in branches {
                function.set_successor(branch.op, branch.index as usize, leader);
            }
            function.detach_block(*block);
            function.erase_block(*block);
        }
        Ok(true)
    }

    /// For each operand that differs between the blocks, give the leader a
    /// new last argument to read in its place. Answers with the values each
    /// block read there, a row a block, the leader's first.
    fn differing_operands_become_arguments(
        &self,
        function: &mut Function,
        members: &[BlockId],
    ) -> Result<Vec<Vec<ValueId>>, Stop> {
        let gone = Stop::NotRepeated("a merged block changed since it was looked at");
        let ops: Vec<Vec<OpId>> = members
            .iter()
            .map(|block| function.ops_of(*block).collect())
            .collect();
        let mut rows: Vec<Vec<ValueId>> = vec![Vec::new(); members.len()];
        for (op_index, operand_index) in &self.operands {
            for (member, row) in rows.iter_mut().enumerate() {
                let op = *ops[member].get(*op_index).ok_or(gone.clone())?;
                let value = *function[op]
                    .operands
                    .get(*operand_index)
                    .ok_or(gone.clone())?;
                row.push(value);
                if member == 0 {
                    let ty = function[value].ty;
                    let last = function[self.leader].args.len();
                    let argument = function.insert_arg(self.leader, ty, last);
                    function.set_operand(op, *operand_index, argument);
                }
            }
        }
        Ok(rows)
    }
}

/// `_prune_redundant`: fold two of the new arguments into one when every
/// block hands them the same value. Answers with the rows less the values
/// that went.
fn fold_what_is_always_the_same(
    function: &mut Function,
    rows: Vec<Vec<ValueId>>,
    old_count: usize,
    block: BlockId,
) -> Result<Vec<Vec<ValueId>>, Stop> {
    let Some((first, others)) = rows.split_first() else {
        return Ok(rows);
    };
    // Where each value of the leader's row first stands in it.
    let mut first_place: FxHashMap<ValueId, usize> = FxHashMap::default();
    for (index, value) in first.iter().enumerate() {
        first_place.entry(*value).or_insert(index);
    }
    // For each place that folds into an earlier one, that earlier place.
    let mut folds_into: Vec<Option<usize>> = vec![None; first.len()];
    for (index, value) in first.iter().enumerate() {
        let earlier = first_place[value];
        if earlier != index && others.iter().all(|row| row[earlier] == row[index]) {
            folds_into[index] = Some(earlier);
        }
    }
    let arguments = function[block].args.clone();
    let argument_at = |index: usize| arguments[old_count + index];
    for (index, earlier) in folds_into.iter().enumerate() {
        if let Some(earlier) = earlier {
            function.replace_all_uses_with(argument_at(index), argument_at(*earlier));
        }
    }
    for (index, earlier) in folds_into.iter().enumerate().rev() {
        if earlier.is_some() {
            function.erase_arg(argument_at(index), true)?;
        }
    }
    let kept = |row: Vec<ValueId>| {
        let values = row.into_iter().zip(&folds_into);
        values
            .filter(|(_, earlier)| earlier.is_none())
            .map(|(value, _)| value)
            .collect()
    };
    Ok(rows.into_iter().map(kept).collect())
}

#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    use super::*;
    use crate::function::NewOp;
    use crate::function::testing::{Build, OTHER, readers, text};
    use crate::kinds::{Cf, Pcode};
    use crate::testing::made_up::{Chances, chances, made_up};
    use crate::wire::write_whole;
    use ouro_core::Opcode::IntAdd;

    proptest! {
        #[test]
        fn blocks_that_end_each_in_its_own_way_are_not_merged(chances in chances()) {
            let mut function = made_up(&chances);
            let alike = any_two_end_alike(&function);
            prop_assert!(alike || !merge_in_groups(&mut function).unwrap());
        }

        #[test]
        fn what_ends_at_an_address_of_its_own_does_what_no_other_does(
            chances in chances(),
            is_twin in any::<[bool; 3]>(),
            ends in any::<[bool; 5]>(),
        ) {
            let mut function = with_twins(chances, is_twin);
            let blocks: Vec<BlockId> = function.blocks_in_order().collect();
            for (block, end) in blocks.into_iter().zip(ends) {
                let last = function[block].last_op.unwrap();
                function[last].at = Some(end.into());
            }
            let mut other = function.clone();
            let merged = merge_in_groups(&mut function).unwrap();
            let mut is_any_merged = false;
            for group in grouped_by_where_they_lead(&other) {
                is_any_merged |= merge_those_alike(&mut other, &group).unwrap();
            }
            prop_assert_eq!(merged, is_any_merged);
            prop_assert_eq!(write_whole(&function), write_whole(&other));
        }
    }

    /// A made-up function of five blocks, of which some do what the one before does.
    fn with_twins((mut steps, mut ends): Chances, is_twin: [bool; 3]) -> Function {
        let size = steps.len().div_ceil(ends.len());
        for block in (2..5).filter(|block| is_twin[block - 2]) {
            ends[block] = ends[block - 1];
            for step in (block * size..steps.len()).take(size) {
                steps[step] = steps[step - size];
            }
        }
        made_up(&(steps, ends))
    }

    #[test]
    fn of_many_blocks_that_lead_to_one_place_few_are_compared() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let ways: Vec<BlockId> = (0..1_000).map(|_| build.block(&[])).collect();
        let join = build.block(&[]);
        build.other(entry, &[], &ways);
        // The last ends where the fourth does, and each other where no other does.
        for (at, way) in ways.iter().enumerate() {
            let at = Some([at as u64, 3][usize::from(at == 999)]);
            build.noted(*way, (Cf::Branch, at), &[], &[], &[join]);
        }
        build.other(join, &[], &[]);
        let mut function = build.done();
        let mut group = ways.clone();
        keep_what_may_be_alike(&function, &mut group);
        assert_eq!(group, [ways[3], ways[999]]);
        assert_eq!(merge_identical_blocks(&mut function), Ok(true));
        assert_eq!(function.successors(entry)[999], ways[3]);
        assert_eq!(function.blocks_in_order().count(), 1_001);
    }

    /// Two blocks that add something to their argument and go on to a third.
    /// `left` adds `first` and `right` adds `second`.
    fn two_sides(first: usize, second: usize) -> Function {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 0, 1]);
        let flag = build.argument(entry, 2);
        let left = build.block(&[0]);
        let right = build.block(&[0]);
        let join = build.block(&[0]);
        let x = build.argument(entry, 0);
        build.split(entry, flag, (left, &[x]), (right, &[x]));
        for (block, added) in [(left, first), (right, second)] {
            let taken = build.argument(block, 0);
            let added = build.argument(entry, added);
            let sum = build.op(block, IntAdd, &[taken, added], 0);
            build.branch(block, join, &[sum]);
        }
        let result = build.argument(join, 0);
        build.other(join, &[result], &[]);
        build.done()
    }

    #[test]
    fn blocks_that_do_the_same_become_one() {
        let mut function = two_sides(0, 0);
        assert_eq!(merge_identical_blocks(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1, v2): cond_br(v2, v0, v0) -> ^1 ^1",
                "^1(v3): v6 = INT_ADD(v3, v0); br(v6) -> ^3",
                "^3(v5): other0(v5)",
            ]
        );
        // The branch that led to the block that went was moved over last, so
        // it is the newest of the branches into the block that stayed.
        let into: Vec<u32> = function
            .branches_to(BlockId::new(1))
            .map(|branch| branch.index)
            .collect();
        assert_eq!(into, [1, 0]);
        assert_eq!(merge_identical_blocks(&mut function), Ok(false));
    }

    #[test]
    fn what_differs_between_them_is_handed_over() {
        let mut function = two_sides(0, 1);
        assert_eq!(merge_identical_blocks(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1, v2): cond_br(v2, v0, v0, v0, v1) -> ^1 ^1",
                "^1(v3, v8): v6 = INT_ADD(v3, v8); br(v6) -> ^3",
                "^3(v5): other0(v5)",
            ]
        );
        assert_eq!(
            function[OpId::new(0)].kind,
            Cf::CondBranch { handed: [2, 2] }
        );
        assert_eq!(readers(&function, ValueId::new(8)), [(1, 1)]);
    }

    #[test]
    fn blocks_that_differ_stay_two() {
        // The right one reads more than the left one, or something of another type.
        for reads in [&[0, 0][..], &[1]] {
            let mut build = Build::new(&[32, 8]);
            let entry = build.block(&[0, 1]);
            let given = [0, 1].map(|place| build.argument(entry, place));
            let left = build.block(&[]);
            let right = build.block(&[]);
            build.split(entry, given[1], (left, &[]), (right, &[]));
            build.other(left, &given[..1], &[]);
            let reads: Vec<ValueId> = reads.iter().map(|place| given[*place]).collect();
            build.other(right, &reads, &[]);
            let mut function = build.done();
            assert_eq!(merge_identical_blocks(&mut function), Ok(false));
        }
    }

    /// Two blocks that each store their function's argument and end.
    /// `first` and `second` are the addresses the stores are noted at.
    fn two_stores(first: u64, second: u64) -> Function {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let (left, right) = (build.block(&[]), build.block(&[]));
        build.split(entry, flag, (left, &[]), (right, &[]));
        for (block, address) in [(left, first), (right, second)] {
            build.noted(block, (Pcode::Store, Some(address)), &[x, x], &[], &[]);
            build.other(block, &[], &[]);
        }
        build.done()
    }

    #[test]
    fn blocks_whose_operations_carry_other_things_stay_two() {
        let mut same = two_stores(0x1000, 0x1000);
        assert_eq!(merge_identical_blocks(&mut same), Ok(true));
        let mut other = two_stores(0x1000, 0x1004);
        assert_eq!(merge_identical_blocks(&mut other), Ok(false));
    }

    #[test]
    fn blocks_that_take_other_types_stay_two() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let (left, right) = (build.block(&[0]), build.block(&[1]));
        build.split(entry, flag, (left, &[x]), (right, &[flag]));
        build.other(left, &[], &[]);
        build.other(right, &[], &[]);
        let mut function = build.done();
        assert_eq!(merge_identical_blocks(&mut function), Ok(false));
    }

    /// Two blocks that each add twice, and then read what the function is given, their first
    /// sum or their second.
    fn two_that_add(reads: [usize; 2]) -> Function {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let ways = [(); 2].map(|()| build.block(&[]));
        build.split(entry, flag, (ways[0], &[]), (ways[1], &[]));
        for (way, read) in ways.into_iter().zip(reads) {
            let sums = [(); 2].map(|()| build.op(way, IntAdd, &[x, x], 0));
            build.other(way, &[[x, sums[0], sums[1]][read]], &[]);
        }
        build.done()
    }

    #[test]
    fn what_each_makes_itself_has_to_stand_at_one_place() {
        for (left, right) in (0..9).map(|at| (at / 3, at % 3)) {
            let mut function = two_that_add([left, right]);
            assert_eq!(merge_identical_blocks(&mut function), Ok(left == right));
        }
    }

    #[test]
    fn a_block_whose_value_is_read_elsewhere_stays() {
        // Each doubles a number and goes on to the second, which reads what the first
        // makes. Either may come first in the function.
        for is_second_before in [false, true] {
            let mut build = Build::new(&[32, 8]);
            let entry = build.block(&[0, 1]);
            let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
            let mut ways = [(); 2].map(|()| build.block(&[]));
            if is_second_before {
                ways.reverse();
            }
            let out = build.block(&[]);
            build.branch(entry, ways[0], &[]);
            let mut number = x;
            for way in ways {
                number = build.op(way, IntAdd, &[number, number], 0);
                build.split(way, flag, (ways[1], &[]), (out, &[]));
            }
            build.other(out, &[], &[]);
            let mut function = build.done();
            assert_eq!(merge_identical_blocks(&mut function), Ok(false));
        }
    }

    #[test]
    fn blocks_are_compared_again_when_one_ends_in_another_way() {
        let mut build = Build::new(&[8]);
        let entry = build.block(&[0]);
        let ways = [1, 2].map(|at| {
            let block = build.block(&[]);
            build.noted(block, (OTHER, Some(at)), &[], &[], &[]);
            block
        });
        let flag = build.argument(entry, 0);
        build.split(entry, flag, (ways[0], &[]), (ways[1], &[]));
        let mut function = build.done();
        assert_eq!(merge_identical_blocks(&mut function), Ok(false));

        let last = function[ways[1]].last_op.unwrap();
        let new = function.create(NewOp::reading(OTHER, &[]).from(Some(1)));
        function.replace_op(last, new).unwrap();
        assert_eq!(merge_identical_blocks(&mut function), Ok(true));
    }

    #[test]
    fn blocks_whose_operations_carry_what_only_the_python_knows_stay_two() {
        // Operations 1 and 3 are the sums of the two sides.
        let merged = |left: u32, right: u32| {
            let mut function = two_sides(0, 0);
            function[OpId::new(1)].more = left;
            function[OpId::new(3)].more = right;
            merge_identical_blocks(&mut function)
        };
        assert_eq!(merged(7, 7), Ok(true));
        assert_eq!(merged(7, 8), Ok(false));
        // One that carries nothing is not like one that carries something.
        assert_eq!(merged(0, 8), Ok(false));
    }
}
