"""Dominator trees of regions, with the caching MLIR's DominanceInfo has.

The trees are built the way LLVM builds them, so walking one meets blocks in the
order LLVM's walk does: a block's children are ordered by when a depth-first walk
of the control flow first reached them. A tree is kept until `invalidate`, and a
stale tree answers as LLVM's does: a block it has never seen is unreachable, which
everything dominates and which dominates nothing.

Copied from ctcompile (compile-time-browser, ctcompile/python/ctcompile/analysis/dominance.py),
with the parts for its JavaScript dialect taken out.
"""

from collections.abc import Iterator

from xdsl.ir import Block, Operation, Region


def successors(block: Block) -> tuple[Block, ...]:
    last = block.last_op
    return tuple(last.successors) if last is not None else ()


class DominatorTree:
    def __init__(self, region: Region) -> None:
        entry = region.first_block
        assert entry is not None
        # Depth-first preorder, and the postorder the fixpoint below wants.
        preorder: dict[Block, int] = {}
        postorder: list[Block] = []
        stack: list[tuple[Block, Iterator[Block]]] = []

        def visit(block: Block) -> None:
            preorder[block] = len(preorder)
            stack.append((block, iter(successors(block))))

        visit(entry)
        while stack:
            block, following = stack[-1]
            for successor in following:
                if successor not in preorder:
                    visit(successor)
                    break
            else:
                postorder.append(block)
                stack.pop()

        # Cooper, Harvey and Kennedy, "A Simple, Fast Dominance Algorithm".
        rank = {block: index for index, block in enumerate(postorder)}
        predecessors: dict[Block, list[Block]] = {block: [] for block in preorder}
        for block in preorder:
            for successor in successors(block):
                predecessors[successor].append(block)
        idom: dict[Block, Block] = {entry: entry}
        changed = True
        while changed:
            changed = False
            for block in reversed(postorder[:-1]):
                new: Block | None = None
                for predecessor in predecessors[block]:
                    if predecessor not in idom:
                        continue
                    if new is None:
                        new = predecessor
                        continue
                    other = predecessor
                    while new is not other:
                        while rank[new] < rank[other]:
                            new = idom[new]
                        while rank[other] < rank[new]:
                            other = idom[other]
                assert new is not None
                if idom.get(block) is not new:
                    idom[block] = new
                    changed = True

        self.children: dict[Block, list[Block]] = {block: [] for block in preorder}
        for block in preorder:  # in preorder, which is the order LLVM attaches nodes
            if block is not entry:
                self.children[idom[block]].append(block)
        # Entry and exit times of a walk of the tree answer dominance in O(1).
        self._enter: dict[Block, int] = {}
        self._leave: dict[Block, int] = {}
        clock = 0
        walk: list[tuple[Block, bool]] = [(entry, False)]
        while walk:
            block, done = walk.pop()
            clock += 1
            if done:
                self._leave[block] = clock
                continue
            self._enter[block] = clock
            walk.append((block, True))
            walk.extend((child, False) for child in reversed(self.children[block]))

    def __contains__(self, block: Block) -> bool:
        return block in self._enter

    def properly_dominates(self, a: Block, b: Block) -> bool:
        if b not in self:
            return True
        if a not in self:
            return False
        return self._enter[a] < self._enter[b] and self._leave[b] < self._leave[a]

    def subtree(self, block: Block) -> Iterator[Block]:
        """`block` and every block it dominates, depth first."""
        stack = [block]
        while stack:
            block = stack.pop()
            yield block
            stack.extend(reversed(self.children[block]))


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
