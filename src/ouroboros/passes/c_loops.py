"""Loops written the way a person would: with the test they are left by as their own, as
`while (t)` or `do ... while (t)`, and as `for` where they start, test and step a counter.
"""

from __future__ import annotations

from collections.abc import Mapping

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import c
from ouroboros.passes.c_idioms import (
    STEPS,
    expression,
    jumps,
    number,
    same,
    tree,
    turned_test,
    untouched,
    variable,
)
from ouroboros.passes.c_variables import assignment
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.statements import OPPOSITE


def sets(place: SSAValue, within: Operation) -> list[Operation]:
    """The assignments and steps of `place` inside `within`."""
    return [
        use.operation
        for use in place.uses
        if isinstance(use.operation, c.AssignOp | c.StepOp) and within.is_ancestor(use.operation)
    ]


def invariant(value: SSAValue, loop: Operation) -> bool:
    """Whether `value` is worked out of numbers and of variables `loop` does not set."""
    return all(
        isinstance(op, c.ConstOp | c.CastOp | c.BinaryOp)
        or (isinstance(op, c.ReadOp) and variable(op.place) and not sets(op.place, loop))
        for op in tree(value)
    )


def way_out(loop: c.WhileOp, guard: Operation | None) -> c.IfOp | None:
    """`guard`, a statement of a `while (1)`, where it is an `if (!t) { ...; break; }`. What
    it does before it leaves is done by every other way out as well, so there is none."""
    test = expression(loop.cond)
    if not isinstance(test, c.ConstOp) or not test.value.data:
        return None
    if not isinstance(guard, c.IfOp) or guard.otherwise.block.first_op is not None:
        return None
    leaving = guard.then.block.last_op
    if not isinstance(leaving, c.BreakOp):
        return None
    if leaving.prev_op is not None and jumps(loop, c.BreakOp) != [leaving]:
        return None
    return guard


def guard_of(loop: c.WhileOp, last: bool) -> c.IfOp | None:
    """The `if (!t) { ...; break; }` a `while (1)` begins, or with `last` ends, with."""
    block = loop.body.block
    guard = way_out(loop, block.last_op if last else block.first_op)
    if last and (guard is block.first_op or jumps(loop, c.ContinueOp)):
        # A `continue` in a `do` goes to the test, which in the `while (1)` it skips.
        return None
    return guard


def early_way_out(loop: c.WhileOp) -> c.IfOp | None:
    """The first `if` of a `while (1)`, where that is a way out and more of the loop follows
    it: with nothing before it, it is the loop's test."""
    body = loop.body.block
    guard = way_out(loop, next((op for op in body.ops if isinstance(op, c.IfOp)), None))
    return None if guard is body.last_op else guard


def set_before(loop: c.WhileOp) -> None:
    """`while (1) { x = e; if (!t) break; ... }` as `x = e; while (1) { if (!t) break; ... }`
    where the loop sets `x` only there, and to the same on every turn."""
    guard, block = early_way_out(loop), loop.parent_block()
    if guard is None or block is None:
        return
    while (first := loop.body.block.first_op) is not guard:
        assign = assignment(first)
        if first is None or assign is None or not variable(assign.place):
            return
        if len(sets(assign.place, loop)) != 1 or not invariant(assign.value, loop):
            return
        first.detach()
        block.insert_op_before(first, loop)


def promoted(loop: c.WhileOp) -> None:
    """`while (1) { if (!t) { a; break; } ... }` as `while (t) { ... } a;`, and
    `while (1) { ...; if (!t) { a; break; } }` as `do { ... } while (t); a;`. Where
    something else leaves the loop too, `a` has to be nothing."""
    guard = guard_of(loop, False)
    last = guard is None
    if last:
        guard = guard_of(loop, True)
    if guard is None:
        return
    cond = turned_test(guard)
    *leaving, out = list(guard.then.block.ops)
    Rewriter.erase_op(out)
    for op in leaving:
        op.detach()
    Rewriter.erase_op(guard)
    body = Region()
    loop.body.move_blocks(body)
    made = c.DoOp(regions=[body, cond]) if last else c.WhileOp(regions=[cond, body])
    block = loop.parent_block()
    assert block is not None
    block.insert_ops_after(leaving, loop)
    Rewriter.replace_op(loop, made)


def started(op: Operation | None) -> c.AssignOp | None:
    """The `x = k` of a statement that sets a variable to a number of its own type."""
    assign = expression(op.value) if isinstance(op, c.ExprOp) else None
    if not isinstance(assign, c.AssignOp) or assign.op.data:
        return None
    if not variable(assign.place) or number(assign.value) is None:
        return None
    return assign if assign.value.type == c.held(assign.place) else None


def copied(loop: c.DoOp) -> dict[SSAValue, SSAValue]:
    """The place a `do` ends by copying another to, by that other, where nothing goes on
    to the test past the copy. Only a variable is one value in every expression, and
    reads of two types are never alike, so only a variable copied to one of its own type
    ever makes two tests alike."""
    last = loop.body.block.last_op
    assign = expression(last.value) if isinstance(last, c.ExprOp) else None
    if not isinstance(assign, c.AssignOp) or assign.op.data or jumps(loop, c.ContinueOp):
        return {}
    read = assign.value.owner
    return {read.place: assign.place} if isinstance(read, c.ReadOp) else {}


def opposite(test: SSAValue, tested: SSAValue, alias: Mapping[SSAValue, SSAValue]) -> bool:
    """Whether `test` asks the opposite of what `tested` asks, of the same values."""
    t, g = test.owner, tested.owner
    if not isinstance(t, c.BinaryOp) or not isinstance(g, c.BinaryOp) or t.floating or g.floating:
        return False
    sides = same(t.lhs, g.lhs, alias) and same(t.rhs, g.rhs, alias)
    return sides and OPPOSITE.get(g.op.data) == t.op.data


def given_back(late: c.ReturnOp, early: c.ReturnOp, starts: dict[SSAValue, c.AssignOp]) -> bool:
    """Whether `late` gives back what `early` does once each variable `starts` sets
    holds its number."""
    value, wanted = c.expression_of(late.value), c.expression_of(early.value)
    if value is None or wanted is None:
        return value is None and wanted is None
    read = value.owner
    if isinstance(read, c.ReadOp) and read.place in starts:
        return number(wanted) == number(starts[read.place].value)
    kept = not any(isinstance(op, c.ReadOp) and op.place in starts for op in late.value.walk())
    return kept and same(value, wanted)


def uninverted(loop: c.DoOp) -> None:
    """`if (!t) return v; x = k; ... do { ... } while (t); return w;` as
    `x = k; ... while (t) { ... } return w;`: the `while` a compiler tests once before
    it goes in, where `w`, with each such `x` at its `k`, is `v`."""
    starts: dict[SSAValue, c.AssignOp] = {}
    guard = loop.prev_op
    while guard is not None and (start := started(guard)) is not None:
        starts.setdefault(start.place, start)
        guard = guard.prev_op
    if not isinstance(guard, c.IfOp) or guard.otherwise.block.first_op is not None:
        return
    early, late = c.lone(guard.then.block), loop.next_op
    if not isinstance(early, c.ReturnOp) or not isinstance(late, c.ReturnOp):
        return
    test, tested = c.expression_of(loop.cond), c.expression_of(guard.cond)
    alias = copied(loop)
    if test is None or tested is None or not opposite(test, tested, alias):
        return
    read = {alias.get(op.place, op.place) for op in loop.cond.walk() if isinstance(op, c.ReadOp)}
    if read & starts.keys():
        return
    if given_back(late, early, starts):
        as_while(loop, guard, alias)


def as_while(loop: c.DoOp, guard: c.IfOp, alias: Mapping[SSAValue, SSAValue]) -> None:
    """Takes `guard` away and makes `loop` a `while`, whose test reads each place `alias`
    maps as the place it maps to."""
    for op in list(loop.cond.walk()):
        if isinstance(op, c.ReadOp) and op.place in alias:
            op.set_operands([alias[op.place]])
    Rewriter.erase_op(guard)
    cond, body = Region(), Region()
    loop.cond.move_blocks(cond)
    loop.body.move_blocks(body)
    Rewriter.replace_op(loop, c.WhileOp(regions=[cond, body]))


def starts(statement: Operation, counter: SSAValue) -> bool:
    """Whether a statement is `x = a;`, for `x` the variable `counter`."""
    made = expression(statement.value) if isinstance(statement, c.ExprOp) else None
    return isinstance(made, c.AssignOp) and not made.op.data and made.place is counter


def start_of(loop: c.WhileOp, counter: SSAValue) -> c.ExprOp | None:
    """The statement `x = a;` that starts a loop's counter `x`, for a `for` to take in:
    the one just before the loop, or an earlier `x = k;`, `k` a number, where the
    statements between neither read nor set `x`."""
    before: list[c.ExprOp] = []
    statement = loop.prev_op
    while isinstance(statement, c.ExprOp):
        before.append(statement)
        statement = statement.prev_op
    at = next((at for at, op in enumerate(before) if starts(op, counter)), None)
    if at is None or (at and (started(before[at]) is None or not untouched(before[:at], counter))):
        return None
    return before[at]


def counted(loop: c.WhileOp) -> None:
    """`x = a; while (t) { ...; x++; }` as `for (x = a; t; x++) { ... }`, where the test
    reads `x` and no `continue` would leave out the step."""
    step = loop.body.block.last_op
    if not isinstance(step, c.ExprOp):
        return
    last = expression(step.value)
    if not isinstance(last, c.StepOp | c.AssignOp):
        return
    if isinstance(last, c.AssignOp) and last.op.data not in STEPS:
        return
    counter = last.place
    tested = any(isinstance(op, c.ReadOp) and op.place is counter for op in loop.cond.walk())
    if not tested or jumps(loop, c.ContinueOp):
        return
    start = start_of(loop, counter)
    if start is not None:
        as_for(start, loop, step)


def as_for(start: c.ExprOp, loop: c.WhileOp, step: c.ExprOp) -> None:
    """`x = a; while (t) { ...; x++; }` as `for (x = a; t; x++) { ... }`, from the statement
    it starts with, the loop, and the last statement in it."""
    regions = [Region(), Region(), Region(), Region()]
    start.value.move_blocks(regions[0])
    loop.cond.move_blocks(regions[1])
    step.value.move_blocks(regions[2])
    Rewriter.erase_op(step)
    loop.body.move_blocks(regions[3])
    Rewriter.erase_op(start)
    Rewriter.replace_op(loop, c.ForOp(regions=regions))


@register_pass
class Loops:
    """Writes loops as `for`, `while (t)` and `do ... while (t)` where their shape allows."""

    name = "c_loops"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for op in list(module.walk()):
            if isinstance(op, c.WhileOp):
                set_before(op)
                promoted(op)
        for op in list(module.walk()):
            if isinstance(op, c.DoOp):
                uninverted(op)
        for op in list(module.walk()):
            if isinstance(op, c.WhileOp):
                counted(op)
