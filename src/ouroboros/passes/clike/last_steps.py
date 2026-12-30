"""What a loop does last, done before the test it ends with.

`while (1) { a; if (t) break; x += 4; }` ends with its test once the step stands before it.
The test then asks what it did of the value the step gives, and where `x` is read after the
loop the step is undone there.
"""

from __future__ import annotations

from itertools import takewhile
from typing import cast

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.copies import low, written_at
from ouroboros.passes.clike.effects import always_works, effects, sets
from ouroboros.passes.clike.expressions import bits, number, variable
from ouroboros.passes.clike.into_tests import set_at, settable
from ouroboros.passes.clike.liveness import Lives
from ouroboros.passes.clike.operators import compound, stepped
from ouroboros.passes.clike.statements import assignment, jumps, setting, untouched, work_of
from ouroboros.passes.clike.ways_out import guard_of, way_out


def carrier(made: clike.Store, loop: clike.WhileOp, alone: bool = True) -> clike.AssignOp | None:
    """The `y = x + 4;` before a last `x = y;` of `loop`, where both hold the same and nothing
    else sets either, or reads `y` if that is to be `alone`."""
    read = made.value.owner if isinstance(made, clike.AssignOp) and not made.op.data else None
    if not isinstance(read, clike.ReadOp) or sets(made.place, loop) != [made]:
        return None
    if clike.held(read.place) != clike.held(made.place):
        return None
    if not variable(read.place) or (alone and len(list(read.place.uses)) != 2):
        return None
    found, *others = sets(read.place, loop) or [None]
    if others or not isinstance(found, clike.AssignOp):
        return None
    holder = found.parent_op()
    beside = holder is not None and holder.parent is loop.body.block
    return found if beside and assignment(holder) is found else None


def more(made: clike.Store, value: SSAValue | None, wide: int) -> int | None:
    """How much more `x` holds after `x++`, `x -= 4`, or `x = value` where that is `x + 4`,
    in its lowest `wide` bits."""
    if not isinstance(made, clike.AssignOp):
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


def added(made: clike.Store, loop: clike.WhileOp) -> int | None:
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


def asks_of_next(read: clike.ReadOp, made: clike.Store, loop: clike.WhileOp) -> bool:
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


def uncarried(made: clike.Store, loop: clike.WhileOp, test: Region) -> None:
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


def asks_of_sum(read: clike.ReadOp, made: clike.Store) -> bool:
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


def steps_in(made: clike.Store, last: list[Operation], test: Region) -> bool:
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
    made: clike.Store,
    last: list[Operation],
    loop: clike.WhileOp,
) -> bool:
    """Whether a test can ask what it does of an `x` after the statements that set it next."""
    test = read.parent_region()
    assert test is not None
    return asks_of_next(read, made, loop) or asks_of_sum(read, made) or steps_in(made, last, test)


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
