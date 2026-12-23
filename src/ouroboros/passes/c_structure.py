"""Raises a function's blocks and branches straight to the statements of C, with no variable
that says which way to go on.

The blocks are taken along the dominator tree, after Ramsey's "Beyond Relooper" (ICFP
2022), read for its idea: what is reached from one place is written there, and what several
ways meet at, after the block all of them come through. Before that, tests that share a way
out are joined as `&&` and `||` join them. A short way out of the function is written again
wherever a jump goes to it.

A function with a loop or a `switch`, or a jump that only a `goto` could write, is left to
the lifting the default output has (`structuring` and `merge`), which numbers the ways on,
and is raised from that.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain

from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.dialects import c
from ouroboros.dialects.pcode import BranchIndOp, constant
from ouroboros.passes.c_raise import Raiser
from ouroboros.passes.cfg_to_scf import successor_edges
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.dominance import Dominators, DominatorTree
from ouroboros.passes.merge import Merge
from ouroboros.passes.simplify_regions import simplify_regions
from ouroboros.passes.statements import Joined, handed_on
from ouroboros.passes.straighten import straighten
from ouroboros.passes.structuring import Structuring

# The most statements of a way out of the function that is written again at each jump to it.
SHORT = 3
# How a block goes on, which is not written as a statement of its own.
_GOES_ON = (cf.BranchOp, cf.ConditionalBranchOp)


class Unshaped(Exception):
    """A jump that is not written as statements here."""


# Tests


@dataclass(frozen=True, slots=True)
class Truth:
    """A value asked whether it holds, or with `turned` whether it does not."""

    value: SSAValue
    turned: bool = False


@dataclass(frozen=True, slots=True)
class Chain:
    """Tests joined by `&&` or by `||`, worked out in order until one settles it."""

    symbol: str
    parts: tuple[Test, ...]


Test = Truth | Chain
_FLIPPED = {"&&": "||", "||": "&&"}


def opposite(test: Test) -> Test:
    if isinstance(test, Truth):
        return replace(test, turned=not test.turned)
    return Chain(_FLIPPED[test.symbol], tuple(opposite(part) for part in test.parts))


def joined(symbol: str, *tests: Test) -> Chain:
    parts: list[Test] = []
    for test in tests:
        parts += test.parts if isinstance(test, Chain) and test.symbol == symbol else [test]
    return Chain(symbol, tuple(parts))


# The ways through a function


@dataclass(eq=False, slots=True)
class Edge:
    """A way on, and the values it hands to the arguments of the block it goes to."""

    to: Node
    values: Sequence[SSAValue]


@dataclass(eq=False, slots=True)
class Node:
    """A block, how many statements it is written as, and its ways on. With a `test` there
    are two: where it holds, and where it does not."""

    block: Block
    work: int
    exits: list[Edge] = field(default_factory=list)
    test: Test | None = None

    @property
    def short(self) -> bool:
        """Whether it leaves the function after next to no work."""
        return not self.exits and self.work <= SHORT


def following(node: Node) -> list[Node]:
    return [edge.to for edge in node.exits]


def alike(one: Edge, other: Edge) -> bool:
    """Whether two edges go to one place and hand it the same values."""
    return one.to is other.to and all(
        a is b or (constant(a) is not None and constant(a) == constant(b))
        for a, b in zip(one.values, other.values, strict=True)
    )


def nodes_of(region: Region, work_of: Callable[[Block], int]) -> list[Node]:
    """A node for each block that is reached, the first block's first."""
    found = {block: Node(block, work_of(block)) for block in DominatorTree(region).order}
    for block, node in found.items():
        node.exits = [Edge(found[edge.successor], edge.operands) for edge in successor_edges(block)]
        last = block.last_op
        if isinstance(last, cf.ConditionalBranchOp) and alike(*node.exits):
            node.exits.pop()
        elif isinstance(last, cf.ConditionalBranchOp):
            node.test = Truth(last.cond)
    return list(found.values())


def taken_in(node: Node, entering: Counter[Node]) -> bool:
    """Join to the test of `node` that of a block that does nothing else and is reached from
    `node` alone, where both have a way on to one place: `if (a) { if (b) x; }` is
    `if (a && b) x;`. One that is handed something has that to do first."""
    if node.test is None:
        return False
    for side in (0, 1):
        inner, other = node.exits[side].to, node.exits[1 - side]
        if inner.test is None or entering[inner] != 1 or inner.work or inner.block.args:
            continue
        shared = next((at for at, edge in enumerate(inner.exits) if alike(edge, other)), None)
        if shared is None:
            continue
        # `&&` goes on where both hold, and `||` where either does.
        rest = inner.exits[1 - shared]
        onward = inner.test if shared != side else opposite(inner.test)
        node.test = joined("&&" if side == 0 else "||", node.test, onward)
        node.exits = [rest, other] if side == 0 else [other, rest]
        entering[other.to] -= 1
        return True
    return False


class Graph:
    """The ways through a function, and what each block alone leads to."""

    def __init__(self, region: Region, work_of: Callable[[Block], int]) -> None:
        nodes = nodes_of(region, work_of)
        entering = Counter(to for node in nodes for to in following(node))
        for node in reversed(nodes):
            while taken_in(node, entering):
                pass
        self.entry = nodes[0]
        self.tree = Dominators(self.entry, following)
        # How many ways lead to a node.
        self.entering = Counter(to for node in self.tree.order for to in following(node))

    def held(self, nodes: Iterable[Node]) -> set[Node]:
        """`nodes` and everything only reached through one of them."""
        return {inner for node in nodes for inner in self.tree.subtree(node)}

    def ways_out(self, nodes: set[Node]) -> set[Node]:
        """Where control goes from `nodes` that is none of them, a short way out of the
        function left aside."""
        return {to for node in nodes for to in following(node) if to not in nodes and not to.short}


# Statements


@dataclass(frozen=True, slots=True)
class Where:
    """Where control goes from the end of the statements being made."""

    next: Node | None = None


class Shaper(Raiser):
    """Builds the `c` form of a function of blocks and branches."""

    graph: Graph

    def __init__(self, context: FunctionContext, function: func.FuncOp) -> None:
        super().__init__(context, function)
        # Nodes that control gets to by going on.
        self.reached: set[Node] = set()

    def webs(self, ops: Sequence[Operation]) -> Joined:
        """What a value is handed on to is one variable with it, and has the sign it has."""
        webs = Joined()
        for target, source in chain.from_iterable(map(handed_on, ops)):
            if constant(source) is None:
                webs.join(self.sign_key(target), self.sign_key(source))
        return webs

    def work_of(self, block: Block) -> int:
        """How many statements a block is written as, but for how it goes on."""
        kept = [op for op in block.ops if not isinstance(op, _GOES_ON)]
        return sum(
            self.is_statement(op)
            or any(result.uses and result not in self.inline for result in op.results)
            for op in kept
        )

    def blocks(self, region: Region) -> None:
        self.graph = Graph(region, self.work_of)
        self.tree(self.graph.entry, Where())

    def tree(self, node: Node, where: Where) -> None:
        """`node` and everything only reached through it."""
        for op in node.block.ops:
            if not isinstance(op, _GOES_ON):
                self.statement(op)
        meets = self.meets(node)
        inner = replace(where, next=meets[0]) if meets else where
        if node.test is not None:
            self.fork(node.test, node.exits, inner)
        elif node.exits:
            self.follow(node.exits[0], inner)
        self.chain(meets, where)

    def meets(self, node: Node) -> list[Node]:
        """The nodes that several ways through `node` lead to, in order. A short way out of
        the function is one where nothing goes on past `node`, and comes last."""
        graph = self.graph
        found = [child for child in graph.tree.children[node] if graph.entering[child] > 1]
        if any(child.short for child in found) and graph.ways_out(graph.held([node])):
            found = [child for child in found if not child.short]
        return sorted(found, key=lambda child: child.short)

    def chain(self, nodes: Sequence[Node], where: Where) -> None:
        """Nodes one after another, each going on to the next."""
        for node, after in zip(nodes, [*nodes[1:], where.next], strict=False):
            if node in self.reached:
                self.tree(node, replace(where, next=after))

    def follow(self, edge: Edge, where: Where) -> None:
        """The jump an edge is, or what it leads to where nothing else does."""
        to = edge.to
        if to.short and to is not where.next:
            self.again(edge)
            return
        self.hand_on(edge)
        self.reached.add(to)
        if to is where.next:
            return
        if self.graph.entering[to] > 1:
            raise Unshaped("a jump passes what comes next")
        self.tree(to, where)

    def hand_on(self, edge: Edge) -> None:
        self.copies(list(zip(edge.to.block.args, edge.values, strict=True)))

    def again(self, edge: Edge) -> None:
        """A short way out of the function, written with variables of its own."""
        block, places = edge.to.block, self.places
        self.places = {value: place for value, place in places.items() if value not in block.args}
        self.hand_on(edge)
        for op in block.ops:
            self.statement(op)
        self.places = places

    def fork(self, test: Test, exits: Sequence[Edge], where: Where) -> None:
        then, otherwise = (self.collected(partial(self.follow, edge, where)) for edge in exits)
        asked = test.value if isinstance(test, Truth) else None
        self.either(partial(self.tested, test), asked, then, otherwise)

    def tested(self, test: Test, negate: bool = False) -> SSAValue:
        """A test as a truth, the other way round when `negate` is set."""
        if isinstance(test, Truth):
            return self.condition(test.value, test.turned != negate)
        symbol = _FLIPPED[test.symbol] if negate else test.symbol
        made = self.tested(test.parts[0], negate)
        for part in test.parts[1:]:
            made = self.binary(symbol, made, self.tested(part, negate), c.BOOL)
        return made


def shaped(function: func.FuncOp, context: FunctionContext) -> c.FuncOp | None:
    """The function with its blocks written as statements, or None where that is not done
    here."""
    body = function.body
    simplify_regions([body])
    if any(isinstance(op, BranchIndOp | cf.SwitchOp) for op in body.walk()):
        return None
    straighten(body)
    try:
        return Shaper(context, function).raised()
    except Unshaped:
        return None


@register_pass
class RaiseToC:
    """Raises a function to the `c` dialect."""

    name = "c"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        raised = shaped(function, context)
        if raised is None:
            Structuring().apply(module, context)
            Merge().apply(module, context)
            raised = Raiser(context, function).raised()
        block = module.body.block
        block.insert_op_before(raised, function)
        block.erase_op(function, safe_erase=False)
