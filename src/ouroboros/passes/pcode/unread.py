"""Forgets what a register held above the byte or the half that is set and read.

An instruction that sets only the low byte of a register keeps the rest of it. So a value
in a loop is made of its own upper part from the turn before, and the first turn's from
what the caller left there, which makes a parameter of a register nobody passed anything
in. Where nothing reads that upper part but to carry it on, the value is the byte alone.

Nor is a register a parameter that is only pushed to move the stack pointer. That is known
once the frame is recovered, which is after the parameters were first counted.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import Compute, compute, size_of
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode.lanes import demands
from ouroboros.passes.pcode.prototype import registers_read
from ouroboros.passes.pcode.rules import match
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.sleigh.types import OPCODE_NUMBERS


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
