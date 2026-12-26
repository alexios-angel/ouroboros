"""Straightens the ways through a function.

What is lifted or lowered has blocks that only hand values on to another, blocks that do no
more than follow one another, and a return for each place the function ends at. Here every
way to a block that does nothing goes on to where that does, so that ways that meet in the
end are seen to, and blocks that only follow one another become one. Those that only return
become one for each kind of return, which is handed what is returned. A test that both sides
of lead to the same is left out. A `switch` keeps what a case hands on where another case
hands the same place something else.
"""

from __future__ import annotations

from collections.abc import Sequence
from operator import itemgetter
from typing import cast

from xdsl.dialects import cf
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.dialects.pcode import ConstOp, ReturnOp
from ouroboros.passes.graph.cfg_to_scf import Edge, predecessors, successor_edges
from ouroboros.passes.graph.simplify_regions import is_trivially_dead


def straighten(region: Region) -> None:
    """Leave out the blocks that do nothing, and join those that only follow one another."""
    lift_numbers(region)
    exits: dict[object, Block] = {}
    # The last first, since what a block is handed may be handed on by the one after it.
    for block in reversed(tuple(region.blocks)[1:]):
        last = block.last_op
        if isinstance(last, ReturnOp) and last.prev_op is None:
            skip(block, leave_as(last, exits, region))
        else:
            leave_test_out(block)
            leave_out(block)
    leave_test_out(region.blocks[0])
    for block in [block for block in region.blocks if isinstance(block.last_op, cf.SwitchOp)]:
        gather(block)
    for block in tuple(region.blocks)[1:]:
        join(block)


def lift_numbers(region: Region) -> None:
    """Make each number once, where the function begins: a block that only makes one for the
    next does nothing either."""
    first = region.blocks[0]
    made: dict[object, SSAValue] = {}
    for op in tuple(region.walk()):
        if not isinstance(op, ConstOp):
            continue
        if made.setdefault(op.value, op.result) is not op.result:
            Rewriter.replace_op(op, [], [made[op.value]])
        elif op.parent is not first:
            op.detach()
            first.insert_op_before(op, cast("Operation", first.first_op))


def leave_as(last: ReturnOp, exits: dict[object, Block], region: Region) -> Block:
    """The one block that returns as `last` does, of those made so far or a new one."""
    kinds = tuple(value.type for value in last.values)
    kind = (kinds, tuple(last.properties.items()))
    if kind not in exits:
        leave = Block(arg_types=kinds)
        leave.add_op(ReturnOp.create(operands=leave.args, properties=last.properties))
        region.add_block(leave)
        exits[kind] = leave
    return exits[kind]


def only_jump(block: Block) -> cf.BranchOp | None:
    """The branch of a block that does nothing but go on to another."""
    last = block.last_op
    if not isinstance(last, cf.BranchOp) or last.prev_op or last.successor is block:
        return None
    read = (use.operation for argument in block.args for use in argument.uses)
    return last if all(reader is last for reader in read) else None


def leave_test_out(block: Block) -> None:
    """Leave out the test a block ends with where it changes nothing."""
    last = block.last_op
    if not isinstance(last, cf.ConditionalBranchOp):
        return
    one, other = successor_edges(block)
    if (one.successor, *one.operands) != (other.successor, *other.operands):
        return
    jump = cf.BranchOp(one.successor, *one.operands)
    Rewriter.replace_op(last, [jump], [])
    for op in reversed(tuple(block.ops)):
        if is_trivially_dead(op):
            block.erase_op(op)


def leave_out(block: Block) -> None:
    """Leave out a block that does nothing, but for one a `switch` leads to."""
    jump = only_jump(block)
    before = [edge.source.last_op for edge in predecessors(block)]
    if jump is not None and not any(isinstance(last, cf.SwitchOp) for last in before):
        skip(block, jump.successor)


def gather(block: Block) -> None:
    """Of the ways on of a `switch` that come to one place past blocks that do nothing, have
    the one with the fewest go straight there. Those that hand on the same there are one."""
    cases = dict.fromkeys(edge.successor for edge in successor_edges(block))
    ways: dict[object, tuple[Block, Sequence[SSAValue]]] = {}
    reached: set[Block] = set()
    for _, to, values, edge in sorted(map(beyond, successor_edges(block)), key=itemgetter(0)):
        own = (edge.successor, edge.operands) if to in reached else (to, values)
        reached.add(to)
        way = ways.setdefault((to, *values), own)
        edge.set_successor(way[0])
        edge.assign(way[1])
    for case in cases:
        leave_out(case)


def beyond(edge: Edge) -> tuple[int, Block, Sequence[SSAValue], Edge]:
    """How many blocks that do nothing an edge goes through, where it comes to past them,
    and what it hands on there."""
    to, values, passed = edge.successor, list(edge.operands), set[Block]()
    while to not in passed and (jump := only_jump(to)) is not None:
        passed.add(to)
        handed: dict[SSAValue, SSAValue] = {}
        handed.update(zip(to.args, values, strict=True))
        to, values = jump.successor, [handed.get(value, value) for value in jump.operands]
    return len(passed), to, values, edge


def skip(block: Block, to: Block) -> None:
    """Have every way to a block go on to `to`, handed what the block would hand it."""
    last = cast("Operation", block.last_op)
    for edge in predecessors(block):
        handed: dict[SSAValue, SSAValue] = {}
        handed.update(zip(block.args, edge.operands, strict=True))
        edge.assign([handed.get(value, value) for value in last.operands])
        edge.set_successor(to)
    cast("Region", block.parent).detach_block(block)
    block.erase()


def join(block: Block) -> None:
    """Make a block part of the one before it, where that goes nowhere else and nothing else
    goes to it."""
    before = [edge.source for edge in predecessors(block)]
    last = before[0].last_op if len(before) == 1 else None
    if isinstance(last, cf.BranchOp):
        handed = tuple(last.operands)
        before[0].erase_op(last)
        Rewriter.inline_block(block, InsertPoint.at_end(before[0]), handed)
