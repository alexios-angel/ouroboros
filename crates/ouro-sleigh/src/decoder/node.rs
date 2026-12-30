//! The tree of constructors that one instruction resolves to.

use std::cell::Cell;
use std::mem;
use std::ops::{Index, IndexMut};

use crate::Number;
use crate::image::ConstructorId;
use crate::pcode::CONST_SPACE;

/// The place of a node in its [`Tree`].
pub(super) type NodeId = u32;

/// The varnode that holds the address of a memory operand, and where its value is loaded.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Pointer {
    /// The space of the varnode that holds the address.
    pub space: u32,
    /// The size of that varnode.
    pub size: Number,
    /// The space of the temporary that the p-code loads the memory into.
    pub temp_space: u32,
    /// Where that temporary starts.
    pub temp_offset: Number,
}

/// What a node stands for in p-code.
///
/// With no `pointer` it is a varnode: `space`, `value` and `size`. With one it
/// is memory in `space`, at the address the pointer's varnode holds, and
/// `value` is that varnode's offset.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Handle {
    /// Index of the space of the varnode, or of the memory.
    pub space: u32,
    /// How many bytes it is; zero for a number that has no size of its own.
    pub size: Number,
    /// The varnode's offset, a number, or the offset of the varnode that holds the address.
    pub value: Number,
    /// What holds the address, for memory at a computed one.
    pub pointer: Option<Pointer>,
}

impl Handle {
    /// What p-code sees of the operand: the space and offset of the varnode
    /// itself, or of the temporary that its memory was loaded into.
    pub(super) fn seen(&self) -> (u32, Number) {
        match &self.pointer {
            None => (self.space, self.value),
            Some(pointer) => (pointer.temp_space, pointer.temp_offset),
        }
    }

    /// The constant `value`, of no size yet.
    pub(super) fn constant(value: Number) -> Self {
        Self {
            space: CONST_SPACE,
            size: 0,
            value,
            pointer: None,
        }
    }

    /// The varnode at `value` in `space`.
    pub(super) fn varnode(space: u32, value: Number, size: Number) -> Self {
        Self {
            space,
            size,
            value,
            pointer: None,
        }
    }
}

/// One constructor of the tree, or one operand that is not a constructor.
#[derive(Clone, Debug)]
pub(super) struct Node {
    /// The constructor picked here. `None` for an operand defined by a symbol or an expression.
    pub constructor: Option<ConstructorId>,
    pub parent: Option<NodeId>,
    /// Where the node's bytes start, counted from the instruction's first byte.
    pub offset: u32,
    pub length: u32,
    /// The node's children lie side by side in the tree, from here on.
    first_child: NodeId,
    /// How many of them are made. Resolution makes them one at a time, and an
    /// expression may only look at those already there.
    children: u32,
    pub handle: Handle,
    /// Whether the value of the handle is another one in other instructions of the same
    /// form. Only [`super::forms`] asks, and marks the nodes for that.
    pub moves: bool,
}

/// The nodes of one instruction. The root is the instruction's own constructor.
#[derive(Clone, Debug)]
pub(super) struct Tree {
    nodes: Vec<Node>,
}

/// Most instructions have no more nodes than this.
const USUAL_NODES: usize = 16;

thread_local! {
    /// The emptied nodes of a tree this thread dropped. An instruction is
    /// usually decoded, lifted and dropped before the next is decoded, so the
    /// next tree can take these and ask the allocator for nothing.
    static SPARE_NODES: Cell<Vec<Node>> = const { Cell::new(Vec::new()) };
}

impl Tree {
    pub const ROOT: NodeId = 0;

    /// A tree with a root at offset zero and nothing below it.
    pub fn new() -> Self {
        let mut nodes = SPARE_NODES.take();
        if nodes.capacity() == 0 {
            nodes.reserve(USUAL_NODES);
        }
        nodes.push(Node::blank(None, 0));
        Self { nodes }
    }

    /// Set aside room for the `count` children of `parent`. None of them is made yet.
    pub fn reserve_children(&mut self, parent: NodeId, count: usize) {
        self[parent].first_child = self.nodes.len() as NodeId;
        self.nodes
            .extend((0..count).map(|_| Node::blank(Some(parent), 0)));
    }

    /// Make the next child of `parent`, starting at `offset`.
    pub fn make_child(&mut self, parent: NodeId, offset: u32) -> NodeId {
        let child = self[parent].first_child + self[parent].children;
        self[parent].children += 1;
        self[child].offset = offset;
        child
    }

    /// Every node, each after those below it.
    pub fn bottom_up(&self) -> impl Iterator<Item = NodeId> + use<> {
        (0..self.nodes.len() as NodeId).rev()
    }

    /// The parent of a node, and which of its children the node is.
    pub fn place_of(&self, node: NodeId) -> Option<(NodeId, usize)> {
        let parent = self[node].parent?;
        Some((parent, (node - self[parent].first_child) as usize))
    }

    /// Child `index` of `parent`, or `None` when it is not made.
    pub fn child(&self, parent: NodeId, index: usize) -> Option<NodeId> {
        let parent = &self[parent];
        (index < parent.children as usize).then(|| parent.first_child + index as NodeId)
    }
}

impl Drop for Tree {
    /// Leave the nodes for the next tree, unless roomier ones are already kept.
    fn drop(&mut self) {
        let mut nodes = mem::take(&mut self.nodes);
        nodes.clear();
        SPARE_NODES.with(|spare| {
            let kept = spare.take();
            spare.set(if kept.capacity() >= nodes.capacity() {
                kept
            } else {
                nodes
            });
        });
    }
}

impl Node {
    fn blank(parent: Option<NodeId>, offset: u32) -> Self {
        Self {
            constructor: None,
            parent,
            offset,
            length: 0,
            first_child: 0,
            children: 0,
            handle: Handle::constant(0),
            moves: false,
        }
    }
}

impl Index<NodeId> for Tree {
    type Output = Node;

    fn index(&self, id: NodeId) -> &Node {
        &self.nodes[id as usize]
    }
}

impl IndexMut<NodeId> for Tree {
    fn index_mut(&mut self, id: NodeId) -> &mut Node {
        &mut self.nodes[id as usize]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn children_are_seen_only_once_made() {
        let mut tree = Tree::new();
        tree.reserve_children(Tree::ROOT, 2);
        assert_eq!(tree.child(Tree::ROOT, 0), None);
        let first = tree.make_child(Tree::ROOT, 3);
        assert_eq!(tree.child(Tree::ROOT, 0), Some(first));
        assert_eq!(tree.child(Tree::ROOT, 1), None);
        assert_eq!(tree[first].offset, 3);
        assert_eq!(tree[first].parent, Some(Tree::ROOT));

        // A grandchild goes after the room set aside for the root's children.
        tree.reserve_children(first, 1);
        let grandchild = tree.make_child(first, 4);
        let second = tree.make_child(Tree::ROOT, 5);
        assert_eq!((first, second, grandchild), (1, 2, 3));
        assert_eq!(tree[grandchild].parent, Some(first));
        assert_eq!(tree.place_of(second), Some((Tree::ROOT, 1)));
        assert_eq!(tree.place_of(Tree::ROOT), None);
        assert!(tree.bottom_up().eq([3, 2, 1, 0]));
    }

    #[test]
    fn a_new_tree_starts_empty_whatever_was_dropped_before() {
        let mut tree = Tree::new();
        tree.reserve_children(Tree::ROOT, 40);
        tree.make_child(Tree::ROOT, 7);
        drop(tree);

        let tree = Tree::new();
        assert_eq!(tree.nodes.len(), 1);
        // The dropped tree's room was kept.
        assert!(tree.nodes.capacity() >= 41);
        assert_eq!(tree.child(Tree::ROOT, 0), None);
        assert_eq!(tree[Tree::ROOT].offset, 0);
    }
}
