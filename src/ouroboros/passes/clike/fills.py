"""Loops that set every element of an array to one value, written as `memset`, and those that
copy one array to another, written as `memcpy`.

`for (i = 0; i < n; i++) p[i] = 0;` is `memset(p, 0, n * sizeof *p)`, whatever the size of
an element, and so it is for any value where an element is one byte. A processor's own
instruction to fill memory, as x86's `rep stosq`, is such a loop by the time it is C.

`for (i = 0; i < n; i++) p[i] = q[i];` is `memcpy(p, q, n * sizeof *p)` where `p` and `q` are
into two different arrays, and so is what `rep movsq` does.
"""

from __future__ import annotations

from collections.abc import Set
from typing import NamedTuple

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Block, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.build import TreeBuilder
from ouroboros.passes.clike.counted import copy_of, positive, times
from ouroboros.passes.clike.expressions import (
    bits,
    expression,
    number,
    reads,
    tree,
    uncast,
    variable,
)
from ouroboros.passes.clike.loops import always_works, sets
from ouroboros.passes.clike.numbers import fit
from ouroboros.passes.clike.pointers import INT
from ouroboros.passes.clike.statements import assignment


class Fill(NamedTuple):
    """What a loop that sets each element of an array does."""

    # The function that does the same, where the array starts, what each of its elements is
    # set to or where the array starts that is copied to it, how many there are, and how many
    # bytes one takes.
    callee: str
    start: SSAValue
    value: SSAValue
    count: SSAValue
    size: int


def counts_up(loop: clike.ForOp) -> tuple[SSAValue, SSAValue] | None:
    """The `i` and the `n` of `for (i = 0; i < n; i++)`, where no loop uses that `i` later and
    `n` is not below 0."""
    if not all(part.blocks for part in (loop.init, loop.cond, loop.step)):
        return None
    begin, test, step = (expression(part) for part in (loop.init, loop.cond, loop.step))
    if not isinstance(begin, clike.AssignOp) or not isinstance(step, clike.StepOp):
        return None
    if begin.op.data or number(begin.value) != 0:
        return None
    index = step.place
    if begin.place is not index or step.op.data != "+" or not isinstance(test, clike.BinaryOp):
        return None
    if test.op.data != "<" or not reads(test.lhs, index):
        return None
    if any(not loop.is_ancestor(use.operation) for use in index.uses):
        return None
    kind = clike.bare(test.rhs.type)
    whole = isinstance(kind, clike.IntType) and (
        number(test.rhs) is not None or not kind.signed.data
    )
    return (index, test.rhs) if whole else None


def element_of(place: SSAValue, index: SSAValue, size: int) -> SSAValue | None:
    """Where the array starts of which `place` is the element `index` counts to."""
    owner = place.owner
    if isinstance(owner, clike.SubscriptOp):
        return owner.base if reads(owner.index, index) else None
    if not isinstance(owner, clike.DerefOp):
        return None
    address = uncast(owner.pointer)
    total = address.owner
    if not isinstance(total, clike.BinaryOp) or total.op.data != "+" or bits(address) != 64:
        return None
    for start, rest in ((total.lhs, total.rhs), (total.rhs, total.lhs)):
        counted = times(rest, size)
        if counted is not None and reads(positive(counted), index):
            return start
    return None


def fixed(value: SSAValue, loop: clike.ForOp) -> bool:
    """Whether a value is the same on every turn of a loop, and can be worked out before it."""
    ops = tree(value)
    return always_works(ops) and all(
        not isinstance(op, clike.ReadOp)
        or isinstance(clike.held(op.place), clike.ArrayType)
        or (variable(op.place) and not sets(op.place, loop))
        for op in ops
    )


def numbers_read(function: clike.FuncOp) -> None:
    """Read the number a variable is given once and for all where the variable is read: how
    often a loop goes round, whose count nothing steps once the loop has an index."""
    for local in [op for op in function.walk() if isinstance(op, clike.LocalOp)]:
        users = [use.operation for use in local.result.uses]
        sets = [op for op in users if not isinstance(op, clike.ReadOp)]
        given = given_once(sets[0]) if len(sets) == 1 else None
        if given is None or given.result.type != clike.held(local.result):
            continue
        for read in [op for op in users if isinstance(op, clike.ReadOp)]:
            reader = next(iter(read.result.uses)).operation
            Rewriter.replace_op(read, given.clone())
            multiplied(reader)
        statement = sets[0].parent_op()
        assert statement is not None
        Rewriter.erase_op(statement)
        Rewriter.erase_op(local)


def given_once(op: Operation) -> clike.ConstOp | None:
    """The number a statement gives a variable, and does nothing else."""
    assign = assignment(op.parent_op())
    if assign is not op or not isinstance(assign, clike.AssignOp) or assign.op.data:
        return None
    given = assign.value.owner
    return given if isinstance(given, clike.ConstOp) else None


def multiplied(op: Operation) -> None:
    """Work out a product of two numbers."""
    if isinstance(op, clike.BinaryOp) and op.op.data == "*":
        sides = number(op.lhs), number(op.rhs)
        kind = clike.bare(op.result.type)
        if sides[0] is not None and sides[1] is not None and isinstance(kind, clike.IntType):
            whole = fit(sides[0] * sides[1], (kind.bits.data, bool(kind.signed.data), 0))
            value = {"value": IntAttr(whole)}
            Rewriter.replace_op(op, clike.ConstOp(properties=value, result_types=[op.result.type]))


def homes(address: SSAValue, seen: Set[SSAValue] = frozenset()) -> set[SSAValue | str | None]:
    """The arrays an address may be into: a local one, the name of one of the program, or None
    for what is not known. A pointer stays in the array it was made in, unless the distance
    between two is added to it."""
    owner = uncast(address).owner
    if isinstance(owner, clike.BinaryOp) and owner.op.data in ("+", "-"):
        found, others = homes(owner.lhs, seen), homes(owner.rhs, seen)
        if others == {None}:
            return found
        return others if found == {None} and owner.op.data == "+" else found | others
    if not isinstance(owner, clike.ReadOp):
        return {None}
    place = owner.place
    if isinstance(clike.held(place), clike.ArrayType):
        named = place.owner
        return {named.text.data if isinstance(named, clike.NameOp) else place}
    if not variable(place) or isinstance(place.owner, clike.ParamOp) or place in seen:
        return {None}
    sets = [op for use in place.uses if isinstance(op := use.operation, clike.AssignOp)]
    began = [
        op.value
        for op in sets
        if not op.op.data and not any(reads(one, place) for one in read_in(op.value))
    ]
    return {home for value in began for home in homes(value, {*seen, place})} or {None}


def read_in(value: SSAValue) -> list[SSAValue]:
    """What an expression reads."""
    return [op.result for op in tree(value) if isinstance(op, clike.ReadOp)]


def apart(a: SSAValue, b: SSAValue) -> bool:
    """Whether two addresses are into different arrays."""
    found, others = homes(a), homes(b)
    return None not in found | others and not found & others


def fill_of(loop: clike.ForOp) -> Fill | None:
    """What a loop does, where that is to set each element of an array to one value, or to
    copy it from another array."""
    counted = counts_up(loop)
    assign = assignment(clike.lone(loop.body.block))
    if counted is None or assign is None:
        return None
    index, count = counted
    kind = clike.bare(clike.held(assign.place))
    width = kind.bits.data if isinstance(kind, clike.IntType) else 0
    if not width or width % 8:
        return None
    start = element_of(assign.place, index, width // 8)
    if start is None:
        return None
    copied = copied_from(assign.value, index, start)
    if copied is None and number(assign.value) != 0 and width != 8:
        return None
    value = assign.value if copied is None else copied
    if not all(fixed(each, loop) for each in (start, value, count)):
        return None
    return Fill("memset" if copied is None else "memcpy", start, value, count, width // 8)


def copied_from(value: SSAValue, index: SSAValue, start: SSAValue) -> SSAValue | None:
    """Where the array starts of which `value` is the element `index` counts to, where that is
    another array than the one at `start`."""
    read = value.owner
    found = (
        element_of(read.place, index, bits(value) // 8) if isinstance(read, clike.ReadOp) else None
    )
    return found if found is not None and apart(start, found) else None


def filled(loop: clike.ForOp) -> Block | None:
    """Write a loop that sets each element of an array as a `memset`, or as a `memcpy` where
    they are those of another; gives the block it is in."""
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

    def pointed(address: SSAValue) -> SSAValue:
        start = copied(uncast(address))
        if isinstance(clike.bare(start.type), clike.PointerType):
            return start
        return made.cast(clike.PointerType(clike.VoidType()), start)

    def set_to() -> SSAValue:
        if found.callee == "memcpy":
            return pointed(found.value)
        what = number(found.value)
        return made.cast(INT, copied(found.value)) if what is None else made.const(what, 32, True)

    def called() -> SSAValue:
        start, value = pointed(found.start), set_to()
        if much is not None:
            size = made.const(much * found.size, 64)
        else:
            size = made.cast(clike.IntType.of(64), copied(found.count))
            if found.size > 1:
                size = made.binary("*", size, made.const(found.size, 64), size.type)
        properties = {"callee": StringAttr(found.callee)}
        operands, kinds = [[start, value, size]], [clike.PointerType(clike.VoidType())]
        return made.add(clike.CallOp(operands=operands, properties=properties, result_types=kinds))

    index = expression(loop.step)
    assert block is not None and isinstance(index, clike.StepOp)
    place = index.place
    Rewriter.replace_op(loop, clike.ExprOp(regions=[made.expressed(called)]))
    if not place.uses and isinstance(place.owner, clike.LocalOp):
        Rewriter.erase_op(place.owner)
    return block
