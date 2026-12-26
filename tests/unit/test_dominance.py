"""The dominator tree of any graph, held against what dominance means: one node dominates
another when no way there is left with the first one gone."""

import random

import pytest

from ouroboros.passes.graph.dominance import Dominators

Graph = dict[int, list[int]]


def made_up(seed: int) -> Graph:
    """A graph of up to twelve nodes with up to three ways on from each."""
    chosen = random.Random(seed)
    nodes = range(chosen.randint(1, 12))
    return {node: chosen.choices(nodes, k=chosen.randint(0, 3)) for node in nodes}


def reached(graph: Graph, gone: int | None = None, start: int = 0) -> list[int]:
    """What a node leads to, in the order a depth-first walk comes to it."""
    found: list[int] = []
    stack = [start]
    while stack:
        node = stack.pop()
        if node != gone and node not in found:
            found.append(node)
            stack += reversed(graph[node])
    return found


@pytest.mark.parametrize("seed", range(200))
def test_dominance_is_what_it_means(seed: int) -> None:
    graph = made_up(seed)
    tree, inside = Dominators(0, graph.__getitem__), reached(graph)
    above = {node: {a for a in inside if node not in reached(graph, a)} for node in inside}
    assert [node for node in graph if node in tree] == sorted(inside)
    for node in inside:
        under = {other for other in inside if node in above[other]}
        assert set(tree.subtree(node)) == under
        inner = [each for child in tree.children[node] for each in tree.subtree(child)]
        assert list(tree.subtree(node)) == [node, *inner]
        assert {b for b in inside if tree.properly_dominates(node, b)} == under - {node}
        # The children are those with nothing between, in the order they are first met.
        nearest = [b for b in under - {node} if above[b] - {b} == above[node]]
        assert tree.children[node] == sorted(nearest, key=inside.index)


@pytest.mark.parametrize("seed", range(200))
def test_the_order_goes_forward_but_for_the_ways_back_of_a_loop(seed: int) -> None:
    graph = made_up(seed)
    tree = Dominators(0, graph.__getitem__)
    place = {node: index for index, node in enumerate(tree.order)}
    assert sorted(place) == sorted(reached(graph)) and place[0] == 0
    for node in place:
        for to in graph[node]:
            assert place[to] > place[node] or node in reached(graph, start=to)


def test_a_node_nothing_leads_to_is_dominated_by_all_and_dominates_none() -> None:
    tree = Dominators(0, {0: [1], 1: [], 2: [1]}.__getitem__)
    assert 2 not in tree
    assert tree.properly_dominates(1, 2) and not tree.properly_dominates(2, 1)
