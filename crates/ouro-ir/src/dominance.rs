//! Which blocks can be reached, in what order, and which block every path to
//! a block goes through: `passes/graph/dominance.py`, and `post_order` of
//! `passes/graph/simplify_regions.py`.

use std::collections::hash_map::Entry;
use std::iter::successors;
use std::mem::{replace, take};

use rustc_hash::FxHashMap;

use crate::Stop;
use crate::function::{BlockId, Function, RegionId};

/// The blocks that can be reached from the first, in the two orders a walk
/// in depth meets them.
#[derive(Clone)]
pub(crate) struct Walk {
    /// Each block when the walk first comes to it.
    pub preorder: Vec<BlockId>,
    /// Each block when the walk has been everywhere it leads: `post_order`.
    pub postorder: Vec<BlockId>,
    /// Whether the walk came to a block, by the block's number.
    pub reached: Vec<bool>,
}

impl Function {
    /// The walk from the first of the function's own blocks. It is made once for
    /// all who ask, until a block leads elsewhere.
    pub(crate) fn walk_from(&self, entry: BlockId) -> &Walk {
        let found = self.walked.get_or_init(|| walk(self, entry));
        debug_assert!(
            found.postorder == walk(self, entry).postorder,
            "a block leads elsewhere, and nobody was told"
        );
        found
    }
}

/// Walk the blocks in depth from `entry`, taking the successors of each in
/// their order.
pub(crate) fn walk(function: &Function, entry: BlockId) -> Walk {
    let count = function.blocks.len();
    let mut found = Walk {
        preorder: Vec::with_capacity(count),
        postorder: Vec::with_capacity(count),
        reached: vec![false; count],
    };
    found.preorder.push(entry);
    found.reached[entry.index()] = true;
    // A block, and how many of its successors were looked at.
    let mut stack = Vec::with_capacity(count);
    stack.push((entry, 0));
    while let Some((block, looked_at)) = stack.last_mut() {
        let successors = function.successors(*block);
        let next = successors[*looked_at..]
            .iter()
            .position(|successor| !found.reached[successor.index()]);
        if let Some(skipped) = next {
            let successor = successors[*looked_at + skipped];
            *looked_at += skipped + 1;
            found.reached[successor.index()] = true;
            found.preorder.push(successor);
            stack.push((successor, 0));
        } else {
            found.postorder.push(*block);
            stack.pop();
        }
    }
    found
}

/// What stands for a block or a gate that is not known.
const NONE: u32 = u32::MAX;

/// A search for the gate of each block that can be reached: the nearest other one that
/// every path to it goes through.
///
/// Cooper, Harvey and Kennedy, "A Simple, Fast Dominance Algorithm".
struct Gates<'a> {
    function: &'a Function,
    /// The blocks, each before those it leads to, but for ways back.
    order: Vec<BlockId>,
    /// The place of each block in there, by its number.
    turns: Vec<u32>,
    /// The gate of each, both by their place in there. The first is its own.
    found: Vec<u32>,
    /// The places of those that a way back leads to.
    heads: Vec<u32>,
}

impl<'a> Gates<'a> {
    /// The number of each block's gate, by the number of the block.
    fn of(function: &'a Function, mut postorder: Vec<BlockId>) -> Result<Vec<u32>, Stop> {
        postorder.reverse();
        let mut search = Self {
            function,
            turns: vec![NONE; function.blocks.len()],
            found: vec![NONE; postorder.len()],
            order: postorder,
            heads: Vec::new(),
        };
        for (turn, block) in (0..).zip(&search.order) {
            search.turns[block.index()] = turn;
        }
        search.found[0] = 0;
        let others = 1..search.order.len() as u32;
        search.go_over(others.clone())?;
        // What a way back comes from had no gate yet. That makes a difference only where it
        // does not go through the block it leads back to, which is seldom.
        let heads = take(&mut search.heads);
        while search.go_over(heads.iter().copied())? {
            search.go_over(others.clone())?;
        }
        for (block, gate) in search.order.iter().zip(search.found) {
            search.turns[block.index()] = search.order[gate as usize].0;
        }
        Ok(search.turns)
    }

    /// Find the gates of some blocks by those of the blocks that lead to them. True if any
    /// has another one now.
    fn go_over(&mut self, turns: impl Iterator<Item = u32>) -> Result<bool, Stop> {
        let mut changed = false;
        for turn in turns {
            let mut gate = NONE;
            for branch in self.function.branches_to(self.order[turn as usize]) {
                let from = self.function[branch.op].block;
                let from = from.map_or(NONE, |from| self.turns[from.index()]);
                match self.found.get(from as usize) {
                    // Nothing reaches that block.
                    None => {}
                    Some(&NONE) => self.heads.push(turn),
                    Some(_) => gate = self.nearest_common(gate, from),
                }
            }
            if gate == NONE {
                return Err(Stop::NotRepeated("a block that can be reached has no gate"));
            }
            changed |= replace(&mut self.found[turn as usize], gate) != gate;
        }
        Ok(changed)
    }

    /// The nearest block that every path to either of two goes through.
    fn nearest_common(&self, mut one: u32, mut other: u32) -> u32 {
        if one == NONE {
            return other;
        }
        while one != other {
            // A gate has a lower place than its block.
            let later = if one > other { &mut one } else { &mut other };
            *later = self.found[*later as usize];
        }
        one
    }
}

/// A list of blocks for each block, all of them in one.
#[derive(Clone)]
pub(crate) struct Lists {
    /// Where the list of each block begins, by its number, and in the end where all end.
    starts: Vec<u32>,
    held: Vec<BlockId>,
}

impl Lists {
    /// What `pairs` say: the number of a block, and one that goes last on its list. `count`
    /// is how many blocks there are.
    fn of(count: usize, pairs: impl DoubleEndedIterator<Item = (u32, BlockId)> + Clone) -> Self {
        let mut starts = vec![0; count + 1];
        for (block, _) in pairs.clone() {
            starts[block as usize] += 1;
        }
        let mut end = 0;
        for start in &mut starts {
            end += *start;
            *start = end;
        }
        // Now they say where each list ends. What goes on it, the last first, has that be
        // one less, until it is where the list begins.
        let mut held = vec![BlockId(NONE); end as usize];
        for (block, other) in pairs.rev() {
            let start = &mut starts[block as usize];
            *start -= 1;
            held[*start as usize] = other;
        }
        Self { starts, held }
    }

    pub(crate) fn of_block(&self, block: BlockId) -> &[BlockId] {
        let [start, end] = [0, 1].map(|next| self.starts[block.index() + next] as usize);
        &self.held[start..end]
    }
}

/// For each block that can be reached, the blocks it is the last gate to:
/// `DominatorTree.children`, in the order the walk first came to them.
#[derive(Clone)]
pub(crate) struct DominatorTree {
    children: Lists,
    /// The number of the gate of each block, by its own.
    gates: Vec<u32>,
    /// When a walk of the tree comes to each block, and when it has been
    /// to all the blocks under it: `_enter` and `_leave`. Zero for a block
    /// the tree does not hold.
    enter: Vec<u32>,
    leave: Vec<u32>,
}

/// When a walk of the tree comes to each block, and when it has been under it.
fn times(preorder: &[BlockId], gates: &[u32]) -> (Vec<u32>, Vec<u32>) {
    let below = &preorder[1..];
    let gate = |block: &BlockId| gates[block.index()] as usize;
    // How many blocks are under each, and itself. A gate comes before its blocks.
    let mut sizes = vec![1; gates.len()];
    for block in below.iter().rev() {
        sizes[gate(block)] += sizes[block.index()];
    }
    let (mut enter, mut leave) = (vec![0; gates.len()], vec![0; gates.len()]);
    enter[preorder[0].index()] = 1;
    leave[preorder[0].index()] = 1;
    // As long as the walk is under a block, that is when it was done with the last child.
    for block in below {
        let done = &mut leave[gate(block)];
        enter[block.index()] = *done + 1;
        *done += 2 * sizes[block.index()];
        leave[block.index()] = enter[block.index()];
    }
    for block in preorder {
        leave[block.index()] += 1;
    }
    (enter, leave)
}

impl DominatorTree {
    pub(crate) fn of(function: &Function, entry: BlockId) -> Result<Self, Stop> {
        let found = walk(function, entry);
        let gates = Gates::of(function, found.postorder)?;
        let below = found.preorder[1..].iter();
        let below = below.map(|block| (gates[block.index()], *block));
        let (enter, leave) = times(&found.preorder, &gates);
        Ok(Self {
            children: Lists::of(gates.len(), below),
            gates,
            enter,
            leave,
        })
    }

    /// Whether the tree holds a block. One made after the tree was built, or
    /// that could not be reached then, it does not hold.
    fn holds(&self, block: BlockId) -> bool {
        self.enter.get(block.index()).is_some_and(|at| *at != 0)
    }

    /// When a walk of the tree comes to a block, if it goes to the last of the
    /// children first: the sooner, the higher. None for a block the tree does
    /// not hold.
    pub(crate) fn turn(&self, block: BlockId) -> Option<u32> {
        self.leave.get(block.index()).copied().filter(|at| *at != 0)
    }

    /// `properly_dominates`: a block the tree does not hold is taken for one
    /// that cannot be reached, which everything dominates and which
    /// dominates nothing.
    pub(crate) fn properly_dominates(&self, a: BlockId, b: BlockId) -> bool {
        if !self.holds(b) {
            return true;
        }
        if !self.holds(a) {
            return false;
        }
        let (a, b) = (a.index(), b.index());
        self.enter[a] < self.enter[b] && self.leave[b] < self.leave[a]
    }

    /// `subtree`: a block and every block it dominates, a block before the
    /// blocks under it. It fails for a block the tree does not hold.
    pub(crate) fn subtree(&self, block: BlockId) -> Result<Vec<BlockId>, Stop> {
        if !self.holds(block) {
            return Err(Stop::NotRepeated(
                "the blocks under one the tree was built without",
            ));
        }
        let mut found = Vec::new();
        let mut pending = vec![block];
        while let Some(at) = pending.pop() {
            found.push(at);
            pending.extend(self.children(at).iter().rev());
        }
        Ok(found)
    }

    pub(crate) fn children(&self, block: BlockId) -> &[BlockId] {
        self.children.of_block(block)
    }

    /// The numbers of a block and of those above it, up to a gate, which is not among them.
    fn up_to(&self, block: BlockId, gate: u32) -> impl Iterator<Item = u32> {
        let above = |at: &u32| Some(self.gates[*at as usize]).filter(|above| above != at);
        successors(Some(block.0), above).take_while(move |at| *at != gate)
    }

    /// `frontiers`: the dominance frontier of every block, where its dominance
    /// ends. A block nothing reaches has none.
    pub(crate) fn frontiers(&self, function: &Function) -> Lists {
        let count = self.gates.len();
        let mut ends = Vec::new();
        // For which block each was gone through last.
        let mut last = vec![NONE; count];
        for block in function.blocks_in_order() {
            // The gate of the first block is that block, and it dominates itself.
            let gate = self.gates[block.index()];
            let gate = if gate == block.0 { NONE } else { gate };
            for branch in function.branches_to(block) {
                let from = function[branch.op].block.filter(|from| self.holds(*from));
                let up = from.into_iter().flat_map(|from| self.up_to(from, gate));
                // What is above one that was gone through for this block was so too.
                let new = up.take_while(|at| replace(&mut last[*at as usize], block.0) != block.0);
                ends.extend(new.map(|at| (at, block)));
            }
        }
        Lists::of(count, ends.iter().copied())
    }
}

/// The trees of regions, each kept until it is said to be stale, as MLIR's
/// `DominanceInfo` keeps them. A stale tree answers for the function as it
/// was.
#[derive(Default)]
pub(crate) struct Dominance {
    trees: FxHashMap<RegionId, DominatorTree>,
}

impl Dominance {
    pub(crate) fn invalidate(&mut self, region: RegionId) {
        self.trees.remove(&region);
    }

    /// The tree of a region, built now when none is kept.
    pub(crate) fn tree(
        &mut self,
        function: &Function,
        region: RegionId,
    ) -> Result<&DominatorTree, Stop> {
        match self.trees.entry(region) {
            Entry::Occupied(kept) => Ok(kept.into_mut()),
            Entry::Vacant(room) => {
                let entry = function[region]
                    .first_block
                    .ok_or(Stop::NotRepeated("the tree of a region with no blocks"))?;
                Ok(room.insert(DominatorTree::of(function, entry)?))
            }
        }
    }

    /// Whether every path to `b` goes through `a`, a block counting as going
    /// through itself and through what holds it.
    pub(crate) fn dominates(
        &mut self,
        function: &Function,
        a: BlockId,
        b: BlockId,
    ) -> Result<bool, Stop> {
        if a == b {
            return Ok(true);
        }
        let region = function[a]
            .region
            .ok_or(Stop::NotRepeated("what a block in no region dominates"))?;
        let Some(inner) = function.block_in(region, Some(b)) else {
            return Ok(false);
        };
        if inner != b && inner == a {
            return Ok(true);
        }
        Ok(self.tree(function, region)?.properly_dominates(a, inner))
    }
}

#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    use super::*;
    use crate::function::testing::Build;

    /// Blocks that hold one operation each, which leads where `leads` says.
    fn blocks(leads: &[&[u32]]) -> Function {
        let mut made = Build::new(&[]);
        let all: Vec<BlockId> = leads.iter().map(|_| made.block(&[])).collect();
        for (block, leads) in all.iter().zip(leads) {
            let leads: Vec<BlockId> = leads.iter().map(|to| BlockId(*to)).collect();
            made.other(*block, &[], &leads);
        }
        made.done()
    }

    fn numbers(blocks: &[BlockId]) -> Vec<u32> {
        blocks.iter().map(|block| block.0).collect()
    }

    /// The blocks that some way leads to from the first that does not go through `without`.
    fn reached(leads: &[Vec<u32>], without: Option<u32>) -> Vec<u32> {
        let mut found = vec![0];
        let mut at = 0;
        while let Some(block) = found.get(at).copied() {
            let next = leads[block as usize].iter();
            let new = next.filter(|next| Some(block) != without && !found.contains(next));
            let new: Vec<u32> = new.copied().collect();
            found.extend(new);
            at += 1;
        }
        found.retain(|block| Some(*block) != without);
        found.sort_unstable();
        found.dedup();
        found
    }

    proptest! {
        #[test]
        fn a_block_dominates_those_that_no_way_gets_to_without_it(
            leads in prop::collection::vec(prop::collection::vec(0..9_u32, 0..4), 9),
        ) {
            let function = blocks(&leads.iter().map(Vec::as_slice).collect::<Vec<_>>());
            let tree = DominatorTree::of(&function, BlockId(0)).unwrap();
            let frontiers = tree.frontiers(&function);
            let all = reached(&leads, None);
            for one in &all {
                let without = reached(&leads, Some(*one));
                let under = |other: &u32| other != one && !without.contains(other);
                for other in &all {
                    let found = tree.properly_dominates(BlockId(*one), BlockId(*other));
                    prop_assert_eq!(found, under(other));
                }
                // Its dominance ends where a way leads to from a block that it dominates.
                let ends = |to: &&u32| {
                    let mut from = all.iter().filter(|from| *from == one || under(from));
                    !under(to) && from.any(|from| leads[*from as usize].contains(to))
                };
                let ends: Vec<u32> = all.iter().filter(ends).copied().collect();
                let mut found = numbers(frontiers.of_block(BlockId(*one)));
                found.sort_unstable();
                prop_assert_eq!(found, ends);
            }
        }
    }

    #[test]
    fn a_diamond_with_a_block_nothing_reaches() {
        // 0 goes to 1 or 2, both go to 3, and 4 goes to 3 but is never reached.
        let function = blocks(&[&[1, 2], &[3], &[3], &[], &[3]]);
        let found = walk(&function, BlockId(0));
        assert_eq!(numbers(&found.preorder), [0, 1, 3, 2]);
        assert_eq!(numbers(&found.postorder), [3, 1, 2, 0]);
        assert_eq!(found.reached, [true, true, true, true, false]);

        let tree = DominatorTree::of(&function, BlockId(0)).unwrap();
        // The join is under the first block, not under either side.
        assert_eq!(numbers(tree.children(BlockId(0))), [1, 3, 2]);
        assert!(tree.children(BlockId(1)).is_empty());
        assert!(tree.children(BlockId(4)).is_empty());
    }

    #[test]
    fn a_loop_is_under_the_block_before_it() {
        // 0 goes to 1; 1 goes to 2 or 3; 2 goes back to 1.
        let function = blocks(&[&[1], &[2, 3], &[1], &[]]);
        let tree = DominatorTree::of(&function, BlockId(0)).unwrap();
        assert_eq!(numbers(tree.children(BlockId(0))), [1]);
        assert_eq!(numbers(tree.children(BlockId(1))), [2, 3]);
    }
}
