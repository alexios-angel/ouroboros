"""Takes a floating-point number out of the wide register it is kept in.

A processor keeps a `double` in the low half of a 128-bit register and carries
the whole register along. Where nothing reads the upper half but to carry it
on, a variable is made as wide as the number in it. Two numbers loaded at
once and then taken apart are loaded one by one.
"""

from __future__ import annotations

from xdsl.dialects import cf
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.irdl import Operand

from ouroboros.dialects.pcode import ConstOp, LoadOp, compute, constant, int_type, size_of
from ouroboros.passes.graph.cfg_to_scf import predecessors, successor_edges
from ouroboros.passes.pcode.reals import BRANCHES, MAKES_REAL, cut
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.sleigh.types import OPCODE_NUMBERS

WIDE, HALF = 16, 8
# The computations each low byte of whose result is made of no higher byte of what they
# are given. A shift to the left is one in what it shifts.
CARRY_UP = (
    "COPY", "INT_ZEXT", "INT_SEXT", "INT_ADD", "INT_SUB", "INT_MULT", "INT_2COMP",
    "INT_NEGATE", "INT_AND", "INT_OR", "INT_XOR",
)  # fmt: skip


def edge_demand(op: Operation, index: int, need: dict[SSAValue, int]) -> int:
    """How many low bytes are read of the value a branch hands on as its operand `index`."""
    block = op.parent
    assert block is not None
    at = 0 if isinstance(op, cf.BranchOp) else 1
    if index < at:
        return size_of_operand(op, index)
    for edge in successor_edges(block):
        given = len(edge.operands)
        if index < at + given:
            return need.get(edge.successor.args[index - at], 0)
        at += given
    return size_of_operand(op, index)


def size_of_operand(op: Operation, index: int) -> int:
    value: Operand = op.operands[index]
    return (getattr(value.type, "bitwidth", 64) + 7) // 8


def demand(op: Operation, index: int, need: dict[SSAValue, int]) -> int:
    """How many low bytes `op` reads of its operand `index`, given how many are read of
    what it makes."""
    if isinstance(op, BRANCHES):
        return edge_demand(op, index, need)
    whole = size_of_operand(op, index)
    name = name_of(op.results[0]) if op.results else None
    if name not in ("SUBPIECE", "PIECE", "INT_LEFT", *CARRY_UP) or (
        name in ("SUBPIECE", "INT_LEFT") and index
    ):
        return whole
    wanted = need.get(op.results[0], 0)
    if name == "SUBPIECE":
        start = constant(op.operands[1])
        return whole if start is None else min(whole, start + wanted) if wanted else 0
    if name == "PIECE" and index == 0:
        return min(whole, max(0, wanted - size_of(op.operands[1])))
    return min(whole, wanted)


def demands(region: Region) -> dict[SSAValue, int]:
    """How many of each value's low bytes something reads, other than to carry them on."""
    values = [arg for block in region.blocks for arg in block.args]
    values += [result for op in region.walk() for result in op.results]
    need = dict.fromkeys(values, 0)
    before = None
    while need != before:
        before = dict(need)
        for value in reversed(values):
            need[value] = max((demand(u.operation, u.index, need) for u in value.uses), default=0)
    return need


def narrow_argument(block: Block, index: int, width: int) -> None:
    """Hand a block only the low `width` bytes of its argument `index`."""
    old = block.args[index]
    new = block.insert_arg(int_type(width), len(block.args))
    for edge in predecessors(block):
        last = edge.source.last_op
        assert last is not None
        given = list(edge.operands)
        edge.assign([*given[:index], *given[index + 1 :], cut(given[index], width, last)])
    wide = compute(OPCODE_NUMBERS["INT_ZEXT"], [new], size_of(old))
    first = block.first_op
    assert first is not None
    block.insert_op_before(wide, first)
    old.replace_all_uses_with(wide.result)
    block.erase_arg(old)


def split_load(op: LoadOp) -> bool:
    """Load the two halves of a wide value one by one, where only halves of it are read."""
    halves = [use.operation.results[0] for use in op.result.uses if use.operation.results]
    if size_of(op.result) != WIDE or len(halves) != op.result.uses.get_length() or not halves:
        return False
    cuts = [match(half, "SUBPIECE") for half in halves]
    starts = [constant(found[1]) if found else None for found in cuts]
    if any(size_of(h) != HALF or s not in (0, HALF) for h, s in zip(halves, starts, strict=True)):
        return False
    block = op.parent
    assert block is not None
    for half, start in zip(halves, starts, strict=True):
        assert start is not None
        offset = ConstOp.of(start, size_of(op.address))
        address = compute(
            OPCODE_NUMBERS["INT_ADD"], [op.address, offset.result], size_of(op.address)
        )
        load = LoadOp.of(address.result, HALF)
        load.attributes |= op.attributes
        block.insert_ops_before([offset, address, load], op)
        half.replace_all_uses_with(load.result)
        half.owner.detach()
        half.owner.erase()
    block.erase_op(op)
    return True


def take_from_lanes(region: Region, bigendian: bool) -> bool:
    """Make each variable that carries a floating-point number as wide as the number. Says
    whether anything changed. A function with no such number is left as it is."""
    if not any(op.results and name_of(op.results[0]) in MAKES_REAL for op in region.walk()):
        return False
    changed = False
    if not bigendian:
        for op in tuple(region.walk()):
            changed |= isinstance(op, LoadOp) and split_load(op)
    wide = [arg for block in region.blocks for arg in block.args if size_of(arg) == WIDE]
    need = demands(region) if wide else {}
    for arg in wide:
        if 0 < need.get(arg, 0) <= HALF:
            narrow_argument(arg.block, arg.index, 4 if need[arg] <= 4 else HALF)
            changed = True
    return changed
