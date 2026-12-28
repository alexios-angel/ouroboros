"""Undoes what a compiler does where it knows what number a variable is.

Past `if (n == 0)` it writes 0 for `n`, so that what goes on as `n` seems to be a variable of
its own there. Here `n` is handed on again.

Of ways that meet before a test, those on which its outcome is known go straight on, which
leaves the test to the others: `n = a ? f() : 10; if (n == 0) x; y` is made
`if (a) { n = f(); if (n == 0) x; } else n = 10; y`. Here the test is done where the ways
meet, once more. So is a sum such as `n + 1`, of which the way with 10 hands on 11, and so is
a test that each of several ways ends with.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence, Set
from itertools import chain
from typing import cast

from xdsl.dialects import cf
from xdsl.ir import Block, BlockArgument, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros._ouro import evaluate
from ouroboros.dialects.pcode import (
    BoolOp,
    Compute,
    ConstOp,
    LoadOp,
    ReturnOp,
    constant,
    opcode_of,
    size_of,
)
from ouroboros.passes.graph.dominance import DominatorTree
from ouroboros.passes.graph.edges import Edge, handed_on, predecessors, successor_edges
from ouroboros.passes.graph.joined import Joined
from ouroboros.passes.graph.simplify_regions import (
    drop_redundant_arguments,
    erase_argument,
    run_region_dce,
)
from ouroboros.passes.pcode.loop_tests import (
    Gate,
    Loop,
    Meaning,
    Way,
    harmless,
    home,
    last_loads,
    near,
    needs,
    surely,
    turned,
    way_of,
)
from ouroboros.passes.pcode.rules import match

# Variables, each with the number it is.
type Known = tuple[tuple[SSAValue, int], ...]


def unthread(region: Region) -> bool:
    """Undo all of it in a region that is straightened; whether there was anything."""
    changed = recall(region) | share_tests(region)
    while move_test(region):
        changed = True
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
    for block, known in known_in(region, found_by).items():
        for edge, found in zip(successor_edges(block), found_by(block), strict=True):
            changed |= handed_back(edge, (*known, *found), webs)
    return changed


def spell_out(region: Region) -> bool:
    """Read 0 where a variable is read that a test has found to be 0; whether any was. Such a
    register is where a compiler takes any other 0 from, so past `while (n != 0)` what `n` is
    used for has nothing to do with it. `recall` hands `n` on again where that goes on."""
    found = [
        (op, index, value)
        for block, known in known_in(region, found_by).items()
        for zeros in [{variable for variable, number in known if number == 0}]
        for op in (block.ops if zeros else ())
        for index, value in enumerate(op.operands)
        if value in zeros
    ]
    for op, index, value in found:
        made = ConstOp.of(0, size_of(value))
        Rewriter.insert_op(made, InsertPoint.before(op))
        op.operands[index] = made.result
    return bool(found)


def webs_of(region: Region) -> Joined:
    """The variables that are handed on to one another."""
    webs = Joined()
    lasts = [block.last_op for block in region.blocks if block.last_op is not None]
    for target, source in chain.from_iterable(map(handed_on, lasts)):
        if constant(source) is None:
            webs.join(target, source)
    return webs


def known_in[T](
    region: Region, found_by: Callable[[Block], list[tuple[T, ...]]]
) -> dict[Block, tuple[T, ...]]:
    """What is known in each block of what `found_by` says that the test at the end of one
    finds, for each way on from there."""
    tree = DominatorTree(region)
    known: dict[Block, tuple[T, ...]] = {tree.order[0]: ()}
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


# Tests that are done on several ways


def share_tests(region: Region) -> bool:
    """Do a test that each of several ways ends with where they meet; whether there was one."""
    tree = DominatorTree(region)
    return any([joins(to, ways, tree) for to in tree.order for ways in from_tests(to, tree)])


def joins(to: Block, ways: list[Way], tree: DominatorTree) -> bool:
    """Do the test that some ways to a block end with where those meet; whether it is one."""
    sources = [way.side.source for way in ways]
    # What only some of the ways come through is not to be had where they meet.
    apart = {
        block
        for block in tree.order
        if not all(tree.properly_dominates(block, source) for source in sources)
    }
    return Gate(Loop(to, apart, [way.side for way in ways], []), ways).joins()


def from_tests(to: Block, tree: DominatorTree) -> list[list[Way]]:
    """The ways to a block from tests whose other side leads to one place as well. One that
    goes back to the start of a loop does not meet one that enters it. A block the tree does
    not have is one where such ways meet already."""
    found: dict[object, list[Way]] = {}
    for edge in predecessors(to):
        way = way_of(edge) if edge.source in tree else None
        if way is not None and way.past.successor is not to:
            kind = (way.past.successor, goes_back(edge, tree), goes_back(way.past, tree))
            found.setdefault(kind, []).append(way)
    return [ways for ways in found.values() if len(ways) > 1]


# Tests that are left to one way


def move_test(region: Region) -> bool:
    """Do a test that is left to one of several ways, as its outcome is known on the others,
    where they meet; whether there was one."""
    tree = DominatorTree(region)
    tests = [block for block in tree.order if isinstance(block.last_op, cf.ConditionalBranchOp)]
    sides = [successor_edges(block) for block in tests]
    return any(moved(one, other, tree) or moved(other, one, tree) for one, other in sides)


def moved(way: Edge, other: Edge, tree: DominatorTree) -> bool:
    """Move the test that chooses between `way` and `other` to where `way` meets others, on
    all of which it is known to come out for `way`; whether it was."""
    ways = meeting(way, other, tree)
    # A loop the other side goes round in has to begin before the test and end after it.
    if way not in ways or len(ways) < 2:
        return False
    test = cast("Operation", way.source.last_op)
    handed = {value for value in way.operands if constant(value) is None}
    past = [block for block in tree.subtree(way.source) if block is not way.source]
    later = {value for block in past for op in block.ops for value in op.operands}
    work = work_for({*test.operands, *later}, way.source, handed)
    # Where the ways meet memory is still as these found it.
    late = set(last_loads(way.source))
    # What is read from there on has to be handed on by `way`, or be made before all of them.
    read = {test.operands[0], *other.operands, *later}.union(*(op.operands for op in work))
    made = {value for op in work for value in op.results}
    fits = (
        all(value in handed or value in made or had(value, way, past, tree) for value in read)
        and all(op in late or harmless(op) for op in work)
        and all(comes_out(way, edge, work, tree) for edge in ways if edge != way)
    )
    if fits:
        put(way, ways, work, past)
    return fits


def meeting(way: Edge, other: Edge, tree: DominatorTree) -> list[Edge]:
    """The ways to where `way` goes, but for those of a loop's next turn. What comes there from
    `other` has the test behind it."""
    to = way.successor
    if to is other.successor or len(predecessors(to)) < 2:
        return []
    behind = reached(other.successor, to, tree)
    ways = [edge for edge in predecessors(to) if edge.source not in behind]
    return [edge for edge in ways if not goes_back(edge, tree)]


def had(value: SSAValue, way: Edge, past: Sequence[Block], tree: DominatorTree) -> bool:
    """Whether a value is made after a test, or before all that meet where `way` goes."""
    at = cast("Block", home(value))
    return at in past or tree.properly_dominates(at, way.successor)


def comes_out(way: Edge, edge: Edge, work: Sequence[Operation], tree: DominatorTree) -> bool:
    """Whether the test that leads to `way` would lead there from `edge` too, with `work` done
    on what that hands on, going by the tests it has behind it."""
    test, *before = [
        (cast("Operation", side.source.last_op).operands[0], side.index)
        for side in (way, *taken(edge, tree))
    ]
    meaning = Meaning([])
    meaning.followed = near([*edge.operands, *(value for value, _ in (test, *before))])
    # What the last loads on the way found is what `work` finds where the ways meet.
    loads = (op for op in work if isinstance(op, LoadOp))
    meaning.latest[None] = {*last_loads(edge.source), *loads}
    read = meaning.reader(None, {})
    # What was worked out before does not change with what is handed on.
    made = {value for op in work for value in op.results}
    taken_in = {test[0], *(value for op in work for value in op.operands)} - made
    given = {value: read(value) for value in taken_in}
    pairs = zip(way.operands, edge.operands, strict=True)
    given.update((value, read(there)) for value, there in pairs if constant(value) is None)
    claim = turned(meaning.reader(None, given)(test[0]), test[1])
    return surely(claim, [turned(read(value), side) for value, side in before])


def taken(edge: Edge, tree: DominatorTree) -> list[Edge]:
    """The sides of tests that control has gone by where it takes an edge."""
    source = edge.source
    sides = [
        side
        for block in tree.order
        if tree.properly_dominates(block, source)
        for side in successor_edges(block)
        if len(predecessors(side.successor)) == 1
        and (side.successor is source or tree.properly_dominates(side.successor, source))
    ]
    tests = [*sides, edge]
    return [side for side in tests if isinstance(side.source.last_op, cf.ConditionalBranchOp)]


def reached(start: Block, to: Block, tree: DominatorTree) -> set[Block]:
    """The blocks that control comes to from `start` before the last block that every way to
    `to` comes through."""
    *_, last = (block for block in tree.order if tree.properly_dominates(block, to))
    found, work = {last}, [start]
    while work:
        block = work.pop()
        if block not in found:
            found.add(block)
            work += [edge.successor for edge in successor_edges(block)]
    return found - {last}


def goes_back(edge: Edge, tree: DominatorTree) -> bool:
    """Whether an edge goes back to the start of a loop."""
    to, source = edge.successor, edge.source
    return to is source or tree.properly_dominates(to, source)


def put(way: Edge, ways: Sequence[Edge], work: Sequence[Operation], past: Sequence[Block]) -> None:
    """Do the test that leads to `way` in a block where `ways` meet. The blocks `past` its other
    side read what is handed on to there."""
    to, handed, test = way.successor, way.operands, cast("Operation", way.source.last_op)
    meet = Block(arg_types=[argument.type for argument in to.args])
    cast("Region", to.parent).insert_block_before(meet, to)
    made: dict[SSAValue, SSAValue] = {}
    pairs = zip(handed, meet.args, strict=True)
    made.update((value, at) for value, at in pairs if constant(value) is None)
    meet.add_ops([op.clone(made) for op in (*work, test)])
    Edge(meet, way.index).assign(meet.args)
    for op in (op for block in past for op in block.ops):
        op.set_operands([made.get(value, value) for value in op.operands])
    for edge in ways:
        edge.set_successor(meet)
    way.source.erase_op(test)
    way.source.add_op(cf.BranchOp(meet, *handed))
    for op in reversed(work):
        if isinstance(op, LoadOp) and not op.result.uses:
            way.source.erase_op(op)
    recall_past(Edge(meet, 1 - way.index), handed, past)


def recall_past(side: Edge, handed: Sequence[SSAValue], past: Iterable[Block]) -> None:
    """Hand on variables for numbers past a side of a test that is only taken by the way that
    comes to the test with what is `handed`."""
    numbers = zip(side.source.args, map(constant, handed), strict=True)
    known = tuple((variable, number) for variable, number in numbers if number is not None)
    webs = webs_of(cast("Region", side.source.parent))
    for edge in (side, *(edge for block in past for edge in successor_edges(block))):
        handed_back(edge, known, webs)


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
    work = work_for([value], way.source, places.keys())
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


def work_for(values: Iterable[SSAValue], block: Block, handed: Set[SSAValue]) -> list[Operation]:
    """The operations of a block that work values out from what the block hands on."""
    return needs([op for op in block.ops if handed.isdisjoint(op.results)], values)


def outcome(
    value: SSAValue, work: Sequence[Operation], known: dict[SSAValue, int | None]
) -> int | None:
    """What `work` makes `value` where some variables are known to be numbers, if that is
    known."""
    for op in work:
        inputs = [known.get(taken, constant(taken)) for taken in op.operands]
        known[op.results[0]] = fold(op, inputs)
    return known.get(value)


def fold(op: Operation, inputs: Sequence[int | None]) -> int | None:
    """What an operation makes of what it reads, where that is known numbers."""
    if isinstance(op, ConstOp):
        return op.number
    numbers = [number for number in inputs if number is not None]
    if len(numbers) < len(inputs):
        return None
    if isinstance(op, BoolOp):
        return int(numbers[0] != 0)
    if isinstance(op, Compute) and (code := opcode_of(op)) is not None:
        return evaluate(code, numbers, [size_of(v) for v in op.inputs], size_of(op.result))
    return None
