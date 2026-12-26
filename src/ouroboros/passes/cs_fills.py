"""Loops that set every element of an array to one value, written as `memset`.

`for (i = 0; i < n; i++) p[i] = 0;` is `memset(p, 0, n * sizeof *p)`, whatever the size of
an element, and so it is for any value where an element is one byte. A processor's own
instruction to fill memory, as x86's `rep stosq`, is such a loop by the time it is C.
"""

from __future__ import annotations

from typing import NamedTuple

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Block, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import c
from ouroboros.passes.c_build import TreeBuilder
from ouroboros.passes.c_eval import fit
from ouroboros.passes.c_idioms import bits, expression, number, reads, tree, variable
from ouroboros.passes.c_loops import always_works, sets
from ouroboros.passes.c_pointers import INT
from ouroboros.passes.c_variables import assignment, uncast
from ouroboros.passes.cs_loops import copy_of, positive, times


class Fill(NamedTuple):
    """What a loop that sets each element of an array does."""

    # Where the array starts, what each of its elements is set to, how many there are, and
    # how many bytes one takes.
    start: SSAValue
    value: SSAValue
    count: SSAValue
    size: int


def numbers_read(function: c.FuncOp) -> None:
    """Read the number a variable is given once and for all where the variable is read: how
    often a loop goes round, whose count nothing steps once the loop has an index."""
    for local in [op for op in function.walk() if isinstance(op, c.LocalOp)]:
        users = [use.operation for use in local.result.uses]
        sets = [op for op in users if not isinstance(op, c.ReadOp)]
        given = given_once(sets[0]) if len(sets) == 1 else None
        if given is None or given.result.type != c.held(local.result):
            continue
        for read in [op for op in users if isinstance(op, c.ReadOp)]:
            reader = next(iter(read.result.uses)).operation
            Rewriter.replace_op(read, given.clone())
            multiplied(reader)
        statement = sets[0].parent_op()
        assert statement is not None
        Rewriter.erase_op(statement)
        Rewriter.erase_op(local)


def given_once(op: Operation) -> c.ConstOp | None:
    """The number a statement gives a variable, and does nothing else."""
    assign = assignment(op.parent_op())
    if assign is not op or not isinstance(assign, c.AssignOp) or assign.op.data:
        return None
    given = assign.value.owner
    return given if isinstance(given, c.ConstOp) else None


def multiplied(op: Operation) -> None:
    """Work out a product of two numbers."""
    if isinstance(op, c.BinaryOp) and op.op.data == "*":
        sides = number(op.lhs), number(op.rhs)
        kind = c.bare(op.result.type)
        if sides[0] is not None and sides[1] is not None and isinstance(kind, c.IntType):
            whole = fit(sides[0] * sides[1], (kind.bits.data, bool(kind.signed.data), 0))
            value = {"value": IntAttr(whole)}
            Rewriter.replace_op(op, c.ConstOp(properties=value, result_types=[op.result.type]))


def counts_up(loop: c.ForOp) -> tuple[SSAValue, SSAValue] | None:
    """The `i` and the `n` of `for (i = 0; i < n; i++)`, where no loop uses that `i` later and
    `n` is not below 0."""
    if not all(part.blocks for part in (loop.init, loop.cond, loop.step)):
        return None
    begin, test, step = (expression(part) for part in (loop.init, loop.cond, loop.step))
    if not isinstance(begin, c.AssignOp) or not isinstance(step, c.StepOp):
        return None
    if begin.op.data or number(begin.value) != 0:
        return None
    index = step.place
    if begin.place is not index or step.op.data != "+" or not isinstance(test, c.BinaryOp):
        return None
    if test.op.data != "<" or not reads(test.lhs, index):
        return None
    if any(not loop.is_ancestor(use.operation) for use in index.uses):
        return None
    kind = c.bare(test.rhs.type)
    whole = isinstance(kind, c.IntType) and (number(test.rhs) is not None or not kind.signed.data)
    return (index, test.rhs) if whole else None


def element_of(place: SSAValue, index: SSAValue, size: int) -> SSAValue | None:
    """Where the array starts of which `place` is the element `index` counts to."""
    owner = place.owner
    if isinstance(owner, c.SubscriptOp):
        return owner.base if reads(owner.index, index) else None
    if not isinstance(owner, c.DerefOp):
        return None
    address = uncast(owner.pointer)
    total = address.owner
    if not isinstance(total, c.BinaryOp) or total.op.data != "+" or bits(address) != 64:
        return None
    for start, rest in ((total.lhs, total.rhs), (total.rhs, total.lhs)):
        counted = times(rest, size)
        if counted is not None and reads(positive(counted), index):
            return start
    return None


def fixed(value: SSAValue, loop: c.ForOp) -> bool:
    """Whether a value is the same on every turn of a loop, and can be worked out before it."""
    ops = tree(value)
    return always_works(ops) and all(
        not isinstance(op, c.ReadOp)
        or isinstance(c.held(op.place), c.ArrayType)
        or (variable(op.place) and not sets(op.place, loop))
        for op in ops
    )


def fill_of(loop: c.ForOp) -> Fill | None:
    """What a loop does, where that is to set each element of an array to one value."""
    counted = counts_up(loop)
    assign = assignment(c.lone(loop.body.block))
    if counted is None or assign is None:
        return None
    index, count = counted
    kind = c.bare(c.held(assign.place))
    width = kind.bits.data if isinstance(kind, c.IntType) else 0
    if not width or width % 8 or (number(assign.value) != 0 and width != 8):
        return None
    start = element_of(assign.place, index, width // 8)
    if start is None or not all(fixed(value, loop) for value in (start, assign.value, count)):
        return None
    return Fill(start, assign.value, count, width // 8)


def filled(loop: c.ForOp) -> Block | None:
    """Write a loop that sets each element of an array as a `memset`; gives the block it is
    in."""
    found = fill_of(loop)
    if found is None:
        return None
    block, made = loop.parent_block(), TreeBuilder()
    much = number(found.count)

    def copied(value: SSAValue) -> SSAValue:
        ops: list = []
        again = copy_of(value, ops)
        made.expressions.add_ops(ops)
        return again

    def called() -> SSAValue:
        start = copied(uncast(found.start))
        if not isinstance(c.bare(start.type), c.PointerType):
            start = made.cast(c.PointerType(c.VoidType()), start)
        what = number(found.value)
        value = made.cast(INT, copied(found.value)) if what is None else made.const(what, 32, True)
        if much is not None:
            size = made.const(much * found.size, 64)
        else:
            size = made.cast(c.IntType.of(64), copied(found.count))
            if found.size > 1:
                size = made.binary("*", size, made.const(found.size, 64), size.type)
        properties = {"callee": StringAttr("memset")}
        operands, kinds = [[start, value, size]], [c.PointerType(c.VoidType())]
        return made.add(c.CallOp(operands=operands, properties=properties, result_types=kinds))

    index = expression(loop.step)
    assert block is not None and isinstance(index, c.StepOp)
    place = index.place
    Rewriter.replace_op(loop, c.ExprOp(regions=[made.expressed(called)]))
    if not place.uses and isinstance(place.owner, c.LocalOp):
        Rewriter.erase_op(place.owner)
    return block
