"""Jumps past tests that would fail anyway, taken away.

After `if (x == 1) { ... }` a compiler knows how `if (x == 2)` turns out for whoever comes from
inside the first, and has it jump past that. Written back, `if (x == 1) { if (t) goto L; s; }
if (x == 2) { r; } L:` is `if (x == 1) { if (!t) { s; } } if (x == 2) { r; }`.
"""

from __future__ import annotations

from collections.abc import Iterator
from itertools import dropwhile, takewhile

from xdsl.ir import Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import effects
from ouroboros.passes.clike.expressions import bits, number, same, tree, turned_test, variable
from ouroboros.passes.clike.statements import assignment, work_of


def onward(statement: Operation) -> Iterator[Operation]:
    """The statements that come after one, in its block and, where that is an arm of an `if`,
    after that `if`."""
    while True:
        while (following := statement.next_op) is not None:
            yield following
            statement = following
        block = statement.parent_block()
        holder = None if block is None else block.parent_op()
        if not isinstance(holder, clike.IfOp):
            return
        statement = holder


def asked(test: SSAValue) -> Iterator[SSAValue]:
    """The tests that all have to hold for one to, in the order they are made."""
    op = test.owner
    if isinstance(op, clike.BinaryOp) and op.op.data == "&&":
        yield from asked(op.lhs)
        yield from asked(op.rhs)
    else:
        yield test


def compared(test: SSAValue, symbol: str) -> tuple[SSAValue, int] | None:
    """The whole number a test compares with a constant one by `symbol`, and that."""
    op = test.owner
    if not isinstance(op, clike.BinaryOp) or op.op.data != symbol or not bits(op.lhs):
        return None
    given = number(op.rhs)
    return None if given is None else (op.lhs, given % (1 << bits(op.lhs)))


def fails(branch: Operation, known: list[tuple[SSAValue, int]]) -> bool:
    """Whether a statement is an `if` with no `else` that does nothing where these values are
    those numbers, as the first it asks is whether one of them is another."""
    if not isinstance(branch, clike.IfOp) or branch.otherwise.block.first_op is not None:
        return False
    test = clike.expression_of(branch.cond)
    first = None if test is None else compared(next(asked(test)), "==")
    return first is not None and any(
        same(value, first[0]) and is_now != first[1] for value, is_now in known
    )


def holding_still(branch: clike.IfOp, inner: clike.IfOp) -> list[tuple[SSAValue, int]]:
    """What is known of values where `inner`, a statement `branch` leads to, has asked its
    test: what the test of `branch` says, but for what may be set in between."""
    test = clike.expression_of(branch.cond)
    before = list(takewhile(lambda op: op is not inner, branch.then.block.ops))
    assigns = [assign for op in before if (assign := assignment(op)) is not None]
    work = [op for assign in assigns for op in work_of(assign)]
    if test is None or len(assigns) != len(before) or effects([*work, *inner.cond.block.ops]):
        return []
    changed = [assign.place for assign in assigns]
    if effects(branch.cond.block.ops) or not all(variable(place) for place in changed):
        return []
    known = [found for each in asked(test) if (found := compared(each, "==")) is not None]
    return [
        (value, is_now)
        for value, is_now in known
        if not any(isinstance(op, clike.ReadOp) and op.place in changed for op in tree(value))
    ]


def lands(
    leap: clike.GotoOp, branch: clike.IfOp, known: list[tuple[SSAValue, int]]
) -> clike.LabelOp | None:
    """The label of a jump out of `branch`, where all it jumps past does nothing."""
    for op in onward(branch):
        if isinstance(op, clike.LabelOp) and op.label == leap.label:
            return op
        if not isinstance(op, clike.LabelOp) and not fails(op, known):
            return None
    return None


def leapt(inner: clike.IfOp) -> bool:
    """`if (x == 1) { if (t) goto L; s; } if (x == 2) { r; } L:` without the jump."""
    leap, block, branch = clike.lone(inner.then.block), inner.parent_block(), inner.parent_op()
    if (
        not isinstance(leap, clike.GotoOp)
        or leap.value.blocks
        or not isinstance(branch, clike.IfOp)
    ):
        return False
    assert block is not None
    rest = list(dropwhile(lambda op: op is not inner, block.ops))[1:]
    if block is not branch.then.block or inner.otherwise.block.first_op is not None or not rest:
        return False
    # What follows stands one deeper then, which is worth it for plain statements alone.
    if not all(isinstance(op, clike.ExprOp) for op in rest):
        return False
    label = lands(leap, branch, holding_still(branch, inner))
    if label is None:
        return False
    turned_test(inner).move_blocks(inner.cond)
    Rewriter.erase_op(leap)
    for op in rest:
        op.detach()
    inner.then.block.add_ops(rest)
    whole = inner.get_toplevel_object()
    assert isinstance(whole, Operation)
    if not any(isinstance(op, clike.GotoOp) and op.label == label.label for op in whole.walk()):
        Rewriter.erase_op(label)
    return True
