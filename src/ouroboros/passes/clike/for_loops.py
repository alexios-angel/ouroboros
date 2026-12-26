"""Loops that start, test and step a counter, as `for`."""

from __future__ import annotations

from xdsl.ir import Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import expression, number, variable
from ouroboros.passes.clike.statements import STEPS, jumps, untouched


def started(op: Operation | None) -> clike.AssignOp | None:
    """The `x = k` of a statement that sets a variable to a number of its own type."""
    assign = expression(op.value) if isinstance(op, clike.ExprOp) else None
    if not isinstance(assign, clike.AssignOp) or assign.op.data:
        return None
    if not variable(assign.place) or number(assign.value) is None:
        return None
    return assign if assign.value.type == clike.held(assign.place) else None


def starts(statement: Operation, counter: SSAValue) -> bool:
    """Whether a statement is `x = a;`, for `x` the variable `counter`."""
    made = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    return isinstance(made, clike.AssignOp) and not made.op.data and made.place is counter


def start_of(loop: clike.WhileOp | clike.DoOp, counter: SSAValue) -> clike.ExprOp | None:
    """The statement `x = a;` that starts a loop's counter `x`, for a `for` to take in:
    the one just before the loop, or an earlier `x = k;`, `k` a number, where the
    statements between neither read nor set `x`."""
    before: list[clike.ExprOp] = []
    statement = loop.prev_op
    while isinstance(statement, clike.ExprOp):
        before.append(statement)
        statement = statement.prev_op
    at = next((at for at, op in enumerate(before) if starts(op, counter)), None)
    if at is None or (at and (started(before[at]) is None or not untouched(before[:at], counter))):
        return None
    return before[at]


def counted(loop: clike.WhileOp) -> None:
    """`x = a; while (t) { ...; x++; }` as `for (x = a; t; x++) { ... }`, where the test
    reads `x` and no `continue` would leave out the step."""
    step = loop.body.block.last_op
    if not isinstance(step, clike.ExprOp):
        return
    last = expression(step.value)
    if not isinstance(last, clike.Store):
        return
    if isinstance(last, clike.AssignOp) and last.op.data not in STEPS:
        return
    counter = last.place
    tested = any(isinstance(op, clike.ReadOp) and op.place is counter for op in loop.cond.walk())
    if not tested or jumps(loop, clike.ContinueOp):
        return
    start = start_of(loop, counter)
    if start is not None:
        as_for(start, loop, step)


def as_for(start: clike.ExprOp, loop: clike.WhileOp, step: clike.ExprOp) -> None:
    """`x = a; while (t) { ...; x++; }` as `for (x = a; t; x++) { ... }`, from the statement
    it starts with, the loop, and the last statement in it."""
    regions = [Region(), Region(), Region(), Region()]
    start.value.move_blocks(regions[0])
    loop.cond.move_blocks(regions[1])
    step.value.move_blocks(regions[2])
    Rewriter.erase_op(step)
    loop.body.move_blocks(regions[3])
    Rewriter.erase_op(start)
    Rewriter.replace_op(loop, clike.ForOp(regions=regions))
