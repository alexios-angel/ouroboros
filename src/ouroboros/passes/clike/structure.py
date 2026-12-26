"""Raises a function's blocks and branches straight to the statements of C: `if`, loops,
`switch`, `break`, `continue` and `return`, with no variable that says which way to go on.

The blocks are taken along the dominator tree, after Ramsey's "Beyond Relooper" (ICFP
2022), read for its idea: what is reached from one place is written there, and what several
ways meet at, after the block all of them come through. Before that, tests that share a way
out are joined as `&&` and `||` join them. A short way out of the function is written again
wherever a jump goes to it.

A jump that leaves more than one loop, or passes what comes next, is a `goto`. Each goes on
to a statement further down, in a block that the `goto` stands in: none goes back, and none
goes into a block.

A loop entered in more than one place is given one first, by `entries`. A function with a
computed jump is left to the lifting the default output has (`structuring` and `merge`),
which numbers the ways on, and is raised from that.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain

from xdsl.dialects import cf, func
from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.core.registry import register_pass, registry
from ouroboros.dialects import clike
from ouroboros.dialects.pcode import BranchIndOp
from ouroboros.passes.clike.idioms import jumps
from ouroboros.passes.clike.variables import away
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.graph.cfg_to_scf import successor_edges
from ouroboros.passes.graph.dominance import Dominators, DominatorTree
from ouroboros.passes.graph.simplify_regions import simplify_regions
from ouroboros.passes.pcode.answered import answer_tests
from ouroboros.passes.pcode.characters import name_characters
from ouroboros.passes.pcode.entries import WAYS, entered_twice, single_entries
from ouroboros.passes.pcode.late_reads import read_late
from ouroboros.passes.pcode.loop_tests import free_tests, restore
from ouroboros.passes.pcode.merge import Merge
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.passes.pcode.statements import Joined, handed_on, is_held, numbered
from ouroboros.passes.pcode.stored import follow_stored
from ouroboros.passes.pcode.straighten import straighten
from ouroboros.passes.pcode.structuring import Structuring
from ouroboros.passes.pcode.to_clike import Raiser
from ouroboros.passes.pcode.unthread import spell_out, unthread

# The most statements of a way out of the function that is written again at each jump to it.
SHORT = 4
# How a block goes on, which is not written as a statement of its own.
_GOES_ON = (cf.BranchOp, cf.ConditionalBranchOp, cf.SwitchOp)


class Unshaped(Exception):
    """A function that is not written as statements here."""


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
    """A way on, the values it hands to the arguments of the block it goes to, and the
    numbers a `switch` takes it for."""

    to: Node
    values: Sequence[SSAValue]
    numbers: list[int] = field(default_factory=list)


@dataclass(eq=False, slots=True)
class Node:
    """A block, how many statements it is written as, and its ways on. With a `test` there
    are two: where it holds, and where it does not. A `switch` has its default first."""

    block: Block
    work: int
    exits: list[Edge] = field(default_factory=list)
    test: Test | None = None

    @property
    def short(self) -> bool:
        """Whether it leaves the function after next to no work, what it is handed being set
        before that."""
        handed = sum(bool(argument.uses) for argument in self.block.args)
        return not self.exits and self.work + handed <= SHORT


def following(node: Node) -> list[Node]:
    return [edge.to for edge in node.exits]


def alike(one: Edge, other: Edge) -> bool:
    """Whether two edges go to one place and hand it the same values."""
    return (one.to, *one.values) == (other.to, *other.values)


def told_apart(ways: Sequence[Edge], op: cf.SwitchOp) -> list[Edge]:
    """The ways on of a `switch` that differ, its default first, each with its numbers."""
    default, *cases = ways
    found = {(default.to, *default.values): default}
    for edge, number in zip(cases, numbered(op)[2], strict=True):
        found.setdefault((edge.to, *edge.values), edge).numbers.append(number)
    return list(found.values())


def nodes_of(region: Region, work_of: Callable[[Block], int]) -> list[Node]:
    """A node for each block that is reached, the first block's first."""
    found = {block: Node(block, work_of(block)) for block in DominatorTree(region).order}
    for block, node in found.items():
        node.exits = [Edge(found[edge.successor], edge.operands) for edge in successor_edges(block)]
        last = block.last_op
        if isinstance(last, cf.ConditionalBranchOp):
            node.test = Truth(last.cond)
        elif isinstance(last, cf.SwitchOp):
            node.exits = told_apart(node.exits, last)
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
    """The ways through a function, with its loops and what each block alone leads to."""

    def __init__(self, region: Region, work_of: Callable[[Block], int]) -> None:
        nodes = nodes_of(region, work_of)
        entering = Counter(to for node in nodes for to in following(node))
        for node in reversed(nodes):
            while taken_in(node, entering):
                pass
        self.entry = nodes[0]
        self.tree = Dominators(self.entry, following)
        self.place = {node: index for index, node in enumerate(self.tree.order)}
        # How many ways lead to a node, those back to the start of a loop left out.
        self.entering: Counter[Node] = Counter()
        # The nodes of each loop, by the one it starts with.
        self.loops: dict[Node, set[Node]] = {}
        self._find_loops()

    def _find_loops(self) -> None:
        ways = [(node, to) for node in self.tree.order for to in following(node)]
        before: dict[Node, list[Node]] = {node: [] for node in self.tree.order}
        for node, to in ways:
            before[to].append(node)
        for node, to in ways:
            if self.place[to] > self.place[node]:
                self.entering[to] += 1
            else:
                self._add_turn(node, to, before)

    def _add_turn(self, last: Node, first: Node, before: dict[Node, list[Node]]) -> None:
        """Add what lies between `first` and `last`, which goes back to it, to its loop."""
        if last is not first and not self.tree.properly_dominates(first, last):
            raise Unshaped("a loop is entered in more than one place")
        body = self.loops.setdefault(first, {first})
        work = [last]
        while work:
            node = work.pop()
            if node not in body:
                body.add(node)
                work += before[node]

    def held(self, nodes: Iterable[Node]) -> set[Node]:
        """`nodes` and everything only reached through one of them."""
        return {inner for node in nodes for inner in self.tree.subtree(node)}

    def left(self, body: set[Node]) -> list[Node]:
        """What a loop is left to and only its nodes lead to, in order."""
        found = {child for node in body for child in self.tree.children[node]} - body
        return sorted(found, key=self.place.__getitem__)

    def ways_out(self, nodes: set[Node]) -> set[Node]:
        """Where control goes from `nodes` that is none of them, a short way out of the
        function left aside."""
        return {to for node in nodes for to in following(node) if to not in nodes and not to.short}

    def leaps(self, nodes: set[Node], known: Container[Node | None]) -> int:
        """How many jumps from `nodes` go to none of them nor of `known`, a short way out of
        the function left aside."""
        ways = (to for node in nodes for to in following(node) if to not in nodes)
        return sum(to not in known and not to.short for to in ways)

    def onward(self, nodes: Sequence[Node]) -> list[Node]:
        """The first of `nodes`, which are in order, and those that control comes to from it."""
        found = list(nodes[:1])
        for node in nodes[1:]:
            if node.short or node in self.ways_out(self.held(found)):
                found.append(node)
        return found

    def weight(self, node: Node) -> int:
        """How many choices are made in what is only reached through `node`."""
        return sum(len(inner.exits) > 1 for inner in self.tree.subtree(node))


def in_order(ways: Sequence[Edge], falls: Mapping[Node, Node]) -> list[Edge]:
    """The ways on of a `switch`, each that goes on into another just before that one, and
    the default last."""
    default, *cases = ways
    starts = {edge.to: edge for edge in ways}
    lines = [[edge] for edge in (*cases, default) if edge.to not in falls.values()]
    for line in lines:
        while line[-1].to in falls:
            line.append(starts[falls[line[-1].to]])
    lines.sort(key=lambda line: line[-1] is default)
    return [edge for line in lines for edge in line]


# Statements


@dataclass(frozen=True, slots=True)
class Where:
    """Where control goes from the end of the statements being made, by `break`, and by
    `continue`. A `break` that is one of `settled` sets nothing: every way out of the loop
    hands on the same, which is set after it."""

    next: Node | None = None
    stop: Node | None = None
    again: Node | None = None
    settled: Sequence[Edge] = ()


class Shaper(Raiser):
    """Builds the `clike` form of a function of blocks and branches."""

    graph: Graph

    def __init__(self, context: FunctionContext, function: func.FuncOp) -> None:
        super().__init__(context, function)
        # Nodes that are written after a loop, so that nothing within writes them as what its
        # own ways meet at, and those that control gets to by `break` or by going on.
        self.placed: set[Node] = set()
        self.reached: set[Node] = set()
        # The first nodes of the loops that have begun.
        self.begun: set[Node] = set()

    def webs(self, ops: Sequence[Operation]) -> Joined:
        """What a value is handed on to is one variable with it, and has the sign it has."""
        webs = Joined()
        for target, source in chain.from_iterable(map(handed_on, ops)):
            if is_held(source):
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
        if node in self.graph.loops:
            self.turns(node, where)
        else:
            self.onto(node, where)
        # A loop's way back to its start asks for no second copy of it.
        self.reached.discard(node)

    def onto(self, node: Node, where: Where, side: int | None = None) -> None:
        """A node's own statements and its ways on, or the one at `side` where the other is
        seen to, then what those meet at."""
        for op in node.block.ops:
            if not isinstance(op, _GOES_ON):
                self.statement(op)
        meets = self.meets(node)
        if len(node.exits) > 1 and node.test is None:
            self.cases(node, meets, where)
            return
        inner = replace(where, next=meets[0]) if meets else where
        if node.test is not None and side is None:
            self.fork(node.test, node.exits, inner)
        elif node.exits:
            self.follow(node.exits[side or 0], inner)
        self.chain(meets, where)

    def meets(self, node: Node) -> list[Node]:
        """The nodes that several ways through `node` lead to, in order. A short way out of
        the function is one where nothing goes on past `node`, as a loop does from its start,
        and comes last."""
        graph = self.graph
        found = [
            child
            for child in graph.tree.children[node]
            if graph.entering[child] > 1 and child not in self.placed
        ]
        if any(child.short for child in found) and (
            node in graph.loops or graph.ways_out(graph.held([node]))
        ):
            found = [child for child in found if not child.short]
        return sorted(found, key=lambda child: (child.short, graph.place[child]))

    def chain(self, nodes: Sequence[Node], where: Where) -> None:
        """Nodes one after another, each going on to the next."""
        for node, after in zip(nodes, [*nodes[1:], where.next], strict=False):
            if node in self.reached:
                self.labelled(node.block)
                self.tree(node, replace(where, next=after))

    def follow(self, edge: Edge, where: Where) -> None:
        """The jump an edge is, or what it leads to where nothing else does."""
        to = edge.to
        if to.short and to is not where.next and to is not where.stop:
            self.again(edge)
            return
        if edge not in where.settled:
            self.hand_on(edge)
        turns = to in self.begun
        if to is where.next or to is where.stop or to is where.again:
            if to is not where.next:
                self.emit(clike.BreakOp() if to is where.stop else clike.ContinueOp())
        elif turns or self.graph.entering[to] > 1:
            self.leap(to if turns else to.block)
        else:
            self.tree(to, where)
            return
        self.reached.add(to)

    def leap(self, to: Node | Block) -> None:
        """A `goto` to where a block is written after this, or, given the first node of a
        loop, to the end of that loop's statements, from where its next turn begins."""
        self.emit(
            clike.GotoOp(properties={"label": StringAttr(self.label(to))}, regions=[Region()])
        )

    def labelled(self, to: Node | Block) -> None:
        """The label of where the statements before this jump to, if any do."""
        if to in self.labels:
            self.emit(clike.LabelOp(properties={"label": StringAttr(self.label(to))}))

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
            made = self.binary(symbol, made, self.tested(part, negate), clike.BOOL)
        return made

    # Loops

    def turns(self, head: Node, where: Where) -> None:
        """A loop, left to the first of what comes after it by `break`, or by its test where
        it begins with one that sets nothing as it leaves."""
        after = self.after(head, where)
        self.placed.update(after)
        stop = after[0] if after else where.next
        inside = self.graph.held([head]) - self.graph.held(after)
        out = [edge for node in inside for edge in node.exits if edge.to is stop]
        settled = out if all(alike(out[0], edge) for edge in out) else []
        test, side = partial(self.const, 1, 32), None
        if head.test is not None and head.work == 0:
            leaving = [edge in settled for edge in head.exits]
            if any(leaving):
                side = leaving.index(False)
                test = partial(self.tested, head.test, side == 1)
                self.reached.add(out[0].to)
        body = self.collected(partial(self.turn, head, Where(head, stop, head, settled), side))
        loop = clike.WhileOp(regions=[self.expressed(test), Region(body)])
        self.emit(loop)
        if settled and (side is not None or jumps(loop, clike.BreakOp)):
            self.hand_on(settled[0])
        self.chain(after, where)

    def turn(self, head: Node, where: Where, side: int | None) -> None:
        """The statements of a loop."""
        self.begun.add(head)
        self.onto(head, where, side)
        self.labelled(head)

    def after(self, head: Node, where: Where) -> list[Node]:
        """What is written after the loop that starts with `head`, of what only it leads to:
        what leaves the fewest jumps to elsewhere, which is where its ways out meet, or else
        the way out with the most to follow. What that leads to of the others follows it.
        Every other way out is written where it leaves."""
        graph, body = self.graph, self.graph.loops[head]
        left = [node for node in graph.left(body) if node not in self.placed]
        own = {edge.to for edge in head.exits}

        def rank(after: list[Node]) -> tuple[bool, int, bool]:
            node = after[0]
            alone = graph.entering[node] < 2 or node.short
            return alone, -graph.weight(node), node not in own

        def leaps(after: list[Node]) -> int:
            inside = body | graph.held(node for node in left if node not in after)
            return graph.leaps(inside, [after[0] if after else where.next])

        found = [
            graph.onward([node, *(later for later in left[at:] if not later.short)])
            for at, node in enumerate(left, 1)
        ]
        return min([*sorted(found, key=rank), []], key=leaps)

    # A choice of several

    def cases(self, node: Node, meets: Sequence[Node], where: Where) -> None:
        """A `switch`, with as much as can be written after it."""
        op = node.block.last_op
        assert isinstance(op, cf.SwitchOp)
        after, falls = self.laid_out(node, meets, where)
        inner = Where(stop=after[0] if after else where.next, again=where.again)
        for edge in node.exits:
            if edge.to in falls.values():
                # The case before it hands it values of its own.
                self.hand_on(edge)
        test = self.choice(op)[0]
        *cases, default = in_order(node.exits, falls)
        regions: list[Region] = []
        for edge in cases:
            body = self.case(edge, falls, inner)
            if edge.to not in falls and not away(body.last_op, set()):
                body.add_op(clike.BreakOp())
            regions += [*(Region(Block()) for _ in edge.numbers[1:]), Region(body)]
        self.emit(
            clike.SwitchOp(
                properties={
                    "values": ArrayAttr(IntAttr(at) for edge in cases for at in edge.numbers)
                },
                regions=[test, Region(self.case(default, falls, inner)), regions],
            )
        )
        self.chain(after, where)

    def case(self, edge: Edge, falls: Mapping[Node, Node], where: Where) -> Block:
        """What is done where a `switch` takes an edge. A case that another goes on into
        begins where that does, with what it is handed set before."""
        entered = edge.to in falls.values()
        made = partial(self.tree, edge.to) if entered else partial(self.follow, edge)
        return self.collected(partial(made, replace(where, next=falls.get(edge.to, where.stop))))

    def laid_out(
        self, node: Node, meets: Sequence[Node], where: Where
    ) -> tuple[Sequence[Node], dict[Node, Node]]:
        """What is written after a `switch`, and which case goes on into which: what leaves
        the fewest jumps to elsewhere. All that several cases lead to can always be written
        after it."""
        graph = self.graph
        own = set(graph.tree.children[node]) - self.placed
        found: list[tuple[Sequence[Node], dict[Node, Node]]] = []
        for start in range(len(meets) + 1):
            after = graph.onward(meets[start:])
            falls = self.falls(node, own - set(after))
            if falls is not None:
                found.append((after, falls))

        def leaps(layout: tuple[Sequence[Node], dict[Node, Node]]) -> int:
            after = layout[0]
            inside = {node} | graph.held(own - set(after))
            return graph.leaps(inside, [after[0] if after else where.next, where.again])

        return min([*found, (meets, {})], key=leaps)

    def falls(self, node: Node, inside: set[Node]) -> dict[Node, Node] | None:
        """Which case goes on into which with `inside` written in the `switch`, by where each
        starts. None where a jump from one to another needs more than that."""
        graph = self.graph
        starts = [edge.to for edge in node.exits if edge.to in inside and not edge.to.short]
        if len(starts) > len(set(starts)):
            return None
        found: dict[Node, Node] = {}
        for to in starts:
            ways = inside & graph.ways_out(graph.held([to]))
            if len(ways) > 1 or not ways.issubset(starts) or (ways and to is node.exits[0].to):
                return None
            if ways:
                found[to] = ways.pop()
        return found if len(set(found.values())) == len(found) else None


_NESTS = (clike.IfOp, clike.WhileOp, clike.DoOp, clike.ForOp, clike.SwitchOp)


def tangle(region: Region, depth: int = 0) -> tuple[int, int]:
    """How hard statements are to follow: one for each jump, and for each test and loop one
    and one more for each it stands in; and how many operations they are."""
    points = 0
    size = 0
    for op in chain.from_iterable(block.ops for block in region.blocks):
        size += 1
        deeper = isinstance(op, _NESTS)
        points += 1 + depth if deeper else isinstance(op, clike.GotoOp)
        for inner in op.regions:
            more = tangle(inner, depth + deeper)
            points, size = points + more[0], size + more[1]
    return points, size


# How many loops of a function have each way tried.
TRIED = 3
# The passes that settle how many tests and jumps are left.
SETTLE = ("c_copies", "c_returns", "c_coalesce", "c_loops", "c_flat", "c_guards")


def settled(made: clike.FuncOp, context: FunctionContext) -> tuple[int, int]:
    """The `tangle` of a function once the passes after this one had their go at it."""
    module = ModuleOp([made.clone()])
    apart = replace(context, notes=dict(context.notes))
    for name in SETTLE:
        registry.get("passes", name).apply(module, apart)
    return tangle(module.body)


def shaped(function: func.FuncOp, context: FunctionContext) -> clike.FuncOp | None:
    """The function with its blocks written as statements, or None where that is not done
    here. A loop entered in two places is given the one that leaves least to follow."""
    body = function.body
    simplify_regions([body])
    if any(isinstance(op, BranchIndOp) for op in body.walk()):
        return None
    straighten(body)
    told = follow_stored(body, context.analysis.program) | name_characters(body)
    if told | answer_tests(body) | spell_out(body):
        simplify(body)
        straighten(body)
    while unthread(body):
        straighten(body)
    if entered_twice(body) is None:
        return written(function, [], context)
    asked = single_entries(function.clone().body) or 0
    plan: list[int] = []
    best = written(function.clone(), plan, context)
    for _ in range(min(asked, TRIED)):
        tried = [(best, 0)]
        tried += [(written(function.clone(), [*plan, way], context), way) for way in range(1, WAYS)]
        found = [(made, way) for made, way in tried if made is not None]
        if not found:
            return None
        best, way = min(found, key=lambda each: settled(each[0], context))
        plan.append(way)
    return best


def written(
    function: func.FuncOp, plan: Sequence[int], context: FunctionContext
) -> clike.FuncOp | None:
    """The function as statements, each loop entered in two places given one by `plan`."""
    body = function.body
    if single_entries(body, plan) is None:
        return None
    restore(body)
    free_tests(body)
    read_late(body, context.analysis.program)
    try:
        return Shaper(context, function).raised()
    except Unshaped:
        return None


@register_pass
class RaiseToC:
    """Raises a function to the `clike` dialect."""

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
