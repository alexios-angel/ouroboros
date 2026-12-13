"""Slices: the instructions a value depends on, or that depend on it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ouroboros.analysis.dataflow.defs import ENTRY, Definitions
from ouroboros.analysis.dataflow.graph import Graph, Point, function_graph
from ouroboros.sleigh.types import Varnode

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis


class Slicer:
    """Slices within one function, following data and the branches that decide what runs."""

    def __init__(self, analysis: Analysis, entry: int) -> None:
        self.analysis = analysis
        self.graph: Graph = function_graph(analysis, entry)
        self.definitions = Definitions(analysis, self.graph)
        self._control = self.graph.control_dependence()

    def _node_of(self, point: Point) -> Point:
        return max(one for one in self.graph.nodes if one[0] == point[0] and one[1] <= point[1])

    def _points(self, address: int) -> list[Point]:
        return sorted(point for point in self.definitions.reads if point[0] == address)

    def backward(self, address: int, register: str | None = None) -> list[int]:
        """The addresses of the instructions that what `address` reads depends on.

        With `register`, only that register's value before `address` is followed.
        """
        definitions = self.definitions
        work: list[Point] = []
        if register is None:
            work.extend(self._points(address))
        else:
            place = self.analysis.language.register(register)
            if place is None:
                raise KeyError(register)
            keys = set(definitions.values._keys(Varnode(*place)))
            first = self._points(address)[0]
            before = dict(definitions.before.get(self._node_of(first), {}))
            for key in keys:
                work.extend(point for point in before.get(key, ()) if point != ENTRY)
        seen: set[Point] = set()
        while work:
            point = work.pop()
            if point in seen or point == ENTRY:
                continue
            seen.add(point)
            for points in definitions.reaching(point).values():
                work.extend(points)
            for branch in self._control.get(self._node_of(point), ()):
                node = self.graph.nodes[branch]
                work.append(node.point(len(node.ops) - 1))
        return sorted({point[0] for point in seen})

    def forward(self, address: int) -> list[int]:
        """The addresses of the instructions that depend on what `address` writes."""
        uses = self.definitions.uses()
        controlled: dict[Point, set[Point]] = {}
        for node, branches in self._control.items():
            for branch in branches:
                controlled.setdefault(branch, set()).add(node)
        work = self._points(address)
        seen: set[Point] = set()
        while work:
            point = work.pop()
            if point in seen:
                continue
            seen.add(point)
            work.extend(uses.get(point, ()))
            node = self.graph.nodes[self._node_of(point)]
            if node.point(len(node.ops) - 1) == point:
                # A branch: everything it decides depends on it.
                for label in controlled.get(node.label, ()):
                    other = self.graph.nodes[label]
                    work.extend(other.point(index) for index in range(len(other.ops)))
        return sorted({point[0] for point in seen})
