"""A `swap` of two places: a value kept in a variable while one place takes the other's, and then
given to that.
"""

from __future__ import annotations

from xdsl.ir import Block, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.effects import effects
from ouroboros.passes.clike.expressions import placed, replaced, same, tree, variable
from ouroboros.passes.clike.statements import assignment, work_of


def passed(statement: Operation | None, kept: SSAValue, place: list[Operation]) -> bool:
    """Whether `statement` may come before a swap in place of after where `kept` is set
    to what the place holds that `place` works out: it only sets another variable, which
    `place` does not read, from what has no effect."""
    assign = assignment(statement)
    if assign is None or not variable(assign.place) or assign.place is kept:
        return False
    if effects(work_of(assign)):
        return False
    return not any(isinstance(op, clike.ReadOp) and op.place is assign.place for op in place)


def fixed(place: SSAValue) -> bool:
    """Whether a place's address reads no memory, so no store can move it."""
    return not any(isinstance(op, clike.ReadOp) and not variable(op.place) for op in tree(place))


def kept_of(first: Operation) -> tuple[SSAValue, clike.ReadOp] | None:
    """For `t = a;`, `t` and the read of `a`: `t` a variable of the function read once
    more, and `a` a place whose address reads no memory."""
    keep = assignment(first)
    if keep is None or not variable(keep.place) or not isinstance(keep.place.owner, clike.LocalOp):
        return None
    read = keep.value.owner
    if not isinstance(read, clike.ReadOp) or keep.place.uses.get_length() != 2:
        return None
    return (keep.place, read) if fixed(read.place) else None


def past(first: Operation, kept: SSAValue, place: list[Operation]) -> Operation | None:
    """The first statement after `first` that may not come before the swap."""
    statement = first.next_op
    while passed(statement, kept, place):
        assert statement is not None
        statement = statement.next_op
    return statement


def swap_of(first: Operation) -> tuple[clike.AssignOp, clike.ExprOp] | None:
    """For `t = a; a = b; b = t;`, the second's assignment and the third, past statements
    between the first two that may come before the swap; `t` read nowhere else, and `a`
    and `b` places whose addresses read no memory."""
    found = kept_of(first)
    if found is None:
        return None
    kept, read = found
    statement = past(first, kept, tree(read.place))
    second = assignment(statement)
    third = None if statement is None else statement.next_op
    back = assignment(third)
    if second is None or back is None or not isinstance(third, clike.ExprOp):
        return None
    taken, given = second.value.owner, back.value.owner
    if not isinstance(taken, clike.ReadOp) or not isinstance(given, clike.ReadOp):
        return None
    if given.place is not kept or not fixed(taken.place):
        return None
    if not same(second.place, read.place) or not same(back.place, taken.place):
        return None
    if clike.held(read.place) == clike.held(kept) == clike.held(taken.place):
        return second, third
    return None


def swapped(first: Operation) -> None:
    """`t = a; a = b; b = t;` as `swap(a, b);`, `t` taken away."""
    found = swap_of(first)
    if found is None:
        return
    second, third = found
    taken = second.value.owner
    assert isinstance(taken, clike.ReadOp)
    made = cs.SwapOp(operands=[second.place, taken.place], result_types=[clike.VoidType()])
    placed(made, second)
    replaced(second, made.result, [second.value])
    keep = assignment(first)
    assert keep is not None
    local = keep.place.owner
    assert isinstance(local, clike.LocalOp)
    Rewriter.erase_op(first)
    Rewriter.erase_op(third)
    Rewriter.erase_op(local)


def swaps(block: Block) -> None:
    """Every swap among a block's statements."""
    for statement in list(block.ops):
        if statement.parent_block() is block:
            swapped(statement)
