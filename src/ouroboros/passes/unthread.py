"""Undoes what a compiler does where it knows what number a variable is.

Past `if (n == 0)` it writes 0 for `n`, so that what goes on as `n` seems to be a variable of
its own there. Here `n` is handed on again.

Where one of the ways that meet somewhere hands on 10 for `n`, it hands on 11 for `n + 1`.
Here the sum is worked out where the ways meet.
"""

from __future__ import annotations

from collections.abc import Sequence, Set
from itertools import chain
from typing import cast

from xdsl.dialects import cf
from xdsl.ir import Block, BlockArgument, Operation, Region, SSAValue

from ouroboros.dialects.pcode import BoolOp, ReturnOp, constant
from ouroboros.passes.cfg_to_scf import Edge, predecessors, successor_edges
from ouroboros.passes.dataflow import fold
from ouroboros.passes.dominance import DominatorTree
from ouroboros.passes.loop_tests import needs
from ouroboros.passes.rules import match
from ouroboros.passes.simplify_regions import (
    drop_redundant_arguments,
    erase_argument,
    run_region_dce,
)
from ouroboros.passes.statements import Joined, handed_on

# Variables, each with the number it is.
type Known = tuple[tuple[SSAValue, int], ...]


def unthread(region: Region) -> bool:
    """Undo both in a region that is straightened; whether there was anything."""
    changed = recall(region)
    if join_work(region) or changed:
        # Blocks that have come to do the same stay apart, as they are in different places.
        run_region_dce([region])
        drop_redundant_arguments(region)
        return True
    return False


# Numbers that are variables


def recall(region: Region) -> bool:
    """Hand on a variable for the number a test has found it to be, to what is handed that
    variable on another way; whether any was."""
    webs = webs_of(region)
    changed = False
    for block, known in known_in(region).items():
        for edge, found in zip(successor_edges(block), found_by(block), strict=True):
            changed |= handed_back(edge, (*known, *found), webs)
    return changed


def webs_of(region: Region) -> Joined:
    """The variables that are handed on to one another."""
    webs = Joined()
    lasts = [block.last_op for block in region.blocks if block.last_op is not None]
    for target, source in chain.from_iterable(map(handed_on, lasts)):
        if constant(source) is None:
            webs.join(target, source)
    return webs


def known_in(region: Region) -> dict[Block, Known]:
    """The variables that are known to be numbers in each block."""
    tree = DominatorTree(region)
    known: dict[Block, Known] = {tree.order[0]: ()}
    # A block comes after the ones that control has to come through to get there.
    for block in tree.order:
        here = known[block]
        known.update(dict.fromkeys(tree.children[block], here))
        ways = zip(successor_edges(block), found_by(block), strict=True)
        alone = [way for way in ways if len(predecessors(way[0].successor)) == 1]
        known.update((edge.successor, (*here, *found)) for edge, found in alone)
    return known


def found_by(block: Block) -> list[Known]:
    """What the test a block ends with finds to be a number, for each way on from there."""
    found: list[Known] = [() for _ in successor_edges(block)]
    last = block.last_op
    test = last.cond.owner if isinstance(last, cf.ConditionalBranchOp) else None
    for side, name in enumerate(("INT_EQUAL", "INT_NOTEQUAL")):
        sides = match(test.input, name) if isinstance(test, BoolOp) else None
        number = None if sides is None else constant(sides[1])
        if sides is not None and number is not None:
            found[side] = ((sides[0], number),)
    return found


def handed_back(edge: Edge, known: Known, webs: Joined) -> bool:
    """Hand on each variable known to be a number for that number; whether any was."""
    pairs = zip(edge.operands, edge.successor.args, strict=True)
    handed = [variable_for(value, target, known, webs) for value, target in pairs]
    changed = any(a is not b for a, b in zip(handed, edge.operands, strict=True))
    if changed:
        edge.assign(handed)
    return changed


def variable_for(value: SSAValue, target: BlockArgument, known: Known, webs: Joined) -> SSAValue:
    """The variable known to be the number `target` is handed, if it is handed that variable on
    another way, or else what it is handed. What is only returned reads better as the number."""
    if all(isinstance(use.operation, ReturnOp) for use in target.uses):
        return value
    number, web = constant(value), webs.find(target)
    return next((v for v, known_as in known if known_as == number and webs.find(v) is web), value)


# Work that is left to one way


def join_work(region: Region) -> bool:
    """Work out where ways meet what one of them works out from what it hands on, where the
    others hand on the number that comes to there; whether there was any."""
    changed = False
    for block in region.blocks:
        ways = predecessors(block)
        for way in ways if len(ways) > 1 else ():
            changed |= any([joined(target, way, ways) for target in last_made_first(way)])
    return changed


def last_made_first(way: Edge) -> list[BlockArgument]:
    """The arguments a way hands no number, so that what is worked out from something else
    comes before that."""
    made = [value for op in way.source.ops for value in op.results]
    at = {value: index for index, value in enumerate(made)}
    handed = way.operands
    worked = [target for target in way.successor.args if constant(handed[target.index]) is None]
    return sorted(worked, key=lambda target: at.get(handed[target.index], -1), reverse=True)


def joined(target: BlockArgument, way: Edge, ways: Sequence[Edge]) -> bool:
    """Work out what `target` is handed as `way` does; whether that comes to the same."""
    block, value = target.block, way.operands[target.index]
    places: dict[SSAValue, SSAValue] = {}
    pairs = zip(way.operands, block.args, strict=True)
    places.update((a, b) for a, b in pairs if b is not target and constant(a) is None)
    work = work_for(value, way.source, places.keys())
    for edge in ways:
        given: dict[SSAValue, int | None] = {}
        given.update(zip(block.args, map(constant, edge.operands), strict=True))
        number = outcome(value, work, {a: given[b] for a, b in places.items()})
        if edge != way and (number is None or number != given[target]):
            return False
    block.insert_ops_before([op.clone(places) for op in work], cast("Operation", block.first_op))
    target.replace_all_uses_with(places[value])
    erase_argument(target)
    return True


def work_for(value: SSAValue, block: Block, handed: Set[SSAValue]) -> list[Operation]:
    """The operations of a block that work a value out from what the block hands on."""
    return needs([op for op in block.ops if handed.isdisjoint(op.results)], [value])


def outcome(
    value: SSAValue, work: Sequence[Operation], known: dict[SSAValue, int | None]
) -> int | None:
    """What `work` makes `value` where some variables are known to be numbers, if that is
    known."""
    for op in work:
        inputs = [known.get(taken, constant(taken)) for taken in op.operands]
        known[op.results[0]] = fold(op, inputs)
    return known.get(value)
