"""Straightens the ways through a function.

What is lifted or lowered has blocks that only hand values on to another, blocks that do no
more than follow one another, and a return for each place the function ends at. Here every
way to a block that does nothing goes on to where that does, so that ways that meet in the
end are seen to, and blocks that only follow one another become one. Those that only return
become one for each kind of return, which is handed what is returned.
"""

from __future__ import annotations

from typing import cast

from xdsl.dialects import cf
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.dialects.pcode import ConstOp, ReturnOp
from ouroboros.passes.cfg_to_scf import predecessors


def straighten(region: Region) -> None:
    """Leave out the blocks that do nothing, and join those that only follow one another."""
    lift_numbers(region)
    exits: dict[object, Block] = {}
    # The last first, since what a block is handed may be handed on by the one after it.
    for block in reversed(tuple(region.blocks)[1:]):
        last = block.last_op
        if last is None or last.prev_op is not None:
            continue
        if isinstance(last, ReturnOp):
            skip(block, leave_as(last, exits, region))
        elif isinstance(last, cf.BranchOp) and idle(block, last):
            skip(block, last.successor)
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


def idle(block: Block, last: cf.BranchOp) -> bool:
    """Whether a block of one branch may be left out. One a `switch` leads to stays, as
    what the case does before it goes on."""
    if last.successor is block:
        return False
    if any(use.operation is not last for argument in block.args for use in argument.uses):
        return False
    return not any(isinstance(edge.source.last_op, cf.SwitchOp) for edge in predecessors(block))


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
