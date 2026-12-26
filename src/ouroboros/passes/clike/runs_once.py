"""Whether a loop is known to run at least once: whether the code before it shows that a count
is above 0 as the loop starts.
"""

from __future__ import annotations

from xdsl.ir import Operation, SSAValue

from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import sets
from ouroboros.passes.clike.expressions import expression, number, reads, variable
from ouroboros.passes.clike.statements import assignment


def positive(value: SSAValue) -> SSAValue:
    """`value` without the casts around it that keep every number above 0."""
    while isinstance(cast := value.owner, clike.CastOp):
        kind, given = clike.bare(cast.result.type), clike.bare(cast.operand.type)
        if not isinstance(kind, clike.IntType) or not isinstance(given, clike.IntType):
            break
        if given.bits.data - given.signed.data > kind.bits.data - kind.signed.data:
            break
        value = cast.operand
    return value


def source(value: SSAValue) -> SSAValue:
    """The variable a count is read from, through casts that keep every number above 0,
    or the count itself."""
    read = positive(value).owner
    return read.place if isinstance(read, clike.ReadOp) else value


def entered(loop: Operation, count: SSAValue) -> bool:
    """Whether the code before `loop` shows `count` is at least 1 as the loop starts: the
    function is left where the variable it is read from is below 1, or the loop is in the
    branch taken where that variable is above 0. A variable set to another on the way is
    followed to that one."""
    place = source(count)
    statement = loop
    while variable(place):
        before = statement.prev_op
        if before is None:
            return within(statement, place)
        if left(before, place):
            return True
        made = assignment(before)
        if made is not None and made.place is place:
            place = source(made.value)
        elif isinstance(before, clike.LabelOp) or sets(place, before):
            return False
        statement = before
    return False


def left(statement: Operation, place: SSAValue) -> bool:
    """Whether a statement is `if (x <= 0) return ...;`, `if (x < 1)` or, for an unsigned
    `x`, `if (x == 0)`, for `place` the variable `x`."""
    return (
        isinstance(statement, clike.IfOp)
        and isinstance(clike.lone(statement.then.block), clike.ReturnOp)
        and statement.otherwise.block.first_op is None
        and tested(statement, place, {("<=", 0), ("<", 1), ("==", 0)})
    )


def within(first: Operation, place: SSAValue) -> bool:
    """Whether `first` begins the branch an `if (x > 0)`, `if (x >= 1)` or, for an unsigned
    `x`, `if (x != 0)` takes, for `place` the variable `x`."""
    branch = first.parent_op()
    return (
        isinstance(branch, clike.IfOp)
        and first.parent_region() is branch.then
        and tested(branch, place, {(">", 0), (">=", 1), ("!=", 0)})
    )


def tested(branch: clike.IfOp, place: SSAValue, tests: set[tuple[str, int | None]]) -> bool:
    """Whether a branch tests a variable by one of `tests` against a number of its own
    type: by `==` or `!=` only where the type is unsigned, as a signed number other than
    0 may still be below 1."""
    test = expression(branch.cond)
    kind = clike.bare(clike.held(place))
    if not isinstance(test, clike.BinaryOp) or not isinstance(kind, clike.IntType):
        return False
    equal = test.op.data in ("==", "!=")
    return (
        reads(test.lhs, place)
        and clike.bare(test.rhs.type) == kind
        and (test.op.data, number(test.rhs)) in tests
        and not (equal and kind.signed.data)
    )
