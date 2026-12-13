"""Which writes reach which reads, and what is still needed, in one function.

Places are single bytes: of a register, of the function's frame, or of a
fixed address. Memory reached through a pointer nobody could resolve is not
followed, so a definition that travels that way is not seen.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ouroboros.analysis.dataflow.engine import solve
from ouroboros.analysis.dataflow.graph import Graph, Node, Point
from ouroboros.analysis.dataflow.values import Key, Values
from ouroboros.sleigh.types import (
    BRANCH,
    CALL,
    CALLIND,
    CBRANCH,
    CONST_SPACE,
    LOAD,
    STORE,
    RawPcodeOp,
)

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

# The point that stands for "held on entry to the function".
ENTRY: Point = (-1, 0)
Reaching = dict[Key, frozenset[Point]]


class Definitions:
    """Reaching definitions of a function, and the uses and definitions of each operation."""

    def __init__(self, analysis: Analysis, graph: Graph, values: Values | None = None) -> None:
        self.analysis = analysis
        self.graph = graph
        self.values = values or Values(analysis, graph)
        self.unique = next(
            space.index for space in analysis.language.spaces if space.name == "unique"
        )
        # What each operation reads and writes, worked out once.
        self.reads: dict[Point, list[Key]] = {}
        self.writes: dict[Point, list[Key]] = {}
        for label, node in graph.nodes.items():
            state = self.values.before.get(label)
            state = None if state is None else dict(state)
            for index, op in enumerate(node.ops):
                point = node.point(index)
                self.reads[point], self.writes[point] = self._places(op, state)
                if state is not None:
                    self.values.step(state, op)
        self.before = solve(graph, {}, self._node, self._join)

    def _places(self, op: RawPcodeOp, state: dict | None) -> tuple[list[Key], list[Key]]:
        values = self.values
        reads: list[Key] = []
        writes: list[Key] = []
        inputs = op.inputs
        if op.opcode in (BRANCH, CBRANCH, CALL):
            # The first input is where to go, not something read.
            inputs = inputs[1:]
        for varnode in inputs:
            if varnode.space != CONST_SPACE:
                reads.extend(values._keys(varnode))
        if op.opcode in (LOAD, STORE) and state is not None:
            address = values.value(state, op.inputs[1])
            if address is not None:
                size = op.output.size if op.opcode == LOAD and op.output else op.inputs[2].size
                (reads if op.opcode == LOAD else writes).extend(values._cells(address, size))
        if op.opcode in (CALL, CALLIND):
            default = self.analysis.conventions.default
            language = self.analysis.language
            for name in default.integer_arguments:
                place = language.register(name)
                if place is not None:
                    reads.extend((place[0], place[1] + index) for index in range(place[2]))
            for varnode in values.killed:
                writes.extend(values._keys(varnode))
        if op.output is not None:
            writes.extend(values._keys(op.output))
        return reads, writes

    @staticmethod
    def _join(a: Reaching, b: Reaching) -> Reaching:
        out = dict(a)
        for key, points in b.items():
            out[key] = out.get(key, frozenset({ENTRY})) | points
        for key in a.keys() - b.keys():
            out[key] = out[key] | {ENTRY}
        return out

    def _node(self, node: Node, state: Reaching) -> Reaching:
        state = dict(state)
        for index in range(len(node.ops)):
            point = node.point(index)
            here = frozenset({point})
            for key in self.writes[point]:
                state[key] = here
        return state

    def reaching(self, point: Point) -> dict[Key, frozenset[Point]]:
        """For each place the operation at `point` reads, the operations whose writes it may see."""
        label = max(one for one in self.graph.nodes if one[0] == point[0] and one[1] <= point[1])
        state = dict(self.before.get(label, {}))
        node = self.graph.nodes[label]
        for index in range(point[1] - label[1]):
            here = frozenset({node.point(index)})
            for key in self.writes[node.point(index)]:
                state[key] = here
        return {key: state.get(key, frozenset({ENTRY})) for key in self.reads[point]}

    def uses(self) -> dict[Point, set[Point]]:
        """For each operation, the operations that read what it wrote."""
        found: dict[Point, set[Point]] = {}
        for point in self.reads:
            for points in self.reaching(point).values():
                for definition in points:
                    found.setdefault(definition, set()).add(point)
        return found

    def live_out(self) -> dict[Point, frozenset[Key]]:
        """The places still needed after each node. Temporaries never outlive an instruction."""

        def transfer(node: Node, after: frozenset[Key]) -> frozenset[Key]:
            live = set(after)
            for index in reversed(range(len(node.ops))):
                point = node.point(index)
                live.difference_update(self.writes[point])
                live.update(self.reads[point])
            return frozenset(key for key in live if key[0] != self.unique or node.label[1])

        return solve(self.graph, frozenset(), transfer, frozenset.union, backward=True)
