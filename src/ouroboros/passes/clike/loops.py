"""Loops written the way a person would: with the test they are left by as their own, as
`while (t)` or `do ... while (t)`, and as `for` where they start, test and step a counter.
"""

from __future__ import annotations

from collections.abc import Mapping, Set
from itertools import takewhile
from typing import cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, IRNode, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike, cs
from ouroboros.dialects.clike import OPPOSITE
from ouroboros.passes.clike.copies import low, written_at
from ouroboros.passes.clike.effects import apart, effects, memory, movable, readers, waiting
from ouroboros.passes.clike.expressions import (
    bits,
    drop,
    expression,
    number,
    reads,
    same,
    tree,
    turned_test,
    variable,
)
from ouroboros.passes.clike.liveness import Lives, lives_of
from ouroboros.passes.clike.numbers import COMPARE, fit
from ouroboros.passes.clike.operators import MIRRORED, compound, stepped
from ouroboros.passes.clike.returns import returned
from ouroboros.passes.clike.statements import (
    STEPS,
    assignment,
    away,
    jumps,
    sunk,
    target,
    untouched,
    work_of,
)
from ouroboros.passes.context import FunctionContext

# The most operations that are written twice so that a loop has a test.
TWICE = 24


def sets(place: SSAValue, within: Operation) -> list[Operation]:
    """The assignments and steps of `place` inside `within`."""
    return [
        use.operation
        for use in place.uses
        if isinstance(use.operation, clike.AssignOp | clike.StepOp)
        and within.is_ancestor(use.operation)
    ]


def invariant(value: SSAValue, loop: Operation) -> bool:
    """Whether `value` is worked out of numbers and of variables `loop` does not set."""
    return all(
        isinstance(op, clike.ConstOp | clike.CastOp | clike.BinaryOp)
        or (isinstance(op, clike.ReadOp) and variable(op.place) and not sets(op.place, loop))
        for op in tree(value)
    )


def way_out(loop: clike.WhileOp, guard: Operation | None) -> clike.IfOp | None:
    """`guard`, a statement of a `while (1)`, where it is an `if (!t) { ...; break; }`. What
    it does before it leaves is done by every other way out as well, so there is none."""
    test = expression(loop.cond)
    if not isinstance(test, clike.ConstOp) or not test.value.data:
        return None
    if not isinstance(guard, clike.IfOp) or guard.otherwise.block.first_op is not None:
        return None
    leaving = guard.then.block.last_op
    if not isinstance(leaving, clike.BreakOp):
        return None
    if leaving.prev_op is not None and jumps(loop, clike.BreakOp) != [leaving]:
        return None
    return guard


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


def equal(one: Operation, other: Operation) -> bool:
    """Whether two statements, each in a block of its own, are one written twice."""
    block, beside = one.parent_block(), other.parent_block()
    assert block is not None and beside is not None
    known: dict[IRNode | SSAValue, IRNode | SSAValue] = {block: beside}
    return one.is_structurally_equivalent(other, known)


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
    body = loop.body.block
    labels = {op.label for op in loop.walk() if isinstance(op, clike.LabelOp)}
    for guard in (next((op for op in body.ops if isinstance(op, clike.IfOp)), None), body.last_op):
        if not isinstance(guard, clike.IfOp) or guard.otherwise.block.first_op is not None:
            continue
        leaving = guard.then.block.last_op
        named = isinstance(leaving, clike.GotoOp) and leaving.label not in labels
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


def statements_before(statement: Operation) -> list[Operation]:
    """The statements that come before one in its block."""
    block = statement.parent_block()
    assert block is not None
    return list(takewhile(lambda op: op is not statement, block.ops))


def set_inside(before: list[Operation], test: Region) -> None:
    """Take the one or two statements right before a test into it, where they set what it
    asks for."""
    if len(before) == 1:
        kept(before[0], test)
    elif len(before) == 2:
        carried(*before, test)


def taken_in(
    setting: Operation, test: Region
) -> tuple[clike.AssignOp | clike.StepOp, clike.ReadOp] | tuple[None, None]:
    """What `x = e;` or `x++;` does, and where the test after it reads the `x` it can set."""
    made = expression(setting.value) if isinstance(setting, clike.ExprOp) else None
    if not isinstance(made, clike.AssignOp | clike.StepOp):
        return None, None
    read = settable(made.place, made.place, work_of(made), test)
    return (None, None) if read is None else (made, read)


def kept(setting: Operation, test: Region) -> None:
    """Take `x = e;` or `x++;` into the test after it, as `x = e` or `++x` where that reads
    `x`."""
    made, read = taken_in(setting, test)
    if made is None or read is None:
        return
    if isinstance(made, clike.StepOp):
        made.properties["post"] = IntAttr(0)

    set_at(made, read)


def carried(keeping: Operation, setting: Operation, test: Region) -> None:
    """Take `v = e; x = v;` or `v = x; x = v - 1;` into the test after it, which alone reads
    `v` besides, as `x = e`, or as `x--` or `--x`, in the place of `v`."""
    keep, assign = assignment(keeping), assignment(setting)
    if keep is None or assign is None:
        return
    v, x = keep.place, assign.place
    if not isinstance(v.owner, clike.LocalOp) or len(list(v.uses)) != 3:
        return
    read, top = settable(x, v, work_of(keep), test), assign.value.owner
    if read is None:
        return
    if isinstance(top, clike.ReadOp) and top.place is v:
        if not holds(x, v) or not movable(keep, top, cast(clike.ExprOp, setting).value):
            return
        written_at(work_of(keep), keep.value, top)
        made = assign
    elif isinstance(top, clike.BinaryOp) and reads(top.lhs, v) and number(top.rhs) == 1:
        if top.op.data not in ("+", "-") or not reads(keep.value, x) or not holds(v, x):
            return
        given = {"op": top.op, "post": IntAttr(int(not asks_after(read, top.op.data)))}
        made = clike.StepOp(operands=[x], properties=given, result_types=[assign.result.type])
        Rewriter.replace_op(assign, made)
        drop(top.result)
    else:
        return
    Rewriter.erase_op(keeping)
    set_at(made, read)
    Rewriter.erase_op(v.owner)
    if isinstance(made, clike.AssignOp):
        compound(made)
        stepped(made)


def asks_after(read: clike.ReadOp, step: str) -> bool:
    """Whether a test asks `v == 1` of a value about to become one less, or `v != 1`: it then
    asks `v == 0` of the new value instead."""
    use = read.result.get_unique_use()
    test = None if use is None else use.operation
    if step != "-" or not isinstance(test, clike.BinaryOp) or test.op.data not in ("==", "!="):
        return False
    if number(test.rhs) != 1:
        return False
    cast(clike.ConstOp, test.rhs.owner).properties["value"] = IntAttr(0)
    return True


def settable(x: SSAValue, v: SSAValue, work: list[Operation], test: Region) -> clike.ReadOp | None:
    """The read of `v` in a test in the place of which `x` can be set, with the work done for
    it: the test always comes to it, and what it does before that or beside it has no effect
    and reads nothing this may change."""
    ops = list(test.block.ops)
    for read in ops:
        later = waiting(read) if isinstance(read, clike.ReadOp) and same(read.place, v) else None
        if later is None:
            continue
        own = later.union(tree(read.results[0]))
        beside = [op for op in ops if op not in own]
        # What is read where `x` points waits for what `x` is set to. ponytail: C leaves it
        # open for a global that points at itself, which compilers set first all the same.
        known = variable(x) or isinstance(x.owner, clike.NameOp)
        waits = {use.operation for use in readers(read.results[0]) if known}
        if effects(beside):
            continue
        if not any(meets(op, x, effects(work)) for op in beside if op not in waits):
            return cast(clike.ReadOp, read)
    return None


def meets(op: Operation, x: SSAValue, calls: bool) -> bool:
    """Whether an operation may read a place, or, with `calls`, what a call changes."""
    if isinstance(op, clike.ReadOp) and same(op.place, x):
        return True
    if not memory([op]):
        return False
    return calls or not (variable(x) or (isinstance(op, clike.ReadOp) and apart(op.place, x)))


def holds(place: SSAValue, other: SSAValue) -> bool:
    """Whether a place can hold whatever `other` does: it is of the same type, or both hold
    whole numbers and it is as wide."""
    return clike.bare(clike.held(place)) == clike.bare(clike.held(other)) or 0 < bits(
        other
    ) <= bits(place)


def set_at(made: clike.AssignOp | clike.StepOp, read: clike.ReadOp) -> None:
    """Have what a statement sets set where an expression has `read`, for the value it
    gives."""
    statement = made.parent_op()
    assert statement is not None
    written_at([*work_of(made), made], made.result, read)
    Rewriter.erase_op(statement)


def always_works(ops: list[Operation]) -> bool:
    """Whether operations do nothing but work a value out of numbers, of variables and of
    what the program names, so that they can be done where nobody asks for the value."""
    follows = clike.DerefOp, clike.SubscriptOp, clike.MemberOp, clike.CallOp, cs.ApplyOp
    divides = (isinstance(op, clike.BinaryOp) and op.op.data in ("/", "%") for op in ops)
    return not (effects(ops) or any(isinstance(op, follows) for op in ops) or any(divides))


def setting(statement: Operation) -> clike.AssignOp | clike.StepOp | None:
    """The `x = e`, `x += e` or `x++` a statement is, but for one that divides."""
    made = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    kept = isinstance(made, clike.StepOp | clike.AssignOp) and made.op.data not in ("/", "%")
    return made if kept else None


def carrier(
    made: clike.AssignOp | clike.StepOp, loop: clike.WhileOp, alone: bool = True
) -> clike.AssignOp | None:
    """The `y = x + 4;` before a last `x = y;` of `loop`, where nothing else sets either, or
    reads `y` if that is to be `alone`."""
    read = made.value.owner if isinstance(made, clike.AssignOp) and not made.op.data else None
    if not isinstance(read, clike.ReadOp) or sets(made.place, loop) != [made]:
        return None
    if not variable(read.place) or (alone and len(list(read.place.uses)) != 2):
        return None
    found, *others = sets(read.place, loop) or [None]
    if others or not isinstance(found, clike.AssignOp):
        return None
    holder = found.parent_op()
    beside = holder is not None and holder.parent is loop.body.block
    return found if beside and assignment(holder) is found else None


def more(made: clike.AssignOp | clike.StepOp, value: SSAValue | None, wide: int) -> int | None:
    """How much more `x` holds after `x++`, `x -= 4`, or `x = value` where that is `x + 4`,
    in its lowest `wide` bits."""
    if isinstance(made, clike.StepOp):
        return 1 if made.op.data == "+" else -1
    symbol, by = made.op.data, made.value
    if not symbol:
        total = low(made.value if value is None else value, wide)
        read = low(total.lhs, wide) if isinstance(total, clike.BinaryOp) else None
        if not isinstance(total, clike.BinaryOp) or not isinstance(read, clike.ReadOp):
            return None
        if read.place is not made.place:
            return None
        symbol, by = total.op.data, total.rhs
    known = number(by)
    return None if known is None else {"+": known, "-": -known}.get(symbol)


def added(made: clike.AssignOp | clike.StepOp, loop: clike.WhileOp) -> int | None:
    """How much a last `x += 4;` of `loop` adds, or a last `x = y;` where `y` is `x + 4`."""
    # What is added to a pointer counts its items: a sum of bytes is cast to one, which
    # `more` takes for no sum.
    wide = 64 if isinstance(clike.held(made.place), clike.PointerType) else bits(made.place)
    carried = carrier(made, loop, alone=False)
    return more(made, None if carried is None else carried.value, wide) if wide else None


def undoing(place: SSAValue, by: int) -> clike.ExprOp:
    """The statement `x -= 4;` that undoes `x += 4;`."""
    kind, wide = clike.held(place), bits(place) or 64
    by %= 1 << wide
    down = by < 1 << (wide - 1)
    value = IntAttr(by if down else (1 << wide) - by)
    counts = clike.IntType.of(wide) if isinstance(kind, clike.PointerType) else kind
    left = clike.ConstOp(properties={"value": value}, result_types=[counts])
    undone = clike.AssignOp(
        operands=[place, left.result],
        properties={"op": StringAttr("-" if down else "+")},
        result_types=[kind],
    )
    block = Block([left, undone, clike.YieldOp(operands=[undone.result])])
    statement = clike.ExprOp(regions=[Region(block)])
    stepped(undone)
    return statement


def moved_on(last: SSAValue, by: int, test: clike.BinaryOp) -> None:
    """Have `test` ask for `by` more than the `last` on its right."""
    top = cast(Operation, last.owner)
    if (
        isinstance(top, clike.BinaryOp)
        and top.op.data in ("+", "-")
        and number(top.rhs) is not None
    ):
        last, by = top.rhs, by if top.op.data == "+" else -by
        top = cast(Operation, last.owner)
    known = number(last)
    after = clike.ConstOp(
        properties={"value": IntAttr(((known or 0) + by) % (1 << bits(last)))},
        result_types=[last.type],
    )
    if known is not None:
        Rewriter.replace_op(top, after)
        return
    total = clike.BinaryOp(
        operands=[last, after.result], properties={"op": StringAttr("+")}, result_types=[last.type]
    )
    block = test.parent_block()
    assert block is not None
    block.insert_ops_before([after, total], test)
    test.set_operands([test.lhs, total.result])


def asks_of_next(
    read: clike.ReadOp, made: clike.AssignOp | clike.StepOp, loop: clike.WhileOp
) -> bool:
    """Whether a test only asks `x == e` of an `x` that is about to be 4 more, say, or `x !=
    e`: it then asks `x == e + 4` instead, of the new value."""
    value: SSAValue = read.result
    while (use := value.get_unique_use()) is not None and isinstance(use.operation, clike.CastOp):
        value = use.operation.result
    test = None if use is None else use.operation
    if not isinstance(test, clike.BinaryOp) or test.op.data not in ("==", "!="):
        return False
    wide = bits(value)
    if test.lhs is not value or value.type != test.rhs.type or low(value, wide) is not read:
        return False
    carried = carrier(made, loop)
    by = more(made, None if carried is None else carried.value, wide) if wide else None
    if by is None:
        return False
    moved_on(test.rhs, by, test)
    if carried is not None and isinstance(made, clike.AssignOp):
        at_once(carried, made)
    return True


def at_once(carried: clike.AssignOp, made: clike.AssignOp) -> None:
    """`y = x + 4; ...; x = y;`, where nothing else reads `y`, as `...; x += 4;`."""
    statement = carried.parent_op()
    assert statement is not None
    written_at(work_of(carried), carried.value, cast(clike.ReadOp, made.value.owner))
    Rewriter.erase_op(statement)
    compound(made)
    stepped(made)


def uncarried(made: clike.AssignOp | clike.StepOp, loop: clike.WhileOp, test: Region) -> None:
    """`y = x + 4; ...; x = y;` before a last test that alone reads `y` besides as `...;
    x += 4;`, with the test asking for `x`."""
    carried = carrier(made, loop, alone=False)
    if carried is None or not isinstance(made, clike.AssignOp) or added(made, loop) is None:
        return
    asks = [use.operation for use in carried.place.uses if use.operation is not carried]
    asks.remove(cast(Operation, made.value.owner))
    if all(isinstance(op, clike.ReadOp) and op.parent_region() is test for op in asks):
        for read in asks:
            read.operands[0] = made.place
        at_once(carried, made)


def asks_of_sum(read: clike.ReadOp, made: clike.AssignOp | clike.StepOp) -> bool:
    """Whether a test asks for `x + 1` or `x * 6 + 6` of an `x` that is about to be 1 more: it
    then asks for `x` or `x * 6` instead, of the new value."""
    by, value, wide = more(made, None, bits(made.place)), read.result, bits(made.place)
    while by is not None and (use := value.get_unique_use()) is not None:
        op = use.operation
        if not isinstance(op, clike.CastOp | clike.BinaryOp) or bits(op.results[0]) > wide:
            return False
        value, wide = op.results[0], bits(op.results[0])
        known = number(op.rhs) if isinstance(op, clike.BinaryOp) else None
        if isinstance(op, clike.CastOp) and wide > 1:
            continue
        if known is None or not isinstance(op, clike.BinaryOp) or op.op.data not in ("*", "+"):
            return False
        if op.op.data == "*":
            by *= known
            continue
        if known < by:
            return False
        if left := (known - by) % (1 << wide):
            cast(clike.ConstOp, op.rhs.owner).properties["value"] = IntAttr(left)
        else:
            value.replace_all_uses_with(op.lhs)
            Rewriter.erase_op(op)
        return True
    return False


def steps_in(made: clike.AssignOp | clike.StepOp, last: list[Operation], test: Region) -> bool:
    """Whether a test that asks for an `x` which is about to be 1 more can step it itself, as in
    `*x++ == 7`; it then does."""
    statement = made.parent_op()
    beside = [op for op in last if op is not statement]
    if not isinstance(made, clike.StepOp) or not untouched(beside, made.place):
        return False
    read = settable(made.place, made.place, work_of(made), test)
    if read is None:
        return False
    set_at(made, read)
    return True


def asks_ahead(
    read: clike.ReadOp,
    made: clike.AssignOp | clike.StepOp,
    last: list[Operation],
    loop: clike.WhileOp,
) -> bool:
    """Whether a test can ask what it does of an `x` after the statements that set it next."""
    test = read.parent_region()
    assert test is not None
    return asks_of_next(read, made, loop) or asks_of_sum(read, made) or steps_in(made, last, test)


def hoisted(guard: clike.IfOp) -> list[Operation]:
    """The last statements before a way out that set a variable it does not ask for, and do
    nothing else."""
    asked = [op.place for op in guard.cond.walk() if isinstance(op, clike.ReadOp)]
    found: list[Operation] = []
    for statement in reversed(statements_before(guard)):
        assign = assignment(statement)
        if assign is None or not variable(assign.place) or effects(work_of(assign)):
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


def asked_itself(setting: Operation, test: Region) -> None:
    """Take `x = e;` into the test after it as `e`, where nothing but that reads `x`."""
    made, read = taken_in(setting, test)
    if not isinstance(made, clike.AssignOp) or read is None:
        return
    if isinstance(made.place.owner, clike.LocalOp) and len(list(made.place.uses)) == 2:
        written_at(work_of(made), made.value, read)
        Rewriter.erase_op(setting)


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
    after = needed(late, live)
    if sum(len(list(op.walk())) for op in after) > TWICE:
        return
    # What the way out does before it leaves may ask for them too.
    Rewriter.insert_op([op.clone() for op in after], InsertPoint.at_start(guard.then.block))
    for op in reversed(late):
        op.detach()
        loop.body.block.insert_op_after(op, guard)
    if first:
        asked_itself(first[0], guard.cond)
    gathered(loop)


def returns_first(body: Block) -> bool:
    """Whether a loop begins with a way out of the function, which makes the test it begins
    with together with the next way out."""
    first = body.first_op
    return isinstance(first, clike.IfOp) and isinstance(first.then.block.last_op, clike.ReturnOp)


def set_early(loop: clike.WhileOp, lives: Lives | None) -> None:
    """`while (1) { a; if (t) break; x = k; }` as `while (1) { a; x = k; if (t) break; }`,
    which ends with its test. Where `x` is read after the loop, a step of it is undone there."""
    block = loop.body.block
    last = list(takewhile(setting, reversed(list(block.ops))))
    guard = way_out(loop, last[-1].prev_op) if last else None
    if guard is None or guard_of(loop, False) is not None or jumps(loop, clike.ContinueOp):
        return
    if returns_first(block):
        return
    if lives is None or clike.lone(guard.then.block) is None:
        return
    made = {assign.place: assign for op in last if (assign := setting(op)) is not None}
    if len(made) != len(last) or not all(always_works(work_of(assign)) for assign in made.values()):
        return
    asked = list(guard.cond.walk())
    if effects(asked) or not made.keys() <= lives.places:
        return
    late = made.keys() & lives.after.get(loop, lives.places)
    steps = {place: added(made[place], loop) for place in late}
    if late and (
        None in steps.values() or jumps(loop, clike.BreakOp) != list(guard.then.block.ops)
    ):
        return
    read = [op for op in asked if isinstance(op, clike.ReadOp) and op.place in made]
    if read and not (len(read) == 1 and asks_ahead(read[0], made[read[0].place], last, loop)):
        return
    guard.detach()
    block.add_op(guard)
    after = [undoing(place, by) for place in made if (by := steps.get(place)) is not None]
    Rewriter.insert_op(after, InsertPoint.after(loop))
    for assign in made.values():
        uncarried(assign, loop, guard.cond)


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


def started(op: Operation | None) -> clike.AssignOp | None:
    """The `x = k` of a statement that sets a variable to a number of its own type."""
    assign = expression(op.value) if isinstance(op, clike.ExprOp) else None
    if not isinstance(assign, clike.AssignOp) or assign.op.data:
        return None
    if not variable(assign.place) or number(assign.value) is None:
        return None
    return assign if assign.value.type == clike.held(assign.place) else None


def copied(loop: clike.DoOp) -> dict[SSAValue, SSAValue]:
    """The place a `do` ends by copying another to, by that other, where nothing goes on
    to the test past the copy. Only a variable is one value in every expression, and
    reads of two types are never alike, so only a variable copied to one of its own type
    ever makes two tests alike."""
    last = loop.body.block.last_op
    assign = expression(last.value) if isinstance(last, clike.ExprOp) else None
    if not isinstance(assign, clike.AssignOp) or assign.op.data or jumps(loop, clike.ContinueOp):
        return {}
    read = assign.value.owner
    return {read.place: assign.place} if isinstance(read, clike.ReadOp) else {}


def opposite(test: SSAValue, tested: SSAValue, alias: Mapping[SSAValue, SSAValue]) -> bool:
    """Whether `test` asks the opposite of what `tested` asks, of the same values."""
    t, g = test.owner, tested.owner
    if (
        not isinstance(t, clike.BinaryOp)
        or not isinstance(g, clike.BinaryOp)
        or t.floating
        or g.floating
    ):
        return False
    sides = same(t.lhs, g.lhs, alias) and same(t.rhs, g.rhs, alias)
    return sides and OPPOSITE.get(g.op.data) == t.op.data


def given_back(
    late: clike.ReturnOp, early: clike.ReturnOp, starts: dict[SSAValue, clike.AssignOp]
) -> bool:
    """Whether `late` gives back what `early` does once each variable `starts` sets
    holds its number."""
    value, wanted = clike.expression_of(late.value), clike.expression_of(early.value)
    if value is None or wanted is None:
        return value is None and wanted is None
    read = value.owner
    if isinstance(read, clike.ReadOp) and read.place in starts:
        return number(wanted) == number(starts[read.place].value)
    kept = not any(isinstance(op, clike.ReadOp) and op.place in starts for op in late.value.walk())
    return kept and same(value, wanted)


def uninverted(loop: clike.DoOp) -> None:
    """`if (!t) return v; x = k; ... do { ... } while (t); return w;` as
    `x = k; ... while (t) { ... } return w;`: the `while` a compiler tests once before
    it goes in, where `w`, with each such `x` at its `k`, is `v`."""
    starts: dict[SSAValue, clike.AssignOp] = {}
    guard = loop.prev_op
    while guard is not None and (start := started(guard)) is not None:
        starts.setdefault(start.place, start)
        guard = guard.prev_op
    if not isinstance(guard, clike.IfOp) or guard.otherwise.block.first_op is not None:
        return
    early, late = clike.lone(guard.then.block), loop.next_op
    if not isinstance(early, clike.ReturnOp) or not isinstance(late, clike.ReturnOp):
        return
    test, tested = clike.expression_of(loop.cond), clike.expression_of(guard.cond)
    alias = copied(loop)
    if test is None or tested is None or not opposite(test, tested, alias):
        return
    read = {
        alias.get(op.place, op.place) for op in loop.cond.walk() if isinstance(op, clike.ReadOp)
    }
    if read & starts.keys():
        return
    if given_back(late, early, starts):
        Rewriter.erase_op(guard)
        as_while(loop, alias)


def alike(a: SSAValue, b: SSAValue, alias: Mapping[SSAValue, SSAValue]) -> bool:
    """Whether two tests ask the same of the same values, `y < x` the same as `x > y`."""
    if same(a, b, alias):
        return True
    x, y = a.owner, b.owner
    if (
        not isinstance(x, clike.BinaryOp)
        or not isinstance(y, clike.BinaryOp)
        or x.floating
        or y.floating
    ):
        return False
    turned = MIRRORED.get(x.op.data) == y.op.data
    return turned and same(x.lhs, y.rhs, alias) and same(x.rhs, y.lhs, alias)


def rested(loop: clike.DoOp, lives: Lives | None) -> None:
    """`if (t) { x = e; do { ... } while (t); }` as `x = e; while (t) { ... }`, where `e`
    can be worked out whether or not it is needed, and nothing else reads `x`."""
    block = loop.parent_block()
    guard = None if block is None else block.parent_op()
    if block is None or not isinstance(guard, clike.IfOp) or guard.then.block is not block:
        return
    if lives is None or loop.next_op is not None or guard.otherwise.block.first_op is not None:
        return
    before = statements_before(loop)
    made = {assign.place: assign for op in before if (assign := assignment(op)) is not None}
    if len(made) != len(before) or not all(always_works(work_of(op)) for op in made.values()):
        return
    test, tested = clike.expression_of(loop.cond), clike.expression_of(guard.cond)
    if test is None or tested is None or effects(guard.cond.walk()):
        return
    if any(isinstance(op, clike.ReadOp) and op.place in made for op in guard.cond.walk()):
        return
    if not made.keys() <= lives.places - lives.after.get(guard, lives.places):
        return
    alias = copied(loop)
    if alike(test, tested, alias):
        for op in [*before, loop]:
            op.detach()
        holder = guard.parent_block()
        assert holder is not None
        holder.insert_ops_before([*before, loop], guard)
        Rewriter.erase_op(guard)
        as_while(loop, alias)


def entered(loop: clike.DoOp) -> None:
    """`x = 0; do { ... } while (x != 7);` as `x = 0; while (x != 7) { ... }`, as the test
    holds of the number the loop starts with."""
    test = expression(loop.cond)
    if not isinstance(test, clike.BinaryOp) or test.op.data not in COMPARE:
        return
    counter, last = test.lhs.owner, number(test.rhs)
    if not isinstance(counter, clike.ReadOp) or not variable(counter.place) or last is None:
        return
    start = start_of(loop, counter.place)
    made = None if start is None else started(start)
    first = None if made is None else number(made.value)
    whole = clike.bare(test.rhs.type)
    if first is None or test.lhs.type != test.rhs.type or not isinstance(whole, clike.IntType):
        return
    kind = whole.bits.data, bool(whole.signed.data), 0
    if COMPARE[test.op.data](fit(first, kind), fit(last, kind)):
        sunk(as_while(loop, {}))


def kept_bits(value: SSAValue) -> tuple[SSAValue, int]:
    """What a whole number is cast from, and how many of its low bits the casts keep: it is
    0 where those are."""
    kept = bits(value)
    while (
        isinstance(made := value.owner, clike.CastOp) and min(bits(value), bits(made.operand)) > 1
    ):
        value = made.operand
        kept = min(kept, bits(value))
    return value, kept


def zero_or_not(test: SSAValue | None, symbol: str) -> tuple[SSAValue, int] | None:
    """The `kept_bits` of what a test compares with 0 by `symbol`."""
    op = None if test is None else test.owner
    if not isinstance(op, clike.BinaryOp) or op.op.data != symbol or number(op.rhs) != 0:
        return None
    value, kept = kept_bits(op.lhs)
    return (value, kept) if kept > 1 else None


def ends_with(outer: Operation | None, loop: Operation) -> bool:
    """Whether a turn of `outer` ends where `loop` does."""
    at: Operation | None = loop
    while at is not None and at is not outer and at.next_op is None:
        at = at.parent_op()
        if at is not outer and not isinstance(at, clike.IfOp):
            return False
    return at is outer and at is not None


def asked_before(setting: Operation, loop: clike.DoOp, kept: int) -> clike.IfOp | None:
    """The `if (v == 0) continue;` right before a `x = v;`, where that goes on past `loop`,
    the last of its turn, and asks for as many bits of `v` as `kept` and `x` hold."""
    guard, assign = setting.prev_op, assignment(setting)
    if assign is None or not isinstance(guard, clike.IfOp) or guard.otherwise.block.first_op:
        return None
    leave = clike.lone(guard.then.block)
    if not isinstance(leave, clike.ContinueOp) or not ends_with(target(leave), loop):
        return None
    asked = zero_or_not(clike.expression_of(guard.cond), "==")
    value, held = kept_bits(assign.value)
    if asked is None or not same(asked[0], value):
        return None
    return guard if asked[1] == min(held, kept, bits(assign.place)) else None


def ways_in(
    last: Operation | None, counter: SSAValue, after: list[Operation]
) -> list[Operation] | None:
    """The statements that set a variable last on each way through `last` and what comes
    before it, or None where a way has none. What comes after one of them goes to `after`."""
    while last is not None and untouched([last], counter):
        after.append(last)
        last = last.prev_op
    assign = assignment(last)
    if last is not None and assign is not None and assign.place is counter:
        return [last]
    if not isinstance(last, clike.IfOp):
        return None
    ends = [arm.block.last_op for arm in (last.then, last.otherwise)]
    each = [ways_in(end, counter, after) for end in ends if not away(end, frozenset())]
    if any(found is None for found in each):
        return None
    return [setting for found in each for setting in found or ()]


def spare(statements: list[Operation], loop: Operation, function: clike.FuncOp) -> bool:
    """Whether statements only set variables that nothing reads after `loop`, and may be done
    where they were not."""
    lives = lives_of(function, steps=True)
    if lives is None:
        return False
    late = lives.after.get(loop, lives.places)
    made = [assign for op in statements if (assign := assignment(op)) is not None]
    return len(made) == len(statements) and all(
        assign.place in lives.places - late and always_works(work_of(assign)) for assign in made
    )


def sure(loop: clike.DoOp, function: clike.FuncOp) -> None:
    """`if (t) { ...; if (v == 0) continue; x = v; } else { ...; x = 7; } do { ... } while
    (x != 0);` as `if (t) { ...; x = v; } else { ...; x = 7; } while (x != 0) { ... }`, where
    the turn of the loop around it ends there: each way in asks what the test does, or is
    sure of its answer."""
    asked = zero_or_not(clike.expression_of(loop.cond), "!=")
    read = None if asked is None else asked[0].owner
    if asked is None or not isinstance(read, clike.ReadOp):
        return
    after: list[Operation] = []
    settled = ways_in(loop.prev_op, read.place, after) if variable(read.place) else None
    if not settled:
        return
    guards = {}
    for setting in settled:
        assign = assignment(setting)
        known = None if assign is None else number(assign.value)
        if (known or 0) % (1 << min(asked[1], bits(read.place))):
            continue
        guard = asked_before(setting, loop, asked[1])
        if guard is None:
            return
        guards[setting] = guard
    if guards and not spare([*after, *guards], loop, function):
        return
    for guard in guards.values():
        Rewriter.erase_op(guard)
    sunk(as_while(loop, {}))


def as_while(loop: clike.DoOp, alias: Mapping[SSAValue, SSAValue]) -> clike.WhileOp:
    """Makes `loop` a `while`, whose test reads each place `alias` maps as the place it maps
    to."""
    for op in list(loop.cond.walk()):
        if isinstance(op, clike.ReadOp) and op.place in alias:
            op.set_operands([alias[op.place]])
    cond, body = Region(), Region()
    loop.cond.move_blocks(cond)
    loop.body.move_blocks(body)
    made = clike.WhileOp(regions=[cond, body])
    Rewriter.replace_op(loop, made)
    return made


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
    if not isinstance(last, clike.StepOp | clike.AssignOp):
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


def gone_on(loop: clike.WhileOp | clike.DoOp | clike.ForOp) -> None:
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
        for op in list(module.walk()):
            if isinstance(op, clike.WhileOp):
                set_before(op)
                gathered(op)
                set_early(op, lives)
                unhoisted(op, lives)
                promoted(op)
                left_at_once(op, left.get(op))
        for op in list(module.walk()):
            if isinstance(op, clike.DoOp):
                uninverted(op)
        for op in list(module.walk()):
            if isinstance(op, clike.DoOp):
                rested(op, lives)
        for op in list(module.walk()):
            if isinstance(op, clike.DoOp):
                entered(op)
        for op in list(module.walk()):
            if isinstance(op, clike.WhileOp):
                counted(op)
            elif isinstance(op, clike.ReturnOp):
                # What a way out of a loop sets may stand right before it by now.
                returned(op, function.returns, frozenset())
        for op in list(module.walk()):
            if isinstance(op, clike.WhileOp | clike.DoOp | clike.ForOp):
                gone_on(op)
        for op in list(module.walk()):
            if isinstance(op, clike.DoOp):
                sure(op, function)
