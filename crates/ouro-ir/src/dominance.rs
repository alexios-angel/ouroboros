//! Which blocks can be reached, in what order, and which block every path to
//! a block goes through: `passes/graph/dominance.py`, and `post_order` of
//! `passes/graph/simplify_regions.py`.

use std::collections::hash_map::Entry;

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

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
    let mut found = Walk {
        preorder: vec![entry],
        postorder: Vec::new(),
        reached: vec![false; function.blocks.len()],
    };
    found.reached[entry.index()] = true;
    // A block, and how many of its successors were looked at.
    let mut stack = vec![(entry, 0)];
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

/// For each block that can be reached, the blocks it is the last gate to:
/// `DominatorTree.children`, in the order the walk first came to them.
#[derive(Clone)]
pub(crate) struct DominatorTree {
    children: Vec<Vec<BlockId>>,
    /// When a walk of the tree comes to each block, and when it has been
    /// to all the blocks under it: `_enter` and `_leave`. Zero for a block
    /// the tree does not hold.
    enter: Vec<u32>,
    leave: Vec<u32>,
}

impl DominatorTree {
    /// Cooper, Harvey and Kennedy, "A Simple, Fast Dominance Algorithm".
    pub(crate) fn of(function: &Function, entry: BlockId) -> Result<Self, Stop> {
        let Walk {
            preorder,
            postorder,
            ..
        } = walk(function, entry);
        let count = function.blocks.len();
        let mut rank = vec![0; count];
        for (index, block) in postorder.iter().enumerate() {
            rank[block.index()] = index;
        }
        let mut predecessors: Vec<SmallVec<[BlockId; 2]>> = vec![SmallVec::new(); count];
        for block in &preorder {
            for successor in function.successors(*block) {
                predecessors[successor.index()].push(*block);
            }
        }

        // The nearest block every path to a block goes through, once known.
        let mut gate: Vec<Option<BlockId>> = vec![None; count];
        gate[entry.index()] = Some(entry);
        let nearest_common = |gate: &[Option<BlockId>], mut a: BlockId, mut b: BlockId| {
            while a != b {
                while rank[a.index()] < rank[b.index()] {
                    a = gate[a.index()]?;
                }
                while rank[b.index()] < rank[a.index()] {
                    b = gate[b.index()]?;
                }
            }
            Some(a)
        };
        let unsettled = || Stop::NotRepeated("a block that can be reached has no gate");
        let mut changed = true;
        while changed {
            changed = false;
            // Every block but the first, each after the blocks that lead to it.
            for block in postorder.iter().rev().skip(1) {
                let mut new = None;
                for predecessor in &predecessors[block.index()] {
                    if gate[predecessor.index()].is_none() {
                        continue;
                    }
                    new = match new {
                        None => Some(*predecessor),
                        Some(found) => {
                            Some(nearest_common(&gate, found, *predecessor).ok_or_else(unsettled)?)
                        }
                    };
                }
                let new = new.ok_or_else(unsettled)?;
                if gate[block.index()] != Some(new) {
                    gate[block.index()] = Some(new);
                    changed = true;
                }
            }
        }

        let mut children = vec![Vec::new(); count];
        for block in preorder.iter().skip(1) {
            let above = gate[block.index()].ok_or_else(unsettled)?;
            children[above.index()].push(*block);
        }

        let (mut enter, mut leave) = (vec![0; count], vec![0; count]);
        let mut clock = 0;
        // A block, and whether the walk has been under it.
        let mut pending = vec![(entry, false)];
        while let Some((block, done)) = pending.pop() {
            clock += 1;
            if done {
                leave[block.index()] = clock;
                continue;
            }
            enter[block.index()] = clock;
            pending.push((block, true));
            let under = children[block.index()].iter().rev();
            pending.extend(under.map(|child| (*child, false)));
        }
        Ok(Self {
            children,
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
            pending.extend(self.children[at.index()].iter().rev());
        }
        Ok(found)
    }

    pub(crate) fn children(&self, block: BlockId) -> &[BlockId] {
        &self.children[block.index()]
    }

    /// Every block of the tree, each before the blocks under it, and by the
    /// number of each which block it is right under.
    fn downward(&self, entry: BlockId, count: usize) -> (Vec<BlockId>, Vec<Option<BlockId>>) {
        let mut parent = vec![None; count];
        let mut downward = vec![entry];
        let mut at = 0;
        while let Some(block) = downward.get(at).copied() {
            for child in self.children(block) {
                parent[child.index()] = Some(block);
                downward.push(*child);
            }
            at += 1;
        }
        (downward, parent)
    }

    /// `frontiers`: the dominance frontier of every block, where its dominance
    /// ends. By the block's number; a block nothing reaches has none.
    pub(crate) fn frontiers(&self, function: &Function, entry: BlockId) -> Vec<Vec<BlockId>> {
        let count = function.blocks.len();
        let (downward, parent) = self.downward(entry, count);
        let mut frontier: Vec<Vec<BlockId>> = vec![Vec::new(); count];
        for block in downward.into_iter().rev() {
            let below = self.children(block).iter();
            let below = below.flat_map(|child| &frontier[child.index()]);
            let ends = function.successors(block).iter().chain(below).copied();
            let ends = ends.filter(|end| parent[end.index()] != Some(block));
            frontier[block.index()] = each_once(ends);
        }
        frontier
    }
}

/// The blocks in the order they come in, each of them once.
fn each_once(blocks: impl Iterator<Item = BlockId>) -> Vec<BlockId> {
    let mut found: Vec<BlockId> = Vec::new();
    for block in blocks {
        if !found.contains(&block) {
            found.push(block);
        }
    }
    found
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
    use super::*;
    use crate::function::NewOp;
    use crate::function::testing::OTHER;
    use crate::kinds::{Cf, Kind};

    /// Blocks that hold one operation each, which leads where `leads` says.
    fn blocks(leads: &[&[u32]]) -> Function {
        let mut function = Function::new(Vec::new());
        for successors in leads {
            let block = function.append_block(&[]);
            let successors: Vec<BlockId> = successors.iter().map(|to| BlockId(*to)).collect();
            let kind: Kind = match successors.len() {
                0 => OTHER.into(),
                1 => Cf::Branch.into(),
                _ => Cf::CondBranch { handed: [0, 0] }.into(),
            };
            function.append_op(block, NewOp::reading(kind, &[]).leading_to(&successors));
        }
        function
    }

    fn numbers(blocks: &[BlockId]) -> Vec<u32> {
        blocks.iter().map(|block| block.0).collect()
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
