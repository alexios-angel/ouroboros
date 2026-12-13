"""Turns back what a compiler did to save time.

A compiler does not divide by a constant. It multiplies by a number close to
a power of two over the divisor, and keeps the top of the product:

    x / 5   is   (uint32_t)(((uint64_t)x * 0xcccccccd) >> 34)

The rules of the `idioms` group read such a value back as the division or
the remainder it is. A new rule is a function with the `rule` decorator, as
for the `mba` group.

The rules here cover one family, division and remainder by a constant, and
rest on one fact. Write the value as `floor(x * m / 2**s)`, take
`d = ceil(2**s / m)` and `e = m * d - 2**s`. Then for every `x` with
`x * e < 2**s` the value is `floor(x / d)`. So a rule never trusts a table of
magic numbers: it works the divisor out of the multiplier and the shift, and
answers only when that inequality holds for every `x` of the width.

The pass is not in the default list, because it changes the C of committed
goldens. Name it after `known_bits` in a pipeline file to use it.
"""

from __future__ import annotations

from dataclasses import dataclass

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import Compute, constant, size_of
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.rules import Builder, match, name_of, rule, same
from ouroboros.passes.simplify import GROUP as SIMPLIFY
from ouroboros.passes.simplify import simplify

GROUP = "idioms"


@dataclass(frozen=True, slots=True)
class Scaled:
    """A value read as `floor(x * multiplier / 2**shift)`.

    Only the low `live` bits of the value are known to be that number's; a
    shift that drags in bits from beyond the product takes some away.
    """

    x: SSAValue
    signed: bool
    multiplier: int
    shift: int
    live: int


def _signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value >> (bits - 1) else value


def _range(found: Scaled) -> tuple[int, int]:
    """The least and the greatest number a scaled value stands for."""
    bits = 8 * size_of(found.x)
    low, high = (
        (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if found.signed else (0, (1 << bits) - 1)
    )
    ends = ((low * found.multiplier) >> found.shift, (high * found.multiplier) >> found.shift)
    return min(ends), max(ends)


def _fits(found: Scaled, bits: int) -> bool:
    """Whether every number the value stands for fits in `bits`, read with its own sign."""
    low, high = _range(found)
    if found.signed:
        return -(1 << (bits - 1)) <= low and high < 1 << (bits - 1)
    return high < 1 << bits


def scaled(value: SSAValue) -> Scaled | None:
    """Read `value` as the top of a product of some `x` and a constant."""
    owner = value.owner
    if not isinstance(owner, Compute):
        return None
    name = name_of(value)
    bits = 8 * size_of(value)
    inputs = owner.inputs
    if name == "INT_MULT":
        for wide, number in ((inputs[0], inputs[1]), (inputs[1], inputs[0])):
            multiplier = constant(number)
            signed = match(wide, "INT_SEXT") is not None
            inner = match(wide, "INT_SEXT") or match(wide, "INT_ZEXT")
            if multiplier is None or inner is None:
                continue
            # A product is right in every bit it keeps, however wide it is.
            return Scaled(
                inner[0], signed, _signed(multiplier, bits) if signed else multiplier, 0, bits
            )
        return None
    if name == "SUBPIECE":
        inner = scaled(inputs[0])
        skipped = constant(inputs[1])
        if inner is None or skipped is None:
            return None
        live = min(inner.live - 8 * skipped, bits)
        return _keep(inner, inner.shift + 8 * skipped, live)
    if name in ("INT_RIGHT", "INT_SRIGHT"):
        inner = scaled(inputs[0])
        by = constant(inputs[1])
        if inner is None or by is None or by >= bits:
            return None
        # A shift of the value's own kind over a value that fills its width
        # exactly brings in nothing wrong from above.
        exact = inner.live == bits and inner.signed == (name == "INT_SRIGHT") and _fits(inner, bits)
        return _keep(inner, inner.shift + by, bits if exact else inner.live - by)
    if name == "INT_ADD":
        return _sum(inputs[0], inputs[1]) or _sum(inputs[1], inputs[0])
    return None


def _keep(inner: Scaled, shift: int, live: int) -> Scaled | None:
    if live <= 0:
        return None
    return Scaled(inner.x, inner.signed, inner.multiplier, shift, live)


def _sum(first: SSAValue, second: SSAValue) -> Scaled | None:
    """The two ways a multiplier one bit too wide for the register is spread over an addition."""
    top = scaled(second)
    if top is not None and not top.signed:
        # ((x - t) >> 1) + t is (x + t) / 2 without the carry, for t the top half of x * m.
        bits = 8 * size_of(top.x)
        halved = match(first, "INT_RIGHT")
        difference = match(halved[0], "INT_SUB") if halved is not None else None
        if (
            halved is not None
            and difference is not None
            and constant(halved[1]) == 1
            and difference[0] is top.x
            and difference[1] is second
            and top.shift == bits == top.live
            and top.multiplier < 1 << bits
        ):
            return Scaled(top.x, False, top.multiplier + (1 << bits), bits + 1, bits)
    top = scaled(first)
    if top is not None and top.signed and second is top.x:
        # The top half of x * (m - 2**bits), plus x, is the top half of x * m.
        bits = 8 * size_of(top.x)
        if top.shift == bits <= top.live:
            return Scaled(top.x, True, top.multiplier + (1 << bits), bits, bits)
    return None


def divisor(found: Scaled) -> int | None:
    """The constant a scaled value divides its `x` by, when it is a division for every `x`.

    For an unsigned `x` the value is the quotient itself. For a signed one it
    is one less than C's quotient for every negative `x`, and the caller adds
    that one back.
    """
    bits = 8 * size_of(found.x)
    if found.multiplier < 2:
        return None
    whole = 1 << found.shift
    d = -(-whole // found.multiplier)
    error = found.multiplier * d - whole
    # A power of two is a plain shift, and was never a multiplication.
    if d < 3 or d & (d - 1) == 0:
        return None
    if found.signed:
        fine = d < 1 << (bits - 1) and error > 0 and error << (bits - 1) <= whole
    else:
        fine = d < 1 << bits and error * ((1 << bits) - 1) < whole
    return d if fine else None


def _quotient(value: SSAValue) -> tuple[SSAValue, int] | None:
    """The `x` and the divisor of an unsigned value that is a scaled quotient in every bit."""
    found = scaled(value)
    if found is None or found.signed or size_of(found.x) > size_of(value):
        return None
    d = divisor(found) if found.live >= 8 * size_of(value) else None
    return None if d is None else (found.x, d)


@rule(GROUP, "SUBPIECE", "INT_RIGHT", "INT_ADD")
def unsigned_division(op: Compute, b: Builder) -> SSAValue | None:
    found = _quotient(op.result)
    if found is None:
        return None
    x, d = found
    size = size_of(x)
    quotient = b.op("INT_DIV", x, b.const(d, size), size=size)
    # A quotient kept wider than its `x` has nothing above it.
    return quotient if size == b.size else b.op("INT_ZEXT", quotient)


def sign_of(value: SSAValue, x: SSAValue) -> int:
    """How `value` holds the sign of `x` in its low bits.

    One when it is one for a negative `x` and zero otherwise, minus one when
    it is all ones for a negative `x` and zero otherwise, zero when it is
    neither.
    """
    piece = match(value, "SUBPIECE")
    if piece is not None:
        whole = constant(piece[1]) == 0 and size_of(value) >= size_of(x)
        return sign_of(piece[0], x) if whole else 0
    for name, kind in (("INT_RIGHT", 1), ("INT_SRIGHT", -1)):
        sides = match(value, name)
        if sides is None:
            continue
        source = sides[0]
        if constant(sides[1]) != 8 * size_of(source) - 1:
            return 0
        if source is x:
            return kind
        # A product by a positive number that fits has the sign of its `x`.
        product = scaled(source) if name_of(source) == "INT_MULT" else None
        if (
            product is not None
            and product.x is x
            and product.signed
            and product.multiplier > 0
            and _fits(product, 8 * size_of(source))
        ):
            return kind
    return 0


@rule(GROUP, "INT_SUB", "INT_ADD", "SUBPIECE")
def signed_division(op: Compute, b: Builder) -> SSAValue | None:
    """The quotient rounded down, plus one for a negative `x`, is C's division."""
    total = op.result
    if name_of(total) == "SUBPIECE":
        # The low part of a sum is the sum of the low parts.
        if constant(op.inputs[1]) != 0:
            return None
        total = op.inputs[0]
    name = name_of(total)
    owner = total.owner
    if name not in ("INT_ADD", "INT_SUB") or not isinstance(owner, Compute):
        return None
    first, second = owner.inputs
    for top, sign, swapped in ((first, second, False), (second, first, True)):
        found = scaled(top)
        if (
            found is None
            or not found.signed
            or size_of(found.x) != b.size
            or found.live < 8 * b.size
        ):
            continue
        d = divisor(found)
        kind = sign_of(sign, found.x)
        if d is None:
            continue
        # The sign as a number, zero or one, is added.
        if name == "INT_ADD" and kind == 1:
            return b.op("INT_SDIV", found.x, b.const(d))
        # The sign spread over the register, zero or minus one, is taken away.
        # Taking the quotient from it instead negates: a division by the negative.
        if name == "INT_SUB" and kind == -1:
            return b.op("INT_SDIV", found.x, b.const(-d if swapped else d))
    return None


def multiple(value: SSAValue, x: SSAValue) -> tuple[int, str, int] | None:
    """Read `value` as a whole number of times `x / d`: the number, the division and `d`."""
    for name in ("INT_DIV", "INT_SDIV"):
        sides = match(value, name)
        if sides is not None:
            d = constant(sides[1])
            return (1, name, d) if d and same(sides[0], x) else None
    owner = value.owner
    name = name_of(value)
    if not isinstance(owner, Compute) or name not in ("INT_MULT", "INT_LEFT", "INT_ADD", "INT_SUB"):
        return None
    first, second = owner.inputs
    if name in ("INT_ADD", "INT_SUB"):
        left, right = multiple(first, x), multiple(second, x)
        if left is None or right is None or left[1:] != right[1:]:
            return None
        return (left[0] + right[0] if name == "INT_ADD" else left[0] - right[0], *left[1:])
    if name == "INT_MULT" and constant(first) is not None:
        first, second = second, first
    times = constant(second)
    inner = multiple(first, x)
    if times is None or inner is None or (name == "INT_LEFT" and times >= 8 * size_of(value)):
        return None
    return (inner[0] << times if name == "INT_LEFT" else inner[0] * times, *inner[1:])


@rule(GROUP, "INT_SUB")
def remainder(op: Compute, b: Builder) -> SSAValue | None:
    """`x - (x / d) * d` is `x % d`, however the product by `d` is spelled."""
    x, product = op.inputs
    found = multiple(product, x)
    if found is None or (found[0] - found[2]) % (1 << (8 * b.size)):
        return None
    return b.op("INT_SREM" if found[1] == "INT_SDIV" else "INT_REM", x, b.const(found[2]))


@register_pass
class Idioms:
    name = "idioms"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        simplify(body_of(module), (SIMPLIFY, GROUP))
