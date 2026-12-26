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

use crate::carried::CarriedId;
use crate::function::{BlockId, Def, Function, OpId, Use, ValueId};
use crate::kinds::{CONST, SPLIT};
use crate::{Host, Stop};

/// One pass over the function. True if blocks were merged, and then another
/// pass may find more.
pub(crate) fn merge_identical_blocks(
    function: &mut Function,
    host: &mut dyn Host,
) -> Result<bool, Stop> {
    let Some(entry) = function.entry() else {
        return Ok(false);
    };
    if function[entry].next.is_none() {
        return Ok(false);
    }
    let mut merged = false;
    for blocks in grouped_by_where_they_lead(function) {
        if blocks.len() == 1 {
            continue;
        }
        let mut clusters: Vec<Cluster> = Vec::new();
        for block in blocks {
            if used_outside(function, &function[block].args, block) {
                continue;
            }
            let mut joined = false;
            for cluster in &mut clusters {
                if cluster.add(function, host, block)? {
                    joined = true;
                    break;
                }
            }
            if !joined {
                clusters.push(Cluster::led_by(function, block));
            }
        }
        for cluster in clusters {
            merged |= cluster.merge(function)?;
            if function.erased_reads != 0 {
                return Err(Stop::NotRepeated("a value of a merged block is still read"));
            }
        }
    }
    Ok(merged)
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

/// `_used_outside`: whether an operation of another block reads one of
/// `values`.
fn used_outside(function: &Function, values: &[ValueId], block: BlockId) -> bool {
    values
        .iter()
        .flat_map(|value| function.readers(*value))
        .any(|reader| function[reader.op].block != Some(block))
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

/// `_valid_successor_argument`: false for a value that the last operation of
/// a block leading to `block` makes, which that operation cannot hand on.
fn can_be_handed_to(function: &Function, block: BlockId, operand: ValueId) -> Result<bool, Stop> {
    let Def::Result { op, .. } = function[operand].def else {
        return Ok(true);
    };
    let Some(home) = function[op].block else {
        return Ok(true);
    };
    if function[home].last_op != Some(op) {
        return Ok(true);
    }
    Ok(function
        .predecessors(block)?
        .iter()
        .all(|edge| edge.source != home))
}

/// `_signature`: whether two operations differ in their operands at most.
///
/// The Python compares names, attributes, properties and result types. Here a
/// kind stands for the name; a constant's number and what a branch two ways
/// hands on are held by the operation; and the [`Host`] answers for whatever
/// else an operation of the Python's carries.
fn alike(function: &Function, host: &mut dyn Host, left: OpId, right: OpId) -> Result<bool, Stop> {
    let (ours, theirs) = (&function[left], &function[right]);
    let same_shape = ours.kind == theirs.kind
        && ours.successors.len() == theirs.successors.len()
        && ours.operands.len() == theirs.operands.len()
        && (ours.kind != CONST || ours.number == theirs.number)
        && (ours.kind != SPLIT || ours.handed == theirs.handed);
    let types = |op: OpId| function.results(op).map(|result| function[result].ty);
    if !same_shape || !types(left).eq(types(right)) {
        return Ok(false);
    }
    Ok(extras(function, host, left)? == extras(function, host, right)?)
}

/// What an operation carries besides what is held here.
#[derive(PartialEq, Eq)]
enum Extras {
    /// A record of the function's own. Equal records have one id.
    Known(CarriedId),
    /// What the Python says of an operation whose record was not written: a
    /// number that is the same for the same, and never zero.
    Asked(u32),
}

/// What an operation carries. An operation written without its record is
/// asked for, and one the Python says carries nothing is like one made here
/// that carries nothing.
fn extras(function: &Function, host: &mut dyn Host, op: OpId) -> Result<Extras, Stop> {
    let carried = function[op].carried;
    if carried != CarriedId::ASKED {
        return Ok(Extras::Known(carried));
    }
    Ok(match host.extras(op.0)? {
        0 => Extras::Known(CarriedId::NOTHING),
        number => Extras::Asked(number),
    })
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
    fn add(
        &mut self,
        function: &Function,
        host: &mut dyn Host,
        block: BlockId,
    ) -> Result<bool, Stop> {
        let leader = self.leader;
        let argument_types = |block: BlockId| {
            function[block]
                .args
                .iter()
                .map(|argument| function[*argument].ty)
        };
        if !argument_types(leader).eq(argument_types(block)) {
            return Ok(false);
        }
        let order = order_in(function, block);
        let ours: Vec<OpId> = function.ops_of(leader).collect();
        let theirs: Vec<OpId> = function.ops_of(block).collect();
        if ours.len() != theirs.len() {
            return Ok(false);
        }
        let mut differing = Vec::new();
        for (op_index, (left, right)) in ours.iter().zip(&theirs).enumerate() {
            if !alike(function, host, *left, *right)? {
                return Ok(false);
            }
            let pairs = function[*left]
                .operands
                .iter()
                .zip(&function[*right].operands);
            for (operand_index, (ours, theirs)) in pairs.enumerate() {
                if ours == theirs {
                    continue;
                }
                if function[*ours].ty != function[*theirs].ty {
                    return Ok(false);
                }
                let ours_inside = function.home(*ours) == Some(leader);
                if ours_inside != (function.home(*theirs) == Some(block)) {
                    return Ok(false);
                }
                if ours_inside {
                    // Both are made in their own blocks: at the same place?
                    let (Some(here), Some(there)) = (self.order.get(ours), order.get(theirs))
                    else {
                        return Err(Stop::NotRepeated(
                            "a block makes a value it did not make before",
                        ));
                    };
                    if here != there {
                        return Ok(false);
                    }
                } else {
                    if !can_be_handed_to(function, leader, *ours)?
                        || !can_be_handed_to(function, block, *theirs)?
                    {
                        return Ok(false);
                    }
                    differing.push((op_index, operand_index));
                }
            }
            let results = |op: OpId| -> SmallVec<[ValueId; 1]> { function.results(op).collect() };
            if used_outside(function, &results(*right), block)
                || used_outside(function, &results(*left), leader)
            {
                return Ok(false);
            }
        }
        self.operands.extend(differing);
        if !self.blocks.contains(&block) {
            self.blocks.push(block);
        }
        Ok(true)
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
    use super::*;
    use crate::function::testing::{Build, readers, text};
    use crate::kinds::opcode::INT_ADD;

    /// A host that is never asked what a computation comes to, and says of
    /// every operation that it carries nothing more.
    struct Plain;

    impl Host for Plain {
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
            let sum = build.op(block, INT_ADD, &[taken, added], 0);
            build.branch(block, join, &[sum]);
        }
        let result = build.argument(join, 0);
        build.other(join, &[result], &[]);
        build.done()
    }

    #[test]
    fn blocks_that_do_the_same_become_one() {
        let mut function = two_sides(0, 0);
        assert_eq!(merge_identical_blocks(&mut function, &mut Plain), Ok(true));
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
        assert_eq!(merge_identical_blocks(&mut function, &mut Plain), Ok(false));
    }

    #[test]
    fn what_differs_between_them_is_handed_over() {
        let mut function = two_sides(0, 1);
        assert_eq!(merge_identical_blocks(&mut function, &mut Plain), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1, v2): cond_br(v2, v0, v0, v0, v1) -> ^1 ^1",
                "^1(v3, v8): v6 = INT_ADD(v3, v8); br(v6) -> ^3",
                "^3(v5): other0(v5)",
            ]
        );
        assert_eq!(function[OpId::new(0)].handed, [2, 2]);
        assert_eq!(readers(&function, ValueId::new(8)), [(1, 1)]);
    }

    #[test]
    fn blocks_that_differ_stay_two() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let left = build.block(&[]);
        let right = build.block(&[]);
        build.split(entry, flag, (left, &[]), (right, &[]));
        build.other(left, &[x], &[]);
        build.other(right, &[x, x], &[]);
        let mut function = build.done();
        assert_eq!(merge_identical_blocks(&mut function, &mut Plain), Ok(false));
    }

    /// Two blocks that each store their function's argument and end.
    /// `first` and `second` are the addresses the stores are noted at.
    fn two_stores(first: u64, second: u64) -> Function {
        use crate::carried::{Carried, More};

        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let (left, right) = (build.block(&[]), build.block(&[]));
        build.split(entry, flag, (left, &[]), (right, &[]));
        for (block, address) in [(left, first), (right, second)] {
            let noted = Carried {
                at: Some(address),
                more: More::Nothing,
            };
            build.carrying(block, crate::kinds::STORE, noted, &[x, x], &[], &[]);
            build.other(block, &[], &[]);
        }
        build.done()
    }

    #[test]
    fn blocks_whose_operations_carry_other_things_stay_two() {
        let mut same = two_stores(0x1000, 0x1000);
        assert_eq!(merge_identical_blocks(&mut same, &mut Plain), Ok(true));
        let mut other = two_stores(0x1000, 0x1004);
        assert_eq!(merge_identical_blocks(&mut other, &mut Plain), Ok(false));
    }

    /// A host that says what each operation carries, by the operation's place.
    struct Telling(Vec<u32>);

    impl Host for Telling {
        fn evaluate(
            &mut self,
            _: u32,
            _: &[crate::Number],
            _: &[u32],
            _: u32,
        ) -> Result<Option<crate::Number>, Stop> {
            Err(Stop::NotRepeated("no computation is folded in this test"))
        }

        fn extras(&mut self, op: u32) -> Result<u32, Stop> {
            Ok(self.0[op as usize])
        }
    }

    #[test]
    fn what_was_not_written_is_asked_of_the_python() {
        // The operations are the branch two ways, a sum and a branch on each
        // side, and the last one. The two sums are asked what they carry.
        let merged = |carried: [u32; 6]| {
            let mut function = two_sides(0, 0);
            for op in 0..function.ops.len() {
                function[OpId::new(op)].carried = CarriedId::ASKED;
            }
            merge_identical_blocks(&mut function, &mut Telling(carried.to_vec()))
        };
        assert_eq!(merged([0, 7, 0, 7, 0, 0]), Ok(true));
        assert_eq!(merged([0, 7, 0, 8, 0, 0]), Ok(false));
        // One that carries nothing is not like one that carries something.
        assert_eq!(merged([0, 0, 0, 8, 0, 0]), Ok(false));
        assert_eq!(merged([0, 0, 0, 0, 0, 0]), Ok(true));
    }
}
