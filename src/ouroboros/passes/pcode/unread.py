"""Forgets what a register held above the byte or the half that is set and read.

An instruction that sets only the low byte of a register keeps the rest of it. So a value
in a loop is made of its own upper part from the turn before, and the first turn's from
what the caller left there, which makes a parameter of a register nobody passed anything
in. Where nothing reads that upper part but to carry it on, the value is the byte alone.

Nor is a register a parameter that is only pushed to move the stack pointer. That is known
once the frame is recovered, which is after the parameters were first counted.
"""

from __future__ import annotations

from xdsl.dialects import cf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Operation, Region, SSAValue
from xdsl.irdl import Operand
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import Compute, compute, constant, size_of
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph.edges import successor_edges
from ouroboros.passes.pcode.registers import registers_read
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.sleigh.types import OPCODE_NUMBERS

BRANCHES = (cf.BranchOp, cf.ConditionalBranchOp, cf.SwitchOp)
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


def forget_upper(region: Region) -> bool:
    """Make a value put together of two parts its lower one alone, where no more of it is
    read. Says whether there was one."""
    joined = [
        (op, parts)
        for op in region.walk()
        if isinstance(op, Compute) and (parts := match(op.results[0], "PIECE"))
    ]
    need = demands(region) if joined else {}
    changed = False
    for op, (_, low) in joined:
        whole = op.results[0]
        if whole.uses and need[whole] <= size_of(low):
            Rewriter.replace_op(op, compute(OPCODE_NUMBERS["INT_ZEXT"], [low], size_of(whole)))
            changed = True
    return changed


@register_pass
class Unread:
    name = "unread"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        region = body_of(module)
        if context.analysis.frontend == "c":
            return
        if forget_upper(region):
            simplify(region)
        signature = context.notes.get("signature", {})
        read = registers_read(region, context.notes.get("parameters", []))
        # A floating-point number nothing reads keeps its place among the parameters.
        read = max([read, *(index + 1 for index in signature.get("reals", ()))])
        if read < signature.get("params", 0):
            signature["params"] = read
