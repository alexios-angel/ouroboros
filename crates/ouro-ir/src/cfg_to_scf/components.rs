//! The strongly connected components of a region.

use rustc_hash::FxHashMap;

use crate::function::{BlockId, Function, OpId};

/// What a block is numbered once it is given out in a component: more than
/// any block is on the walk.
const GIVEN_OUT: u64 = 1 << 62;

/// One block on the walk.
struct Frame {
    block: BlockId,
    /// Its last operation when the walk came to it, whose successors are
    /// read as the walk reaches them.
    terminator: Option<OpId>,
    /// How many of its successors were read.
    read: usize,
    /// The lowest number the walk reached from it.
    lowest: u64,
}

/// The strongly connected components that can be reached from a block, each
/// with whether it holds a cycle, one at a time.
///
/// Tarjan's algorithm as `llvm::scc_iterator` runs it: where an operation
/// leads is read when the walk gets there. Whoever asks rewrites the function
/// between two components, and the walk sees those changes, as LLVM's does.
pub(super) struct Components {
    /// The number each block got when the walk first came to it.
    visited: FxHashMap<BlockId, u64>,
    /// The blocks met that are in no component yet.
    pending: Vec<BlockId>,
    walk: Vec<Frame>,
    count: u64,
}

impl Components {
    pub(super) fn from(function: &Function, entry: BlockId) -> Self {
        let mut components = Self {
            visited: FxHashMap::default(),
            pending: Vec::new(),
            walk: Vec::new(),
            count: 0,
        };
        components.visit(function, entry);
        components
    }

    fn visit(&mut self, function: &Function, block: BlockId) {
        self.count += 1;
        self.visited.insert(block, self.count);
        self.pending.push(block);
        self.walk.push(Frame {
            block,
            terminator: function[block].last_op,
            read: 0,
            lowest: self.count,
        });
    }

    /// The next component, the blocks in the order they come off the walk,
    /// and whether it holds a cycle.
    pub(super) fn next(&mut self, function: &Function) -> Option<(Vec<BlockId>, bool)> {
        while !self.walk.is_empty() {
            self.read_successors(function);
            let Frame { block, lowest, .. } = self.walk.pop()?;
            if let Some(above) = self.walk.last_mut() {
                above.lowest = above.lowest.min(lowest);
            }
            if Some(&lowest) != self.visited.get(&block) {
                continue;
            }
            let component = self.give_out(block);
            let has_cycle = component.len() > 1 || function.successors(block).contains(&block);
            return Some((component, has_cycle));
        }
        None
    }

    /// Take the blocks from the last down to `block` off those that are in no
    /// component yet. They are one.
    fn give_out(&mut self, block: BlockId) -> Vec<BlockId> {
        let first = self.pending.iter().rposition(|member| *member == block);
        let component: Vec<BlockId> = self.pending.drain(first.unwrap_or(0)..).rev().collect();
        let members = component.iter().map(|member| (*member, GIVEN_OUT));
        self.visited.extend(members);
        component
    }

    /// Read the successors of the block on top of the walk, going down into
    /// each that was not met before, until one has none left to read.
    fn read_successors(&mut self, function: &Function) {
        while let Some(frame) = self.walk.last_mut() {
            let next = frame
                .terminator
                .and_then(|op| function[op].successors.get(frame.read));
            let Some(child) = next.copied() else {
                return;
            };
            frame.read += 1;
            match self.visited.get(&child) {
                Some(number) => frame.lowest = frame.lowest.min(*number),
                None => self.visit(function, child),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::Build;

    /// Blocks that each end in one operation, which leads where `leads` says.
    fn blocks(leads: &[&[usize]]) -> (Function, Vec<BlockId>) {
        let mut build = Build::new(&[1]);
        let made: Vec<BlockId> = leads.iter().map(|_| build.block(&[])).collect();
        for (block, successors) in made.iter().zip(leads) {
            match successors[..] {
                [] => {
                    build.other(*block, &[], &[]);
                }
                [to] => {
                    build.branch(*block, made[to], &[]);
                }
                [then, other] => {
                    let flag = build.constant(*block, 1, 0);
                    build.split(*block, flag, (made[then], &[]), (made[other], &[]));
                }
                _ => unreachable!("a block of these tests leads two ways at most"),
            }
        }
        (build.done(), made)
    }

    fn all(function: &Function, entry: BlockId) -> Vec<(Vec<u32>, bool)> {
        let mut components = Components::from(function, entry);
        let mut found = Vec::new();
        while let Some((component, has_cycle)) = components.next(function) {
            found.push((component.iter().map(|block| block.0).collect(), has_cycle));
        }
        found
    }

    #[test]
    fn a_loop_is_one_component_and_comes_after_what_it_leads_to() {
        // 0 goes to 1; 1 goes to 2 or 3; 2 goes back to 1; 3 ends.
        let (function, made) = blocks(&[&[1], &[2, 3], &[1], &[]]);
        assert_eq!(
            all(&function, made[0]),
            [(vec![3], false), (vec![2, 1], true), (vec![0], false),]
        );
    }

    #[test]
    fn a_block_that_leads_to_itself_is_a_cycle_alone() {
        let (function, made) = blocks(&[&[1], &[1, 2], &[]]);
        assert_eq!(
            all(&function, made[0]),
            [(vec![2], false), (vec![1], true), (vec![0], false)]
        );
    }

    #[test]
    fn where_a_branch_leads_is_read_when_the_walk_gets_there() {
        // 0 goes to 1 or 2, and both end. Once the walk is back from 1, the
        // branch is told to lead to 0 the other way: 0 is a cycle then.
        let (mut function, made) = blocks(&[&[1, 2], &[], &[]]);
        let mut components = Components::from(&function, made[0]);
        assert_eq!(components.next(&function), Some((vec![made[1]], false)));
        let branch = function[made[0]].last_op.unwrap();
        function.set_successor(branch, 1, made[0]);
        assert_eq!(components.next(&function), Some((vec![made[0]], true)));
        assert_eq!(components.next(&function), None);
    }
}
