"""Loops that walk an array by pointers, or count down to 1, written as a `for` over an
index from 0.

A compiler makes the index of `for (i = 0; i < n; i++) ... p[i] ...` into what is
cheaper to step: a pointer that moves along the array, tested against where the array
ends, or a count of the times left, tested against 1. Each variable such a loop adds a
number to once a time round is worked out again from the index, `v + i * k`, and the
loop is written as the `for` it was: `for (i = 0; i < n; i++) total += strlen(p[i * 2 +
1]);`. A `do` runs once before it tests, so the loop is only written so where the code
before it shows `n` is at least 1, as a compiler's test before a loop it turned round
does. A `while` and a `for` may run no times at all, so there it is enough that `n` is
unsigned.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.build import binary, copy_of, declared, load, put
from ouroboros.passes.clike.expressions import bits, expression, number
from ouroboros.passes.clike.for_loops import as_for
from ouroboros.passes.clike.indexed import flattened
from ouroboros.passes.clike.last_steps import more
from ouroboros.passes.clike.numbers import fit
from ouroboros.passes.clike.runs_once import positive
from ouroboros.passes.clike.statements import assignment, setting, untouched
from ouroboros.passes.clike.walks import Walk, start, walk_of

# Names an index takes: the first one the function does not use. ponytail: a fourth loop
# in one function keeps its shape; loops that follow one another could share a name.
INDEXES = ("i", "j", "k")


def walks(function: clike.FuncOp) -> list[clike.ForOp]:
    """Each loop of the function that `walked` writes as a `for`, the outermost first, so
    that an outer loop's index takes the first name."""
    found = [walked(op, function) for op in list(function.walk())]
    return [loop for loop in found if loop is not None]


def walked(loop: Operation, function: clike.FuncOp) -> clike.ForOp | None:
    """`loop` written as `for (i = 0; i < n; i++)`, where `walk_of` finds what it does and
    the function leaves the index a name."""
    if isinstance(loop, clike.ForOp):
        return for_walked(loop, function)
    if not isinstance(loop, clike.WhileOp | clike.DoOp):
        return None
    walk = walk_of(loop)
    name = free(function)
    if walk is None or name is None:
        return None
    if not alike([read[1] for read in walk.reads], clike.held(walk.count)):
        return None
    bounds: list[Operation] = []
    n = bound(walk.count, bounds)
    index = declared(function, name, n.type)
    for found in walk.reads:
        stepped(*found, index)
    places = erased(walk.gone)
    made = for_of(index, bounds, n, loop.body)
    Rewriter.replace_op(loop, made)
    for place in places:
        if not place.uses and isinstance(place.owner, clike.LocalOp):
            Rewriter.erase_op(place.owner)
    settled(made, walk)
    return made


def for_walked(loop: clike.ForOp, function: clike.FuncOp) -> clike.ForOp | None:
    """`for (x = a; t; x++) { ... }` looked at by `walked` as `x = a; while (t) { ...; x++;
    }`, and left as it was where that is no walk, or a part of the `for` is left out."""
    if not all(part.blocks for part in (loop.init, loop.cond, loop.step)):
        return None
    start, step, cond, body = Region(), Region(), Region(), Region()
    loop.init.move_blocks(start)
    loop.step.move_blocks(step)
    loop.cond.move_blocks(cond)
    loop.body.move_blocks(body)
    first, last = clike.ExprOp(regions=[start]), clike.ExprOp(regions=[step])
    body.block.add_op(last)
    put([first], loop)
    opened = clike.WhileOp(regions=[cond, body])
    Rewriter.replace_op(loop, opened)
    made = walked(opened, function)
    if made is None:
        as_for(first, opened, last)
    return made


def alike(read: Sequence[SSAValue], kind: Attribute) -> bool:
    """Whether each whole number of `read`, variables the loop steps and reads, is of the
    index's type `kind`, so that what the index works out for it is worked out as the loop
    worked it out."""
    held = [clike.bare(clike.held(v)) for v in read]
    return all(not isinstance(t, clike.IntType) or t == clike.bare(kind) for t in held)


def settled(loop: clike.ForOp, walk: Walk) -> None:
    """Right after the loop, each variable it stepped that is read later given the value
    its steps left it; each read of one written as the value it starts with, where `given`
    can; and what is added to a pointer in the loop written as its index."""
    # Each goes right after the loop, before those already there. What counted the turns down
    # goes first, to end up after all that read it.
    for v, by, less in sorted(walk.last, key=lambda one: one[0] is not walk.count):
        finished(loop, v, 0 if v is walk.count else by, less)
    for v in walk.stepped:
        given(v, loop)
        added_up(v, loop)
    for op in [op for op in loop.body.walk() if isinstance(op, clike.DerefOp | clike.SubscriptOp)]:
        flattened(op)


def added_up(v: SSAValue, loop: Operation) -> None:
    """`v = 3; v++;` after a loop as `v = 4;`."""
    first = loop.next_op
    while isinstance(first, clike.ExprOp) and untouched([first], v):
        first = first.next_op
    made, step = assignment(first), None
    if made is not None and first is not None and first.next_op is not None:
        step = setting(first.next_op)
    known, wide = None if made is None else number(made.value), bits(v)
    if made is None or known is None or step is None or not made.place is step.place is v:
        return
    by = more(step, None, wide) if wide and bits(made.value) == wide else None
    if by is not None:
        number_op = cast(clike.ConstOp, made.value.owner)
        number_op.properties["value"] = IntAttr((known + by) % (1 << wide))
        Rewriter.erase_op(cast(Operation, step.parent_op()))


# Writing the loop as a `for`


def free(function: clike.FuncOp) -> str | None:
    """The first of `INDEXES` that no text the function holds is, so that an index of
    that name hides no variable, global or function."""
    used = {
        attr.data
        for op in function.walk()
        for attr in op.properties.values()
        if isinstance(attr, StringAttr)
    }
    return next((name for name in INDEXES if name not in used), None)


def bound(count: SSAValue, into: list[Operation]) -> SSAValue:
    """What the index is tested against, of the type the index takes: a read of the
    variable that counts down, or a copy of the count without the casts that keep every
    number above 0, which the code before the loop shows it is, converted back to the type
    the loop's end is worked out in, so that no `i * k` overflows where that end does
    not."""
    if isinstance(count.type, clike.LValueType):
        return load(count, into)
    n = copy_of(positive(count), into)
    if n.type == count.type:
        return n
    widened = clike.CastOp(
        operands=[n], properties={"implicit": IntAttr(1)}, result_types=[count.type]
    )
    into.append(widened)
    return widened.result


def stepped(read: clike.ReadOp, v: SSAValue, ahead: int, by: int, index: SSAValue) -> None:
    """`read` made a read of `v` with the steps it has taken there added: as many as the
    index counts and `ahead` more, each adding `by`."""
    ops: list[Operation] = []
    taken = load(index, ops)
    if ahead:
        taken = binary("+", taken, ahead, ops)
    if abs(by) != 1:
        taken = binary("*", taken, abs(by), ops)
    value = binary("+" if by > 0 else "-", load(v, ops), taken, ops)
    put(ops, read)
    read.result.replace_all_uses_with(value)
    Rewriter.erase_op(read)


def erased(statements: Sequence[Operation]) -> list[SSAValue]:
    """The statements taken away; and the variables they set, for one only they set to
    go with them."""
    places = [made.place for statement in statements if (made := assignment(statement))]
    for statement in dict.fromkeys(statements):
        Rewriter.erase_op(statement)
    return list(dict.fromkeys(places))


def for_of(index: SSAValue, bounds: list[Operation], n: SSAValue, body: Region) -> clike.ForOp:
    """`for (i = 0; i < n; i++)` over the statements of `body`, with `bounds` what works
    out `n`."""
    kind = clike.held(index)
    zero = clike.ConstOp(properties={"value": IntAttr(0)}, result_types=[kind])
    plain = {"op": StringAttr("")}
    begin = clike.AssignOp(operands=[index, zero.result], properties=plain, result_types=[kind])
    read = clike.ReadOp(operands=[index], result_types=[kind])
    less = {"op": StringAttr("<")}
    test = clike.BinaryOp(operands=[read.result, n], properties=less, result_types=[clike.BOOL])
    up = {"op": StringAttr("+"), "post": IntAttr(1)}
    step = clike.StepOp(operands=[index], properties=up, result_types=[kind])
    regions = [
        Region(Block([zero, begin, clike.YieldOp(operands=[begin.result])])),
        Region(Block([read, *bounds, test, clike.YieldOp(operands=[test.result])])),
        Region(Block([step, clike.YieldOp(operands=[step.result])])),
        Region(),
    ]
    body.move_blocks(regions[3])
    return clike.ForOp(regions=regions)


def finished(loop: clike.ForOp, v: SSAValue, by: int, less: int) -> None:
    """`v += n * by;` right after the loop, for a variable it stepped that is read after
    it: `n - 1` times where its step comes after the test, which the last time round does
    not reach. The variable that counted the turns down, given with a `by` of 0, is set to
    the 0 or 1 it ends at."""
    test = expression(loop.cond)
    assert isinstance(test, clike.BinaryOp)
    ops: list[Operation] = []
    if by:
        n = copy_of(test.rhs, ops)
        if less:
            n = binary("-", n, less, ops)
        if abs(by) != 1:
            n = binary("*", n, abs(by), ops)
    else:
        ops.append(clike.ConstOp(properties={"value": IntAttr(less)}, result_types=[clike.held(v)]))
        n = ops[0].results[0]
    symbol = {"op": StringAttr("" if not by else "+" if by > 0 else "-")}
    add = clike.AssignOp(operands=[v, n], properties=symbol, result_types=[clike.held(v)])
    statement = clike.ExprOp(
        regions=[Region(Block([*ops, add, clike.YieldOp(operands=[add.result])]))]
    )
    block = loop.parent_block()
    assert block is not None
    block.insert_op_after(statement, loop)


def given(place: SSAValue, loop: clike.ForOp) -> None:
    """A local variable the loop no longer steps written as the value it starts with, and
    taken away, where it is set to that before the loop and is otherwise only read: once,
    or as a copy of another variable. A read before the set reads what C gives no meaning,
    and one after the loop would meet the step `finished` wrote there, which is no read."""
    began = start(loop, place)
    if (
        began is None
        or not isinstance(place.owner, clike.LocalOp)
        or began.value.type != clike.held(place)
    ):
        return
    found = [use.operation for use in place.uses if use.operation is not began]
    if not all(isinstance(op, clike.ReadOp) for op in found):
        return
    if len(found) > 1 and not isinstance(began.value.owner, clike.ReadOp):
        return
    for read in found:
        ops: list[Operation] = []
        value = copy_of(began.value, ops)
        put(ops, read)
        read.results[0].replace_all_uses_with(value)
        Rewriter.erase_op(read)
    statement = began.parent_op()
    assert statement is not None
    Rewriter.erase_op(statement)
    Rewriter.erase_op(place.owner)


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
