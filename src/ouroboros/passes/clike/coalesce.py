"""Makes one variable of two that never hold two wanted values at once, so that no value is
copied from one to the other only to be read there.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import cast

from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import never_itself
from ouroboros.passes.clike.liveness import Sets, followed, lives_of
from ouroboros.passes.clike.statements import assignment, copied
from ouroboros.passes.context import FunctionContext


def meet(sets: Sets, a: SSAValue, b: SSAValue) -> bool:
    """Whether one of `a` and `b` is set, but for a copy of the other, where the other is
    read later: then they hold two wanted values at once."""
    for place, live, source in sets.values():
        other = b if place is a else a if place is b else None
        if other is not None and other in live and source is not other:
            return True
    return False


def pairs(function: clike.FuncOp) -> Iterator[tuple[SSAValue, SSAValue]]:
    """For each plain copy of one variable to another of its type, the one that stays
    and the one that goes: a parameter stays, or else the variable the copy sets."""
    for op in function.walk():
        assign = assignment(op)
        source = copied(assign)
        if assign is None or source is None or source is assign.place:
            continue
        if not (followed(source) and followed(assign.place)):
            continue
        if clike.held(source) != clike.held(assign.place):
            continue
        keep, gone = assign.place, source
        if isinstance(source.owner, clike.ParamOp):
            keep, gone = source, assign.place
        if isinstance(gone.owner, clike.LocalOp):
            yield keep, gone


def merged(keep: SSAValue, gone: SSAValue, sets: Sets) -> None:
    """`gone` read and set as `keep`, and the copies between them taken out. In `sets`,
    `gone` becomes `keep`: two variables that never hold two wanted values at once are,
    as one, read later wherever either was. `sets` keeps the copies taken out, and where
    one was what read `gone` last, or a test went with it, says more is read later than
    is, which can keep a merge from being made but never makes a wrong one."""
    gone.replace_all_uses_with(keep)
    Rewriter.erase_op(cast(Operation, gone.owner))
    never_itself(keep)
    for op, (place, live, source) in sets.items():
        if gone in live:
            live = live - {gone} | {keep}
        sets[op] = (keep if place is gone else place, live, keep if source is gone else source)


def renumbered(function: clike.FuncOp) -> None:
    """The variables named `local_N` numbered again from 1, in the order the function
    first uses them, and declared in that order, so that no number is left out where
    two became one."""
    body = function.body.block
    owners = (operand.owner for op in function.walk() for operand in op.operands)
    found = dict.fromkeys(owner for owner in owners if isinstance(owner, clike.LocalOp))
    found.update(dict.fromkeys(op for op in body.ops if isinstance(op, clike.LocalOp)))
    numbered = [
        op
        for op in found
        if op.parent_block() is body and op.sym_name.data.removeprefix("local_").isdigit()
    ]
    first = next((op for op in body.ops if not isinstance(op, clike.ParamOp | clike.LocalOp)), None)
    for index, local in enumerate(numbered, 1):
        local.properties["sym_name"] = StringAttr(f"local_{index}")
        local.detach()
        if first is None:
            body.add_op(local)
        else:
            body.insert_op_before(local, first)


@register_pass
class Coalesce:
    """Gives two variables one name where they never hold two wanted values at once, so
    that a loop changes its variables in place and no value is copied from one variable
    to another only to be read there; then numbers its variables again."""

    name = "coalesce"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        lives = lives_of(function)
        sets = None if lives is None else lives.sets
        # Each turn takes a variable away, or is the last.
        for _ in range(len(function.body.block.ops)):
            if sets is None:
                break
            found = next((pair for pair in pairs(function) if not meet(sets, *pair)), None)
            if found is None:
                break
            merged(*found, sets)
        renumbered(function)
