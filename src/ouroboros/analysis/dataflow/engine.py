"""One worklist engine for every analysis: states meet at joins until nothing changes."""

from __future__ import annotations

from collections.abc import Callable

from ouroboros.analysis.dataflow.graph import Graph, Node, Point

# How often one node may be visited before its state is given up to `widen`.
VISITS = 40


def solve[S](
    graph: Graph,
    start: S,
    transfer: Callable[[Node, S], S],
    join: Callable[[S, S], S],
    backward: bool = False,
    widen: Callable[[S, S], S] | None = None,
    along: Callable[[Node, S, Point], S | None] | None = None,
) -> dict[Point, S]:
    """The state on entry to each node (on exit from it, when `backward`).

    `start` is the state at the function's entry, or at each of its exits.
    `transfer` gives the state past a node from the state before it and must
    not change its argument. `widen`, given the old and the new state of a
    node visited too often, must give one that stops changing. `along`, given
    a node, the state past it and one successor, gives the state that edge
    carries (what a branch taken that way implies), or None when the edge
    cannot be taken.
    """
    order = graph.order(backward)
    rank = {label: at for at, label in enumerate(order)}
    roots = set(graph.exits) if backward else {graph.entry}
    before: dict[Point, S] = {root: start for root in roots if root in rank}
    visits: dict[Point, int] = {}
    work = set(before)
    while work:
        label = min(work, key=rank.__getitem__)
        work.discard(label)
        node = graph.nodes[label]
        after = transfer(node, before[label])
        for other in node.predecessors if backward else node.successors:
            if other not in rank:
                continue
            carried = after if along is None else along(node, after, other)
            if carried is None:
                continue
            old = before.get(other)
            new = carried if old is None else join(old, carried)
            if old is not None and new == old:
                continue
            visits[other] = visits.get(other, 0) + 1
            if old is not None and widen is not None and visits[other] > VISITS:
                new = widen(old, new)
                if new == old:
                    continue
            before[other] = new
            work.add(other)
    return before
