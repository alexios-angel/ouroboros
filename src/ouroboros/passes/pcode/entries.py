"""Gives a loop that is entered in more than one place one place to start at.

C has no loop that begins in its middle, but for a `goto` into it. A compiler makes one of
`for (;;) { if (a) x; y; }` where it knows on the way in that `a` does not hold: control goes
straight to `y`. Here such a loop gets a block that all ways in go through, and each turn
too. It is handed a flag that says where to go on, and what either place is handed. Where the
way in and the end of a turn choose by the same test, the block does that test instead.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from itertools import chain

from xdsl.dialects import cf
from xdsl.dialects.builtin import i1
from xdsl.ir import Attribute, Block, Region, SSAValue

from ouroboros.dialects.pcode import BoolOp, ConstOp, UndefOp, int_type
from ouroboros.passes.graph.cfg_to_scf import Edge, predecessors
from ouroboros.passes.graph.dominance import DominatorTree, successors
from ouroboros.passes.graph.simplify_regions import drop_redundant_arguments
from ouroboros.passes.pcode.loop_tests import way_of
from ouroboros.passes.pcode.unthread import joins


def reached(
    start: Block, within: set[Block], ways: Callable[[Block], Iterable[Block]]
) -> set[Block]:
    """The blocks of `within` that `ways` lead to from `start`."""
    found, work = {start}, [start]
    while work:
        new = {to for to in ways(work.pop()) if to in within} - found
        found |= new
        work += new
    return found


def sources(block: Block) -> Iterable[Block]:
    return (edge.source for edge in predecessors(block))


def entered_twice(region: Region) -> tuple[set[Block], list[Block]] | None:
    """The blocks of a loop that is entered in more than one place, and those places in the
    order control may come to them, or None where there is no such loop."""
    tree = DominatorTree(region)
    place = {block: index for index, block in enumerate(tree.order)}
    above = {child: block for block, children in tree.children.items() for child in children}
    back = ((block, to) for block in tree.order for to in successors(block))
    back = ((block, to) for block, to in back if place[to] < place[block])
    to = next((to for block, to in back if not tree.properly_dominates(to, block)), None)
    if to is None:
        return None
    within = {*tree.subtree(above[to])} - {above[to]}
    loop = reached(to, within, successors) & reached(to, within, sources)
    entries = [each for each in loop if not loop.issuperset(sources(each))]
    return loop, sorted(entries, key=place.__getitem__)


def shared(first: Block, other: Block) -> tuple[list[Attribute], list[int]]:
    """The types of what is handed to either of two blocks, and which of those each argument
    of `other` takes. One that `first` takes serves as well, since a turn goes to one alone.

    ponytail: they are matched by type, in order; by what `first` hands on to `other` if ever
    a loop is seen whose variables come out crossed."""
    kinds: list[Attribute] = [argument.type for argument in first.args]
    free = dict(enumerate(kinds))
    taken = []
    for argument in other.args:
        at = next((at for at, kind in free.items() if kind == argument.type), len(kinds))
        if free.pop(at, None) is None:
            kinds.append(argument.type)
        taken.append(at)
    return kinds, taken


def gate_to(first: Block, other: Block, kinds: list[Attribute], taken: list[int]) -> Block:
    """A block that goes on to `other` where its flag is set, and to `first` where not."""
    gate = Block(arg_types=[int_type(1), *kinds])
    flag, *handed = gate.args
    test = BoolOp.build(operands=[flag], result_types=[i1])
    ways = other, [handed[at] for at in taken], first, handed[: len(first.args)]
    gate.add_ops([test, cf.ConditionalBranchOp(test.result, *ways)])
    return gate


def send(edge: Edge, gate: Block, places: Iterable[int], given: list[SSAValue]) -> None:
    """Have an edge go to the gate with `given`, but for what it hands on at `places`."""
    for at, value in zip(places, edge.operands, strict=True):
        given[at] = value
    edge.assign(given)
    edge.set_successor(gate)


def enter_once(region: Region, loop: set[Block], first: Block, other: Block) -> None:
    """Have the ways to `first`, and those from outside the loop to `other`, go through one
    block. A way from `first` on to `other` stays as it is."""
    kinds, taken = shared(first, other)
    nothing = {kind: UndefOp.build(result_types=[kind]) for kind in dict.fromkeys(kinds)}
    unset = [nothing[kind].result for kind in kinds]
    numbers = ConstOp.of(0, 1), ConstOp.of(1, 1)
    inside = predecessors(first)
    outside = [edge for edge in predecessors(other) if edge.source not in loop]
    gate = gate_to(first, other, kinds, taken)
    for edge in inside:
        send(edge, gate, range(1, len(first.args) + 1), [numbers[0].result, *unset])
    for edge in outside:
        send(edge, gate, [at + 1 for at in taken], [numbers[1].result, *unset])
    region.insert_block_before(gate, first)
    begin = region.blocks[0].first_op
    assert begin is not None
    region.blocks[0].insert_ops_before([*numbers, *nothing.values()], begin)


def enter_by_test(region: Region, loop: set[Block], first: Block, other: Block) -> bool:
    """Do the test that chooses between the two places on the way in and the one that does so
    in the loop as one, where they are the same: `while (1) { if (!n) n = f(); ... }`. What
    they test has to be handed to `first`."""
    ways = [way for edge in predecessors(first) if (way := way_of(edge)) is not None]
    ways = [way for way in ways if way.past.successor is other]
    if len({way.side.source in loop for way in ways}) < 2:
        return False
    return joins(first, ways, DominatorTree(region))


def begin_outside(region: Region, loop: set[Block], first: Block, other: Block) -> bool:
    """Do what is left of a turn from `other` on before the loop, in blocks of its own, for
    the ways in that lead there, so that the loop is only entered at `first`. Not where what
    those blocks work out is used past them."""
    part = [block for block in region.blocks if block in reached(other, loop - {first}, successors)]
    made = [result for block in part for op in block.ops for result in op.results]
    values = chain(made, *(block.args for block in part))
    if any(use.operation.parent_block() not in part for value in values for use in value.uses):
        return False
    twins = {block: Block(arg_types=[argument.type for argument in block.args]) for block in part}
    places: dict[SSAValue, SSAValue] = {}
    for block, twin in twins.items():
        places.update(zip(block.args, twin.args, strict=True))
    outside = [edge for edge in predecessors(other) if edge.source not in loop]
    # A block comes after those whose values it uses.
    for block in (block for block in DominatorTree(region).order if block in twins):
        twins[block].add_ops([op.clone(places, dict(twins)) for op in block.ops])
    region.insert_block_before(list(twins.values()), first)
    for edge in outside:
        edge.set_successor(twins[other])
    return True


# The ways a loop entered in two places is given one, by the number a plan has for them.
WAYS = 4


def entered_as(region: Region, loop: set[Block], places: Sequence[Block], way: int) -> bool:
    """Give a loop one of its two `places` to start at, the first or, for an odd `way`, the
    other: by a flag or, for `way` 2 and 3, by doing the rest of a turn before the loop."""
    first, other = places[way % 2], places[1 - way % 2]
    if way >= 2:
        return begin_outside(region, loop, first, other)
    enter_once(region, loop, first, other)
    return True


def single_entries(region: Region, plan: Sequence[int] = ()) -> int | None:
    """Give each loop of a region one place it is entered in, each by the next way of `plan`,
    or by the first. Gives back how many had a choice, or None where a way does not go."""
    changed = False
    asked = 0
    while (found := entered_twice(region)) is not None:
        # A loop with three such places comes here once more.
        changed = True
        loop, (first, other, *_) = found
        ways = (first, other), (other, first)
        if any(enter_by_test(region, loop, *way) for way in ways):
            continue
        way = plan[asked] if asked < len(plan) else 0
        asked += 1
        if not entered_as(region, loop, (first, other), way):
            return None
    if changed:
        drop_redundant_arguments(region)
    return asked
