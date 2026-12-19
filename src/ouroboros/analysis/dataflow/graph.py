"""The p-code of one function as a graph, and the graph questions analyses ask.

A node is a straight run of operations inside one instruction. Its label is
the instruction's address and the index of its first operation, so a branch
inside an instruction (a conditional move, a repeated string operation) is
an edge like any other.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ouroboros.sleigh.types import (
    BRANCH,
    BRANCHIND,
    CBRANCH,
    CONST_SPACE,
    RETURN,
    RawPcodeOp,
)

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

Point = tuple[int, int]


@dataclass(slots=True)
class Node:
    label: Point
    ops: list[RawPcodeOp]
    successors: list[Point] = field(default_factory=list)
    predecessors: list[Point] = field(default_factory=list)

    def point(self, index: int) -> Point:
        """The label of the operation `index` places into this node."""
        return self.label[0], self.label[1] + index


@dataclass(slots=True)
class Graph:
    entry: Point
    nodes: dict[Point, Node]
    # Nodes that end the function: a return, a jump out, or a call that does not come back.
    exits: list[Point]

    def order(self, backward: bool = False) -> list[Point]:
        """Reverse post-order from the entry, or from the exits when `backward`."""
        seen: set[Point] = set()
        out: list[Point] = []
        roots = self.exits if backward else [self.entry]
        for root in roots:
            stack: list[tuple[Point, int]] = [(root, 0)]
            seen.add(root)
            while stack:
                label, at = stack[-1]
                node = self.nodes[label]
                nexts = node.predecessors if backward else node.successors
                if at < len(nexts):
                    stack[-1] = (label, at + 1)
                    if nexts[at] not in seen:
                        seen.add(nexts[at])
                        stack.append((nexts[at], 0))
                else:
                    out.append(label)
                    stack.pop()
        return out[::-1]

    def dominators(self, backward: bool = False) -> dict[Point, Point | None]:
        """Each node's immediate dominator; post-dominator when `backward`.

        The roots map to None. With several exits the post-dominators are
        those of a graph with one exit after them all.
        """
        order = self.order(backward)
        number = {label: at for at, label in enumerate(order)}
        roots = set(self.exits if backward else [self.entry])
        top: Point = (-1, -1)  # stands for the single root above every real root
        found: dict[Point, Point] = {root: top for root in roots if root in number}
        number[top] = -1

        def meet(a: Point, b: Point) -> Point:
            while a != b:
                while number[a] > number[b]:
                    a = found[a]
                while number[b] > number[a]:
                    b = found[b]
            return a

        changed = True
        while changed:
            changed = False
            for label in order:
                if label in roots:
                    continue
                node = self.nodes[label]
                before = [p for p in (node.successors if backward else node.predecessors)]
                new: Point | None = None
                for other in before:
                    if other in found:
                        new = other if new is None else meet(new, other)
                if new is not None and found.get(label) != new:
                    found[label] = new
                    changed = True
        return {label: (None if up == top else up) for label, up in found.items()}

    def loops(self) -> dict[Point, set[Point]]:
        """Natural loops: each header with the nodes of its body."""
        idom = self.dominators()

        def dominates(a: Point, b: Point | None) -> bool:
            while b is not None:
                if a == b:
                    return True
                b = idom.get(b)
            return False

        loops: dict[Point, set[Point]] = {}
        for label in self.order():
            for header in self.nodes[label].successors:
                if not dominates(header, label):
                    continue
                body = loops.setdefault(header, {header})
                work = [label]
                while work:
                    at = work.pop()
                    if at not in body:
                        body.add(at)
                        work.extend(self.nodes[at].predecessors)
        return loops

    def control_dependence(self) -> dict[Point, set[Point]]:
        """For each node, the branching nodes that decide whether it runs."""
        ipdom = self.dominators(backward=True)
        found: dict[Point, set[Point]] = {label: set() for label in self.nodes}
        for label, node in self.nodes.items():
            if len(node.successors) < 2:
                continue
            for successor in node.successors:
                # Everything from the successor up to the branch's own post-dominator hangs on it.
                at: Point | None = successor
                while at is not None and at != ipdom.get(label):
                    found[at].add(label)
                    at = ipdom.get(at)
        return found


def _step(op: RawPcodeOp) -> int:
    target = op.inputs[0]
    bits = 8 * target.size
    return target.offset - (1 << bits) if target.offset >> (bits - 1) else target.offset


def function_graph(analysis: Analysis, entry: int) -> Graph:
    """The graph of the function at `entry`, from its blocks in the project file."""
    program = analysis.program
    blocks = program.execute(
        "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
    ).fetchall()
    starts = {start for start, _ in blocks}
    nodes: dict[Point, Node] = {}
    exits: list[Point] = []
    for start, stop in blocks:
        rows = list(program.instructions(start, stop))
        for at, row in enumerate(rows):
            address = row.address
            _, ops = analysis.pcode(address)
            # Where control goes when it runs off the end of this instruction.
            if at + 1 < len(rows):
                after: Point | None = (rows[at + 1].address, 0)
            else:
                after = (stop, 0) if row.fallthrough and stop in starts else None
            leaders = {0}
            for index, op in enumerate(ops):
                if op.opcode in (BRANCH, CBRANCH, BRANCHIND, RETURN):
                    leaders.add(index + 1)
                    if op.opcode in (BRANCH, CBRANCH) and op.inputs[0].space == CONST_SPACE:
                        leaders.add(index + _step(op))
            cuts = sorted(leader for leader in leaders if 0 <= leader < len(ops)) or [0]

            def place(
                index: int,
                address: int = address,
                after: Point | None = after,
                count: int = len(ops),
            ) -> Point | None:
                return (address, index) if 0 <= index < count else after

            for number, first in enumerate(cuts):
                last = cuts[number + 1] if number + 1 < len(cuts) else len(ops)
                node = Node((address, first), ops[first:last])
                nodes[(address, first)] = node
                tail = ops[last - 1] if last > first else None
                code = tail.opcode if tail is not None else -1
                goes: list[Point | None] = []
                leaves = False
                if tail is not None and code in (BRANCH, CBRANCH):
                    target = tail.inputs[0]
                    if target.space == CONST_SPACE:
                        goes.append(place(last - 1 + _step(tail)))
                    elif target.offset in starts:
                        goes.append((target.offset, 0))
                    else:
                        leaves = True
                    if code == CBRANCH:
                        goes.append(place(last))
                elif code == BRANCHIND:
                    jumps = [x.target for x in program.xrefs_from(address) if x.kind == "jump"]
                    goes.extend((target, 0) for target in jumps if target in starts)
                    leaves = not goes
                elif code == RETURN:
                    leaves = True
                else:
                    goes.append(place(last))
                for label in goes:
                    if label is None:
                        leaves = True
                    elif label not in node.successors:
                        node.successors.append(label)
                if leaves:
                    exits.append(node.label)
    for label, node in nodes.items():
        node.successors = [successor for successor in node.successors if successor in nodes]
        for successor in node.successors:
            nodes[successor].predecessors.append(label)
    return Graph((entry, 0), nodes, exits)
