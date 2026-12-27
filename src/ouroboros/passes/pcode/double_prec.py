"""Puts back arithmetic that was split over two registers.

A machine adds two numbers twice its word size in halves: the low halves
first, then the high halves plus the carry out of the low ones. Read half by
half that is three operations and a flag. The rules of the `double_prec`
group write the high half as what it is, the top of one wide addition or
subtraction, and join two halves of the same wide value back into it. A
product twice the word size comes in two halves as well.
"""

from __future__ import annotations

from collections.abc import Sequence

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import Compute, constant, size_of
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode.rebuild import laid_out
from ouroboros.passes.pcode.rules import Builder, any_fits, match, rule
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY
from ouroboros.passes.pcode.simplify import held_fits, repeated_by_twin, simplify, simplify_held

GROUP = "double_prec"
# The widest value put back together, in bytes.
WIDEST = 16


def _flag(value: SSAValue, name: str) -> Sequence[SSAValue] | None:
    """The two numbers whose carry or borrow `value` is, seen through a widening."""
    widened = match(value, "INT_ZEXT")
    return match(widened[0] if widened is not None else value, name)


def _wide(b: Builder, name: str, high: Sequence[SSAValue], low: Sequence[SSAValue]) -> SSAValue:
    """The top half of `name` done on the two numbers whose halves are given."""
    half = b.size
    left = b.op("PIECE", high[0], low[0], size=2 * half)
    right = b.op("PIECE", high[1], low[1], size=2 * half)
    whole = b.op(name, left, right, size=2 * half)
    return b.op("SUBPIECE", whole, b.const(half, 4))


@rule(GROUP, "INT_ADD")
def high_half_of_a_sum(op: Compute, b: Builder) -> SSAValue | None:
    """(c + d) + carry(a, b) is the top of (c:a) + (d:b)."""
    if 2 * b.size > WIDEST:
        return None
    for halves, carry in (op.inputs, reversed(op.inputs)):
        low = _flag(carry, "INT_CARRY")
        high = match(halves, "INT_ADD")
        if low is None or high is None or size_of(low[0]) != b.size:
            continue
        return _wide(b, "INT_ADD", high, low)
    return None


@rule(GROUP, "INT_SUB")
def high_half_of_a_difference(op: Compute, b: Builder) -> SSAValue | None:
    """(c - d) - (a < b) is the top of (c:a) - (d:b)."""
    if 2 * b.size > WIDEST:
        return None
    low = _flag(op.inputs[1], "INT_LESS")
    high = match(op.inputs[0], "INT_SUB")
    if low is None or high is None or size_of(low[0]) != b.size:
        return None
    return _wide(b, "INT_SUB", high, low)


def has_low_half(wide: SSAValue, half: SSAValue) -> bool:
    """Whether the low half of a wide number is `half`: the number is joined of halves, or
    is a narrow one widened, or both are constants."""
    known = constant(wide)
    if known is not None:
        return constant(half) == known & ((1 << 8 * size_of(half)) - 1)
    parts = match(wide, "PIECE") or match(wide, "INT_ZEXT") or match(wide, "INT_SEXT")
    return parts is not None and parts[-1] is half


@rule(GROUP, "PIECE")
def halves_of_one_value(op: Compute, b: Builder) -> SSAValue | None:
    """Joining the top of a wide sum to the sum of the low halves gives the wide sum. So it
    is with a difference and a product: no low half depends on a high one."""
    top = match(op.inputs[0], "SUBPIECE")
    if top is None or constant(top[1]) != size_of(op.inputs[1]) or size_of(top[0]) != b.size:
        return None
    for name in ("INT_ADD", "INT_SUB", "INT_MULT"):
        whole, low = match(top[0], name), match(op.inputs[1], name)
        if whole is None or low is None:
            continue
        if all(has_low_half(side, half) for side, half in zip(whole, low, strict=True)):
            return top[0]
    return None


def _held(context: FunctionContext) -> bool:
    """`DoublePrecision.apply`, of a function the compiled twins hold.

    False when they leave it to the Python, which then does all of it.
    """
    if SIMPLIFY in context.found_at_rest:
        fits = held_fits(context.held, (GROUP,))
        if fits is None:
            return False
        if not fits:
            return True
    simplified = simplify_held(context.held, (SIMPLIFY, GROUP))
    if simplified is None:
        return False
    context.held = simplified[1]
    return True


@register_pass
class DoublePrecision:
    name = "double_prec"
    # A function the compiled twins hold is asked and simplified where it is.
    takes_held = True

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if context.held is not None and _held(context):
            return
        region = laid_out(module, context)
        if SIMPLIFY in context.found_at_rest and not any_fits(region, (GROUP,)):
            # The simplifying rules have nothing left to say, and neither have these:
            # running them all once more would find the function as it is.
            return
        simplify(region, (SIMPLIFY, GROUP))


repeated_by_twin(GROUP, 3)
