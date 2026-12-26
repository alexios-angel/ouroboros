"""A pointer with whole numbers added to it, as an index: `*(p + a - 1)` as `p[a - 1]`."""

from __future__ import annotations

from xdsl.ir import Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.build import binary, put
from ouroboros.passes.clike.expressions import bits, drop, number


def flattened(op: clike.DerefOp | clike.SubscriptOp) -> None:
    """`*(p + a - 1)` as `p[a - 1]` and `(p + a)[k]` as `p[a + k]`: what is added to a
    pointer written as its index, the numbers last."""
    pointer = op.pointer if isinstance(op, clike.DerefOp) else op.base
    base, terms = summed(pointer)
    if isinstance(op, clike.SubscriptOp):
        terms.append(("+", op.index))
    ops: list[Operation] = []
    index = None if base is pointer else index_of(terms, ops)
    if index is None:
        return
    put(ops, op)
    old = list(op.operands)
    Rewriter.replace_op(
        op, clike.SubscriptOp(operands=[base, index], result_types=[op.result.type])
    )
    for value in old:
        drop(value)


def summed(value: SSAValue) -> tuple[SSAValue, list[tuple[str, SSAValue]]]:
    """The pointer of `p + a - b` and what is added to it and taken from it, in order."""
    terms: list[tuple[str, SSAValue]] = []
    while (
        isinstance(sum_ := value.owner, clike.BinaryOp)
        and sum_.op.data in ("+", "-")
        and isinstance(clike.bare(sum_.lhs.type), clike.PointerType)
        and isinstance(clike.bare(sum_.rhs.type), clike.IntType)
    ):
        terms.insert(0, (sum_.op.data, sum_.rhs))
        value = sum_.lhs
    return value, terms


def index_of(terms: list[tuple[str, SSAValue]], into: list[Operation]) -> SSAValue | None:
    """The index `a - b + 3` of what `+ a`, `+ 1`, `- b`, `+ 2` add to a pointer: what is
    not a number in its order, then the sum of the numbers. None where the first that is
    not a number is taken away, or there is none, or where two are added up in a type
    narrower than a pointer, which wraps where the pointer does not."""
    rest = [(symbol, term) for symbol, term in terms if number(term) is None]
    if not rest or rest[0][0] != "+":
        return None
    if len(terms) > 1 and any(bits(term) < 64 for _, term in rest):
        return None
    numbers = [
        (n if symbol == "+" else -n) for symbol, term in terms if (n := number(term)) is not None
    ]
    value = rest[0][1]
    for symbol, term in rest[1:]:
        value = binary(symbol, value, term, into)
    if total := sum(numbers):
        value = binary("+" if total > 0 else "-", value, abs(total), into)
    return value
