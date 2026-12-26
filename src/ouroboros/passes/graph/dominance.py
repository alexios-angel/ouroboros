"""Dominator trees of regions, with the caching MLIR's DominanceInfo has.

The trees are built the way LLVM builds them, so walking one meets blocks in the
order LLVM's walk does: a block's children are ordered by when a depth-first walk
of the control flow first reached them. A tree is kept until `invalidate`, and a
stale tree answers as LLVM's does: a block it has never seen is unreachable, which
everything dominates and which dominates nothing.

Copied from ctcompile (compile-time-browser, ctcompile/python/ctcompile/analysis/dominance.py),
with the parts for its JavaScript dialect taken out.
"""

from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence
from functools import reduce
from itertools import count

from xdsl.ir import Block, Operation, Region


def successors(block: Block) -> tuple[Block, ...]:
    last = block.last_op
    return tuple(last.successors) if last is not None else ()


def _walked[Node: Hashable](
    entry: Node, following_of: Callable[[Node], Iterable[Node]]
) -> tuple[list[Node], list[Node]]:
    """What can be reached from `entry`, in the order in which a depth-first walk comes to
    it, and in the order in which the walk is done with it."""
    preorder = {entry: None}
    postorder: list[Node] = []
    stack = [(entry, iter(following_of(entry)))]
    while stack:
        node, following = stack[-1]
        new = next((to for to in following if to not in preorder), None)
        if new is None:
            postorder.append(node)
            stack.pop()
        else:
            preorder[new] = None
            stack.append((new, iter(following_of(new))))
    return list(preorder), postorder


def _parents[Node: Hashable](
    postorder: Sequence[Node], following_of: Callable[[Node], Iterable[Node]]
) -> dict[Node, Node]:
    """The nearest node that every way to a node goes through, by Cooper, Harvey and
    Kennedy's "A Simple, Fast Dominance Algorithm"."""
    rank = {node: index for index, node in enumerate(postorder)}
    before: dict[Node, list[Node]] = {node: [] for node in postorder}
    for node in postorder:
        for to in following_of(node):
            before[to].append(node)
    entry = postorder[-1]
    parents = {entry: entry}

    def meet(one: Node, other: Node) -> Node:
        while one is not other:
            while rank[one] < rank[other]:
                one = parents[one]
            while rank[other] < rank[one]:
                other = parents[other]
        return one

    changed = True
    while changed:
        changed = False
        for node in reversed(postorder[:-1]):
            new = reduce(meet, (at for at in before[node] if at in parents))
            changed |= parents.get(node) is not new
            parents[node] = new
    return parents


class Dominators[Node: Hashable]:
    """The dominator tree of a graph: of what can be reached from `entry`, by the ways on
    that `following_of` gives of each node."""

    def __init__(self, entry: Node, following_of: Callable[[Node], Iterable[Node]]) -> None:
        preorder, postorder = _walked(entry, following_of)
        parents = _parents(postorder, following_of)
        # Every node before those it leads to, but for the ways back of a loop.
        self.order = postorder[::-1]
        self.children: dict[Node, list[Node]] = {node: [] for node in preorder}
        for node in preorder:  # in preorder, which is the order LLVM attaches nodes
            if node is not entry:
                self.children[parents[node]].append(node)
        # Entry and exit times of a walk of the tree answer dominance in O(1).
        self._enter: dict[Node, int] = {}
        self._leave: dict[Node, int] = {}
        self._keep_times(entry)

    def _keep_times(self, entry: Node) -> None:
        walk = [(entry, False)]
        for clock in count():
            if not walk:
                break
            node, done = walk.pop()
            if done:
                self._leave[node] = clock
                continue
            self._enter[node] = clock
            walk.append((node, True))
            walk += [(child, False) for child in self.children[node]]

    def __contains__(self, node: Node) -> bool:
        return node in self._enter

    def properly_dominates(self, a: Node, b: Node) -> bool:
        if b not in self:
            return True
        if a not in self:
            return False
        return self._enter[a] < self._enter[b] and self._leave[b] < self._leave[a]

    def subtree(self, node: Node) -> Iterator[Node]:
        """`node` and every node it dominates, depth first."""
        stack = [node]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(self.children[node]))


class DominatorTree(Dominators[Block]):
    """The dominator tree of a region's blocks."""

    def __init__(self, region: Region) -> None:
        entry = region.first_block
        assert entry is not None
        super().__init__(entry, successors)


def block_in(region: Region, block: Block | None) -> Block | None:
    """The block of `region` that holds `block`, however deeply."""
    while block is not None and block.parent is not region:
        holder = block.parent.parent if block.parent is not None else None
        block = holder.parent if holder is not None else None
    return block


class Dominance:
    def __init__(self) -> None:
        self._trees: dict[int, tuple[Region, DominatorTree]] = {}

    def invalidate(self, region: Region) -> None:
        self._trees.pop(id(region), None)

    def tree(self, region: Region) -> DominatorTree:
        if id(region) not in self._trees:
            self._trees[id(region)] = (region, DominatorTree(region))
        return self._trees[id(region)][1]

    def op_properly_dominates(self, a: Operation, b: Operation) -> bool:
        """Whether `a` runs before `b` on every path, an operation counting as
        before everything nested in it (MLIR's `properlyDominates` on operations)."""
        if a is b or a.parent is None:
            return False
        region = a.parent.parent
        current: Operation | None = b
        while current is not None and (
            current.parent is None or current.parent.parent is not region
        ):
            current = current.parent_op()
        if current is None:
            return False
        if current is a:
            return True
        if current.parent is a.parent:
            # ponytail: a walk along the block; index the operations if a long
            # block makes this slow.
            following = a.next_op
            while following is not None and following is not current:
                following = following.next_op
            return following is current
        assert current.parent is not None
        return self.dominates(a.parent, current.parent)

    def dominates(self, a: Block, b: Block) -> bool:
        if a is b:
            return True
        region = a.parent
        assert region is not None
        inner = block_in(region, b)
        if inner is None:
            return False
        if inner is not b and inner is a:
            return True
        return self.tree(region).properly_dominates(a, inner)
