//! Where one computation is made twice, the second where the first is in
//! reach, the first is kept.
//!
//! The first time, and when a block leads elsewhere, a walk over the tree of
//! dominators looks at every computation. After that only one that is new or
//! reads something else can repeat another, or be repeated. Those are looked
//! at in the order that the walk would come to them, so the function comes out
//! the same, down to the order of each value's readers.

use std::cmp::Reverse;
use std::collections::BinaryHeap;
use std::hash::Hasher;
use std::mem::take;

use hashbrown::HashTable;
use hashbrown::hash_table::Entry;
use rustc_hash::FxHasher;
use smallvec::SmallVec;

use crate::Stop;
use crate::dominance::DominatorTree;
use crate::function::{BlockId, Function, OpId, ValueId};
use crate::kinds::{Kind, Pcode, is_commutative};

/// A number that a computation and every repeat of it share, and few others do.
/// None for an operation that no other can stand in for.
fn hash_of(function: &Function, op: OpId) -> Option<u64> {
    let held = &function[op];
    let mut hasher = FxHasher::default();
    match &held.kind {
        // A small number is there in many widths. Two that differ only further
        // up are told apart by `is_repeat`.
        Kind::Pcode(Pcode::Const { value }) => {
            hasher.write_u64(value.as_limbs()[0]);
            hasher.write_u32(function[function.result(op)].ty.0);
        }
        Kind::Pcode(Pcode::Bool) => {}
        Kind::Compute(opcode) => hasher.write_u32(opcode.number()),
        _ => return None,
    }
    match held.operands[..] {
        [one, other] if held.kind.opcode().is_some_and(is_commutative) => {
            hasher.write_u32(one.min(other).0);
            hasher.write_u32(one.max(other).0);
        }
        ref inputs => inputs.iter().for_each(|input| hasher.write_u32(input.0)),
    }
    Some(hasher.finish())
}

impl Function {
    /// Whether one computation is a repeat of another: it is the same and reads
    /// the same, or the same two the other way round where that is as good.
    fn is_repeat(&self, one: OpId, other: OpId) -> bool {
        let (ours, theirs) = (&self[one], &self[other]);
        let ty = |op: OpId| self[self.result(op)].ty;
        let turned = || {
            ours.kind.opcode().is_some_and(is_commutative)
                && ours.operands.iter().eq(theirs.operands.iter().rev())
        };
        ours.kind == theirs.kind
            && ty(one) == ty(other)
            && (ours.operands == theirs.operands || turned())
    }

    /// Have what reads a computation read the one it repeats, and take it out.
    fn merge_into(&mut self, op: OpId, first: OpId) -> Result<(), Stop> {
        self.replace_all_uses_with(self.result(op), self.result(first));
        self.erase_op(op, true)
    }

    /// Of these values, one that no other has fewer readers than.
    fn least_read(&self, values: &[ValueId]) -> Option<ValueId> {
        let lists = values.iter().map(|value| self.readers(*value));
        let mut lists: SmallVec<[_; 2]> = lists.collect();
        while !lists.is_empty() {
            if let Some(shortest) = lists.iter_mut().position(|list| list.next().is_none()) {
                return Some(values[shortest]);
            }
        }
        None
    }

    /// Where each block leads.
    fn all_ways(&self) -> impl Iterator<Item = (BlockId, BlockId)> {
        let blocks = self.blocks_in_order();
        blocks.flat_map(|block| self.successors(block).iter().map(move |to| (block, *to)))
    }
}

/// Computations by their hash, which each has beside it, so that nothing has to
/// be worked out twice.
type ByHash = HashTable<(u64, OpId)>;

/// What a search for repeats leaves for the next one.
#[derive(Clone)]
pub(crate) struct Searched {
    entry: BlockId,
    /// Where each block led, which is all that the tree goes by.
    ways: Vec<(BlockId, BlockId)>,
    tree: DominatorTree,
    /// The computations that read nothing. Any other is found among the readers
    /// of what it reads.
    constants: ByHash,
    /// The computations that are new or read something else since.
    pub(crate) new: Vec<OpId>,
}

impl Searched {
    fn nothing_yet(function: &Function, entry: BlockId, tree: DominatorTree) -> Self {
        Self {
            entry,
            ways: function.all_ways().collect(),
            tree,
            constants: ByHash::new(),
            new: Vec::new(),
        }
    }

    /// Whether every block still leads where it did.
    fn holds_for(&self, function: &Function) -> bool {
        function.entry() == Some(self.entry) && function.all_ways().eq(self.ways.iter().copied())
    }

    /// Whether one operation comes before another on every way to that one.
    fn is_before(&self, function: &mut Function, first: OpId, op: OpId) -> bool {
        match (function[first].block, function[op].block) {
            (Some(from), Some(to)) if from == to => {
                function.place_of(first) < function.place_of(op)
            }
            (Some(from), Some(to)) => self.tree.properly_dominates(from, to),
            _ => false,
        }
    }

    /// An operation stays: the next search may have to find it.
    fn keep(&mut self, function: &Function, op: OpId) {
        if function[op].operands.is_empty()
            && let Some(hash) = hash_of(function, op)
        {
            self.constants
                .insert_unique(hash, (hash, op), |held| held.0);
        }
    }
}

/// The computations that a walk over the tree of dominators has come to, a block before
/// the blocks it dominates.
pub(crate) struct Met {
    pub searched: Searched,
    /// The last of each kind.
    last: ByHash,
}

impl Met {
    /// None so far, in a function that is entered by a block and has this tree.
    pub(crate) fn none_yet(function: &Function, entry: BlockId, tree: DominatorTree) -> Self {
        Self {
            searched: Searched::nothing_yet(function, entry, tree),
            last: ByHash::new(),
        }
    }

    /// Have room for that many operations, so that the table of them need not grow.
    pub(crate) fn make_room(&mut self, count: usize) {
        self.last.reserve(count, |held| held.0);
    }

    /// The blocks that a block dominates and no other between them.
    pub(crate) fn under(&self, block: BlockId) -> &[BlockId] {
        self.searched.tree.children(block)
    }

    /// Come to an operation of a block. Gives the one before it that it repeats. If there
    /// is none, those after it may repeat this one.
    pub(crate) fn first_of(
        &mut self,
        function: &Function,
        (block, op): (BlockId, OpId),
    ) -> Option<OpId> {
        let hash = hash_of(function, op)?;
        let same = |held: &(u64, OpId)| held.0 == hash && function.is_repeat(held.1, op);
        match self.last.entry(hash, same, |held| held.0) {
            Entry::Vacant(free) => {
                free.insert((hash, op));
            }
            Entry::Occupied(mut held) => {
                let first = held.get().1;
                let tree = &self.searched.tree;
                let reaches = |from| from == block || tree.properly_dominates(from, block);
                if function[first].block.is_some_and(reaches) {
                    return Some(first);
                }
                // The walk has left all that the one before is in reach of.
                held.get_mut().1 = op;
            }
        }
        self.searched.keep(function, op);
        None
    }
}

/// A search through all of a function.
struct Whole<'a> {
    function: &'a mut Function,
    met: &'a mut Met,
}

impl Whole<'_> {
    /// Look at every computation, a block before the blocks it dominates.
    fn run(mut self) -> Result<bool, Stop> {
        let mut changed = false;
        let mut pending = vec![self.met.searched.entry];
        while let Some(block) = pending.pop() {
            // The last child is looked at first, as it is the last put on.
            pending.extend(self.met.under(block));
            changed |= self.look_at(block)?;
        }
        Ok(changed)
    }

    /// Take out of a block what was computed before. True if there was anything.
    fn look_at(&mut self, block: BlockId) -> Result<bool, Stop> {
        let mut changed = false;
        let mut at = self.function[block].first_op;
        while let Some(op) = at {
            at = self.function[op].next;
            if let Some(first) = self.met.first_of(self.function, (block, op)) {
                self.function.merge_into(op, first)?;
                changed = true;
            }
        }
        Ok(changed)
    }
}

/// A search among what is new since the last one.
struct Again<'a> {
    function: &'a mut Function,
    searched: &'a mut Searched,
    /// The computations to look at, the next one of the walk on top.
    due: BinaryHeap<(u32, Reverse<u32>, OpId)>,
}

impl Again<'_> {
    fn run(mut self) -> Result<bool, Stop> {
        let mut changed = false;
        let mut last = None;
        let new = take(&mut self.searched.new);
        self.add(new);
        while let Some((.., op)) = self.due.pop() {
            // The same one can be there more than once.
            if last.replace(op) != Some(op) {
                changed |= self.look_at(op)?;
            }
        }
        Ok(changed)
    }

    /// Have these looked at when the walk comes to them.
    fn add(&mut self, ops: Vec<OpId>) {
        for op in ops {
            let block = self.function[op].block;
            let block = block.filter(|_| self.function[op].kind.may_repeat());
            if let Some(turn) = block.and_then(|block| self.searched.tree.turn(block)) {
                let place = self.function.place_of(op);
                self.due.push((turn, Reverse(place), op));
            }
        }
    }

    /// The computations that do the same as one, wherever they are.
    fn same_as(&self, op: OpId) -> Vec<OpId> {
        let function = &*self.function;
        let same = |other: &OpId| *other != op && function.is_repeat(*other, op);
        if let Some(value) = function.least_read(&function[op].operands) {
            let readers = function.readers(value).map(|reader| reader.op);
            return readers.filter(same).collect();
        }
        let hash = hash_of(function, op).unwrap_or_default();
        let held = self.searched.constants.iter_hash(hash);
        held.map(|held| held.1).filter(same).collect()
    }

    /// Look at a computation, after all that comes before it.
    fn look_at(&mut self, op: OpId) -> Result<bool, Stop> {
        let mut same = self.same_as(op);
        let (function, searched) = (&mut *self.function, &mut *self.searched);
        let first = same
            .iter()
            .find(|first| searched.is_before(function, **first, op));
        if let Some(first) = first.copied() {
            // What reads it may be a repeat from now on.
            let readers = function.readers(function.result(op));
            let readers = readers.map(|reader| reader.op).collect();
            function.merge_into(op, first)?;
            self.add(readers);
            return Ok(true);
        }
        // What it comes before gives way to it, each at its turn.
        same.retain(|later| searched.is_before(function, op, *later));
        searched.keep(function, op);
        self.add(same);
        Ok(false)
    }
}

/// Where one computation is made twice, the second where the first is in
/// reach, keep the first. True if one went.
pub(crate) fn merge_repeats(function: &mut Function) -> Result<bool, Stop> {
    let Some(entry) = function.entry() else {
        return Ok(false);
    };
    let leads_anew = take(&mut function.due.repeats);
    let before = function.searched.take();
    let before = before.filter(|before| !leads_anew || before.holds_for(function));
    let Some(mut searched) = before else {
        let mut met = Met::none_yet(function, entry, DominatorTree::of(function, entry)?);
        let changed = Whole {
            function,
            met: &mut met,
        }
        .run()?;
        function.searched = Some(met.searched);
        return Ok(changed);
    };
    let changed = Again {
        function,
        searched: &mut searched,
        due: BinaryHeap::new(),
    }
    .run()?;
    function.searched = Some(searched);
    Ok(changed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::NewOp;
    use crate::function::testing::{Build, text};
    use crate::wire::write_whole;
    use ouro_core::Opcode::{IntAdd, IntSub};
    use ouro_core::number::{Number, ONE};

    #[test]
    fn a_repeat_gives_way_to_the_first_in_reach() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let given = [0, 1].map(|index| build.argument(entry, index));
        let next = build.block(&[]);
        let side = build.block(&[]);
        let first = build.op(entry, IntAdd, &given, 0);
        build.branch(entry, next, &[]);
        // The same sum with its inputs the other way round, and a difference,
        // where the two ways round are not the same.
        let again = build.op(next, IntAdd, &[given[1], given[0]], 0);
        let other = build.op(next, IntSub, &[given[1], given[0]], 0);
        let used = build.op(next, IntAdd, &[again, other], 0);
        build.other(next, &[used], &[side]);
        build.other(side, &[first], &[]);
        let mut function = build.done();

        assert_eq!(merge_repeats(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1): v2 = INT_ADD(v0, v1); br() -> ^1",
                "^1(): v4 = INT_SUB(v1, v0); v5 = INT_ADD(v2, v4); other0(v5) -> ^2",
                "^2(): other0(v2)",
            ]
        );
        assert_eq!(merge_repeats(&mut function), Ok(false));
    }

    #[test]
    fn a_repeat_does_and_reads_the_same_and_makes_as_much_of_it() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 0]);
        for (opcode, reads, ty) in [
            (IntSub, [0, 1], 0),
            (IntSub, [0, 1], 0),
            (IntAdd, [0, 1], 0),
            (IntSub, [0, 0], 0),
            (IntSub, [1, 0], 0),
            (IntSub, [0, 1], 1),
        ] {
            let reads = reads.map(|index| build.argument(entry, index));
            build.op(entry, opcode, &reads, ty);
        }
        let function = build.done();
        let ops = function.ops_in_order();
        let repeats = ops.iter().map(|op| function.is_repeat(ops[0], *op));
        assert!(repeats.eq([true, true, false, false, false, false]));
    }

    #[test]
    fn a_number_is_repeated_by_the_same_number_as_wide() {
        let mut build = Build::new(&[128, 64]);
        let entry = build.block(&[]);
        let mut number = |value, ty| build.op(entry, Pcode::Const { value }, &[], ty);
        let five = Number::from(5_u32);
        // The lowest word of the second is that of the first.
        let numbers = [five, five | (ONE << 64), five, five].map(|value| (value, 0));
        let mut made = numbers.map(|(value, ty)| number(value, ty)).to_vec();
        made.extend([number(five, 1), number(five, 1)]);
        build.other(entry, &made, &[]);
        let mut function = build.done();

        assert_eq!(merge_repeats(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [concat!(
                "^0(): v0 = const 5; v1 = const 18446744073709551621; v4 = const 5; ",
                "other0(v0, v1, v0, v0, v4, v4)"
            )]
        );
    }

    #[test]
    fn a_repeat_out_of_reach_stays() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let left = build.block(&[]);
        let right = build.block(&[]);
        build.split(entry, flag, (left, &[]), (right, &[]));
        let one = build.op(left, IntAdd, &[x, x], 0);
        build.other(left, &[one], &[]);
        let two = build.op(right, IntAdd, &[x, x], 0);
        build.other(right, &[two], &[]);
        let mut function = build.done();

        assert_eq!(merge_repeats(&mut function), Ok(false));
    }

    #[test]
    fn on_each_of_two_sides_a_repeat_gives_way_to_the_first_there() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let [left, right] = [(); 2].map(|()| build.block(&[]));
        build.split(entry, flag, (left, &[]), (right, &[]));
        for side in [left, right] {
            let sums = [(); 2].map(|()| build.op(side, IntAdd, &[x, x], 0));
            build.other(side, &sums, &[]);
        }
        let mut function = build.done();

        assert_eq!(merge_repeats(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1): cond_br(v1) -> ^1 ^2",
                "^1(): v2 = INT_ADD(v0, v0); other0(v2, v2)",
                "^2(): v4 = INT_ADD(v0, v0); other0(v4, v4)",
            ]
        );
    }

    #[test]
    fn a_repeat_comes_into_reach_where_a_branch_leads_elsewhere() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let (left, right) = (build.block(&[]), build.block(&[]));
        build.split(entry, flag, (left, &[]), (right, &[]));
        build.op(left, IntAdd, &[x, x], 0);
        build.branch(left, right, &[]);
        let two = build.op(right, IntAdd, &[x, x], 0);
        build.other(right, &[two], &[]);
        let mut function = build.done();
        assert_eq!(merge_repeats(&mut function), Ok(false));

        // Now the only way to the right is through the left.
        let edge = function.successor_edges(entry).nth(1).unwrap();
        function.redirect(edge, left).unwrap();
        assert_eq!(merge_repeats(&mut function), Ok(true));
    }

    #[test]
    fn repeats_that_are_new_in_a_block_go_one_after_the_other() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let last = build.append(entry, NewOp::reading(Pcode::RETURN, &[x]));
        let mut function = build.done();
        assert_eq!(merge_repeats(&mut function), Ok(false));

        for _ in 0..3 {
            let sum = function.make(IntAdd, &[x, x], function[x].ty);
            let read = [function.result(sum); 2];
            let store = function.create(NewOp::reading(Pcode::Store, &read));
            function.insert_all_before(&[sum, store], last).unwrap();
        }
        // The readers of the first stand as after a search through everything.
        let mut forgetful = function.clone();
        forgetful.searched = None;
        let written = [function, forgetful].map(|mut function| {
            assert_eq!(merge_repeats(&mut function), Ok(true));
            write_whole(&function).unwrap()
        });
        assert_eq!(written[0], written[1]);
    }
}
