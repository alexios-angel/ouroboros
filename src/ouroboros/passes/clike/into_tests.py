"""Assignments taken into the test right after them: `x = f(); if (x < 0)` as `if ((x = f()) < 0)`.

A variable that does no more than carry a value to the test goes. Nothing the test does
before it comes to the value, or beside it, may have an effect or read what this changes.
"""

from __future__ import annotations

from typing import cast

from xdsl.dialects.builtin import IntAttr
from xdsl.ir import Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.copies import written_at
from ouroboros.passes.clike.effects import (
    effects,
    meets,
    movable,
    readers,
    throws,
    used,
    waiting,
)
from ouroboros.passes.clike.effects import stepped as steps
from ouroboros.passes.clike.expressions import (
    bits,
    drop,
    expression,
    number,
    reads,
    same,
    tree,
    variable,
)
from ouroboros.passes.clike.operators import compound, stepped
from ouroboros.passes.clike.statements import assignment, work_of


def set_inside(before: list[Operation], test: Region) -> None:
    """Take the one or two statements right before a test into it, where they set what it
    asks for."""
    if len(before) == 1:
        kept(before[0], test)
    elif len(before) == 2:
        carried(*before, test)


def taken_in(
    setting: Operation, test: Region
) -> tuple[clike.Store, clike.ReadOp] | tuple[None, None]:
    """What `x = e;` or `x++;` does, and where the test after it reads the `x` it can set."""
    made = expression(setting.value) if isinstance(setting, clike.ExprOp) else None
    if not isinstance(made, clike.Store):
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
        if effects(beside) or throws(ops[: ops.index(read)]):
            continue
        if steps(work) & used(beside):  # `x = a++` sets `a` as well
            continue
        if not any(meets(op, x, effects(work)) for op in beside if op not in waits):
            return cast(clike.ReadOp, read)
    return None


def holds(place: SSAValue, other: SSAValue) -> bool:
    """Whether a place can hold whatever `other` does: it is of the same type, or both hold
    whole numbers and it is as wide."""
    return clike.bare(clike.held(place)) == clike.bare(clike.held(other)) or 0 < bits(
        other
    ) <= bits(place)


def set_at(made: clike.Store, read: clike.ReadOp) -> None:
    """Have what a statement sets set where an expression has `read`, for the value it
    gives."""
    statement = made.parent_op()
    assert statement is not None
    written_at([*work_of(made), made], made.result, read)
    Rewriter.erase_op(statement)


def asked_itself(setting: Operation, test: Region) -> None:
    """Take `x = e;` into the test after it as `e`, where nothing but that reads `x`."""
    made, read = taken_in(setting, test)
    if not isinstance(made, clike.AssignOp) or made.op.data or read is None:
        return
    if isinstance(made.place.owner, clike.LocalOp) and len(list(made.place.uses)) == 2:
        written_at(work_of(made), made.value, read)
        Rewriter.erase_op(setting)
