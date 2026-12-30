"""The way out of a `while (1)` made its test.

Loops come from the structuring as `while (1)` with an `if (!t) break;` in them. Where that
is the first or the last thing a turn does it is the loop's test. What stands before it is
taken into the test, put before the loop or moved after the test, where the function does
the same then.
"""

from __future__ import annotations

from collections.abc import Set
from itertools import takewhile

from xdsl.ir import Attribute, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import effects, idle, invariant, sets
from ouroboros.passes.clike.expressions import expression, turned_test, variable
from ouroboros.passes.clike.into_tests import asked_itself, set_inside, taken_in
from ouroboros.passes.clike.liveness import Lives
from ouroboros.passes.clike.statements import (
    assignment,
    equal,
    jumps,
    statements_before,
    target,
    work_of,
)

# The most operations that are written twice so that a loop has a test.
TWICE = 24


def labels(loop: clike.WhileOp) -> set[Attribute]:
    """The labels that stand in a loop."""
    return {op.label for op in loop.walk() if isinstance(op, clike.LabelOp)}


def goes_on(statement: Operation, loop: clike.WhileOp) -> bool:
    """Whether a statement of a loop may go on with the loop, or to a label in it."""
    known = labels(loop)
    return any(
        op.label in known if isinstance(op, clike.GotoOp) else target(op) is loop
        for op in statement.walk()
        if isinstance(op, clike.GotoOp | clike.ContinueOp)
    )


def way_out(loop: clike.WhileOp, guard: Operation | None) -> clike.IfOp | None:
    """`guard`, a statement of a `while (1)`, where it is an `if (!t) { ...; break; }`. What
    it does before it leaves will stand after the loop. So every other way out has to do it
    as well, and there is none, and it must not go on with the loop."""
    test = expression(loop.cond)
    if not isinstance(test, clike.ConstOp) or not test.value.data:
        return None
    if not isinstance(guard, clike.IfOp) or guard.otherwise.block.first_op is not None:
        return None
    leaving = guard.then.block.last_op
    if not isinstance(leaving, clike.BreakOp):
        return None
    if leaving.prev_op is None:
        return guard
    alone = jumps(loop, clike.BreakOp) == [leaving]
    return guard if alone and not goes_on(guard, loop) else None


def guard_of(loop: clike.WhileOp, last: bool) -> clike.IfOp | None:
    """The `if (!t) { ...; break; }` a `while (1)` begins, or with `last` ends, with."""
    block = loop.body.block
    guard = way_out(loop, block.last_op if last else block.first_op)
    if last and (guard is block.first_op or jumps(loop, clike.ContinueOp)):
        # A `continue` in a `do` goes to the test, which in the `while (1)` it skips.
        return None
    return guard


def early_way_out(loop: clike.WhileOp) -> clike.IfOp | None:
    """The first `if` of a `while (1)`, where that is a way out and more of the loop follows
    it: with nothing before it, it is the loop's test."""
    body = loop.body.block
    guard = way_out(loop, next((op for op in body.ops if isinstance(op, clike.IfOp)), None))
    return None if guard is body.last_op else guard


def stays_in(statement: Operation) -> bool:
    """Whether no `break` or `continue` in a statement is about a loop around it."""
    return not any(
        isinstance(op, clike.BreakOp | clike.ContinueOp)
        and ((to := target(op)) is None or not statement.is_ancestor(to))
        for op in statement.walk()
    )


def left_by_break(loop: clike.WhileOp) -> Operation | None:
    """`while (1) { ...; if (t) return v; }` as `while (1) { ...; if (t) break; } return v;`,
    and the same of a `goto`, where no `break` leaves the loop: nothing comes to what stands
    after it. That is for its first `if` or its last statement, which can be its test. Gives
    what stands after it then."""
    test = expression(loop.cond)
    if not isinstance(test, clike.ConstOp) or not test.value.data or jumps(loop, clike.BreakOp):
        return None
    body, known = loop.body.block, labels(loop)
    for guard in (next((op for op in body.ops if isinstance(op, clike.IfOp)), None), body.last_op):
        if not isinstance(guard, clike.IfOp) or guard.otherwise.block.first_op is not None:
            continue
        leaving = guard.then.block.last_op
        named = isinstance(leaving, clike.GotoOp) and leaving.label not in known
        if isinstance(leaving, clike.ReturnOp) or named:
            Rewriter.insert_op(clike.BreakOp(), InsertPoint.before(leaving))
            leaving.detach()
            Rewriter.insert_op(leaving, InsertPoint.after(loop))
            return leaving
    return None


def left_at_once(loop: clike.WhileOp, leaving: Operation | None) -> None:
    """Undo `left_by_break` where that gave the loop no test."""
    if leaving is not None and loop.parent is not None and loop.next_op is leaving:
        (way,) = jumps(loop, clike.BreakOp)
        leaving.detach()
        Rewriter.replace_op(way, leaving)


def unrotated(loop: clike.WhileOp) -> None:
    """`a; while (1) { b; a; }` as `while (1) { a; b; }`, as was written before a compiler
    had the loop begin with its second half."""
    test, before = expression(loop.cond), statements_before(loop)
    if not isinstance(test, clike.ConstOp) or not test.value.data or jumps(loop, clike.ContinueOp):
        return
    body = list(loop.body.block.ops)
    twice = list(
        takewhile(
            lambda pair: equal(*pair) and stays_in(pair[1]),
            zip(reversed(before), reversed(body), strict=False),
        )
    )
    first = loop.body.block.first_op
    if not twice or first is None or len(twice) == len(body):
        return
    for once, again in reversed(twice):
        Rewriter.erase_op(once)
        again.detach()
        loop.body.block.insert_op_before(again, first)


def set_before(loop: clike.WhileOp) -> None:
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


def gathered(loop: clike.WhileOp) -> None:
    """`while (1) { x = f(); if (x < 0) break; ... }` as `while (1) { if ((x = f()) < 0)
    break; ... }`, which begins with its test. A variable that does no more than carry a
    value to the test goes: `v = f(); *p = v; if (v < 0) break;` is `if ((*p = f()) < 0)
    break;`, and `v = *p; *p = v - 1; if (v < 1) break;` is `if ((*p)-- < 1) break;`."""
    guard = early_way_out(loop)
    if guard is not None:
        set_inside(statements_before(guard), guard.cond)


def hoisted(guard: clike.IfOp) -> list[Operation]:
    """The last statements before a way out that set a variable it does not ask for, and do
    nothing else."""
    asked = [op.place for op in guard.cond.walk() if isinstance(op, clike.ReadOp)]
    found: list[Operation] = []
    for statement in reversed(statements_before(guard)):
        assign = assignment(statement)
        if assign is None or not variable(assign.place) or not idle(work_of(assign)):
            break
        if assign.place in asked:
            break
        found.insert(0, statement)
    return found


def needed(statements: list[Operation], live: Set[SSAValue]) -> list[Operation]:
    """Which of some assignments, one after the other, work out what is read in the end."""
    found: list[Operation] = []
    wanted = set(live)
    for statement in reversed(statements):
        assign = assignment(statement)
        if assign is not None and assign.place in wanted:
            wanted |= {op.place for op in work_of(assign) if isinstance(op, clike.ReadOp)}
            found.insert(0, statement)
    return found


def unhoisted(loop: clike.WhileOp, lives: Lives | None) -> None:
    """`while (1) { v = f(); t = *p; if (v) break; ... }` as `while (1) { v = f(); if (v)
    break; t = *p; ... } t = *p;`, which begins with its test. What two ways both begin with
    a compiler works out once, before it is known which is taken."""
    guard = early_way_out(loop)
    if guard is None or lives is None or effects(guard.cond.walk()):
        return
    late = hoisted(guard)
    first = statements_before(guard)[: -len(late) or None]
    if not late or len(first) > 1 or (first and taken_in(first[0], guard.cond)[0] is None):
        return
    if jumps(loop, clike.BreakOp) != [guard.then.block.last_op]:
        return
    places = {assign.place for op in late if (assign := assignment(op)) is not None}
    live = lives.after.get(loop, lives.places) | (places - lives.places)
    # What the way out does before it leaves may ask for them too.
    asked = {op.place for op in guard.then.walk() if isinstance(op, clike.ReadOp)}
    after = needed(late, live | asked)
    if sum(len(list(op.walk())) for op in after) > TWICE:
        return
    Rewriter.insert_op([op.clone() for op in after], InsertPoint.at_start(guard.then.block))
    for op in reversed(late):
        op.detach()
        loop.body.block.insert_op_after(op, guard)
    if first:
        asked_itself(first[0], guard.cond)
    gathered(loop)


def promoted(loop: clike.WhileOp) -> None:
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
    made = clike.DoOp(regions=[body, cond]) if last else clike.WhileOp(regions=[cond, body])
    block = loop.parent_block()
    assert block is not None
    block.insert_ops_after(leaving, loop)
    Rewriter.replace_op(loop, made)
