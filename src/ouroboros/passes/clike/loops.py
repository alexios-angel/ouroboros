"""Loops written the way a person would: with the test they are left by as their own, as
`while (t)` or `do ... while (t)`, and as `for` where they start, test and step a counter.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Operation
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.first_tests import entered, rested, sure, uninverted
from ouroboros.passes.clike.for_loops import counted
from ouroboros.passes.clike.last_steps import set_early
from ouroboros.passes.clike.liveness import lives_of
from ouroboros.passes.clike.returns import returned
from ouroboros.passes.clike.statements import target
from ouroboros.passes.clike.ways_out import (
    gathered,
    left_at_once,
    left_by_break,
    promoted,
    set_before,
    unhoisted,
    unrotated,
)
from ouroboros.passes.context import FunctionContext


def gone_on(loop: clike.Loop) -> None:
    """`goto L;` as `continue;` where `L` is the last statement of the loop it is in, and
    no other loop stands between: past `L` comes the step of a `for`, or the test."""
    last = loop.body.block.last_op
    if not isinstance(last, clike.LabelOp):
        return
    leaps = [op for op in loop.walk() if isinstance(op, clike.GotoOp) and op.label == last.label]
    own = [op for op in leaps if target(op) is loop]
    for op in own:
        Rewriter.replace_op(op, clike.ContinueOp())
    if len(own) == len(leaps):
        Rewriter.erase_op(last)


def each[Op: Operation](kind: type[Op], module: ModuleOp) -> list[Op]:
    """The operations of a kind there are now, those a rewrite of one takes away among them."""
    return [op for op in module.walk() if isinstance(op, kind)]


@register_pass
class Loops:
    """Writes loops as `for`, `while (t)` and `do ... while (t)` where their shape allows."""

    name = "loops"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        # A loop comes before those it holds and those ahead of it, which may be written twice.
        left: dict[Operation, Operation | None] = {}
        for op in list(module.walk(reverse=True)):
            if isinstance(op, clike.WhileOp) and op.parent is not None:
                left[op] = left_by_break(op)
                unrotated(op)
        lives = lives_of(function, steps=True)
        for op in each(clike.WhileOp, module):
            set_before(op)
            gathered(op)
            set_early(op, lives)
            unhoisted(op, lives)
            promoted(op)
            left_at_once(op, left.get(op))
        for op in each(clike.DoOp, module):
            uninverted(op)
        for op in each(clike.DoOp, module):
            rested(op, lives)
        for op in each(clike.DoOp, module):
            entered(op)
        for op in each(clike.WhileOp, module):
            counted(op)
        for op in each(clike.ReturnOp, module):
            # What a way out of a loop sets may stand right before it by now.
            returned(op, function.returns, frozenset())
        for op in each(clike.Loop, module):
            gone_on(op)
        for op in each(clike.DoOp, module):
            sure(op, function)
