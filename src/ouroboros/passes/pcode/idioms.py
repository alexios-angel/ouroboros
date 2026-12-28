"""Turns back what a compiler did to save time.

A compiler does not divide by a constant. It multiplies by a number close to
a power of two over the divisor, and keeps the top of the product:

    x / 5   is   (uint32_t)(((uint64_t)x * 0xcccccccd) >> 34)

The rules of the `idioms` group read such a value back as the division or
the remainder it is. A new rule is a function with the `rule` decorator.

The rules here cover one family, division and remainder by a constant, and
rest on one fact. Write the value as `floor(x * m / 2**s)`, take
`d = ceil(2**s / m)` and `e = m * d - 2**s`. Then for every `x` with
`x * e < 2**s` the value is `floor(x / d)`. So a rule never trusts a table of
magic numbers: it works the divisor out of the multiplier and the shift, and
answers only when that inequality holds for every `x` of the width.

C's signed division rounds toward zero, so where `x * m` is negative it is
one more than that floor, and a compiler adds the one back: from the sign of
`x`, of the product, or of the quotient itself. A negative `m` divides by a
negative number. A power of two needs no multiplier: a negative `x` is raised
by one less than the power before the shift.

Another family is the comparison of floating point numbers. A processor
answers one in several flags, and one of them says that a side is no number,
so C's `!(b <= a)` comes out as `isnan(a) || isnan(b) || a < b`. Two sides
stand in one of six ways to each other, and a value made of such flags is
known by the ways it is true in.
The pass is not in the default list, because it changes the C of committed
goldens. Name it after `known_bits` in a pipeline file to use it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import permutations, product
from typing import cast

from xdsl.dialects import cf
from xdsl.dialects.builtin import ModuleOp, i1
from xdsl.ir import Block, BlockArgument, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core.bits import as_signed
from ouroboros.core.floating import decode
from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import BoolOp, Compute, constant, size_of
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph.edges import Edge, predecessors, successor_edges
from ouroboros.passes.pcode.loop_tests import harmless
from ouroboros.passes.pcode.rules import Builder, match, name_of, rule, run_rules, same
from ouroboros.passes.pcode.simplify import simplify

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
                inner[0], signed, as_signed(multiplier, bits) if signed else multiplier, 0, bits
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
    if name == "INT_SUB":
        return _added_back(inputs[0], inputs[1], -1)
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
    return _added_back(first, second, 1)


def _added_back(first: SSAValue, second: SSAValue, sign: int) -> Scaled | None:
    """The top half of `x * m`, plus or minus `x`, is the top half of `x * (m ± 2**bits)`."""
    top = scaled(first)
    if top is None or not top.signed or second is not top.x:
        return None
    bits = 8 * size_of(top.x)
    if top.shift != bits or top.live < bits:
        return None
    return Scaled(top.x, True, top.multiplier + sign * (1 << bits), bits, bits)


def divisor(found: Scaled) -> int | None:
    """The constant a scaled value divides its `x` by, when it is a division for every `x`.

    For an unsigned `x` the value is the quotient itself. For a signed one it
    is one less than C's quotient wherever `x * multiplier` is negative, and
    the caller adds that one back; a negative multiplier divides by a negative
    number.
    """
    bits = 8 * size_of(found.x)
    size = abs(found.multiplier)
    if size < 2:
        return None
    whole = 1 << found.shift
    d = -(-whole // size)
    error = size * d - whole
    # A power of two is a plain shift, and was never a multiplication.
    if d < 3 or d & (d - 1) == 0:
        return None
    if not found.signed:
        fine = d < 1 << bits and error * ((1 << bits) - 1) < whole
        return d if fine else None
    # A negative multiplier meets `-x`, which reaches one further than `x` does.
    reach = error << (bits - 1)
    fine = reach < whole if found.multiplier < 0 else reach <= whole
    if d >= 1 << (bits - 1) or not fine:
        return None
    return -d if found.multiplier < 0 else d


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


def only_sign(wide: SSAValue, dropped: int, x: SSAValue) -> bool:
    """Whether `wide` is `x` made wider, and without its low `dropped` bits only `x`'s sign."""
    inner = match(wide, "INT_SEXT")
    return inner is not None and inner[0] is x and dropped >= 8 * size_of(x) - 1


def sign_of(value: SSAValue, found: Scaled) -> int:
    """How `value` holds, in its low bits, whether `x * multiplier` of `found` is negative.

    One when it is one for a negative product and zero otherwise, minus one
    when it is all ones then and zero otherwise, zero when it is neither.
    """
    piece = match(value, "SUBPIECE")
    if piece is not None:
        skipped = constant(piece[1])
        if skipped and found.multiplier > 0 and only_sign(piece[0], 8 * skipped, found.x):
            return -1
        whole = skipped == 0 and size_of(value) >= size_of(found.x)
        return sign_of(piece[0], found) if whole else 0
    for name, kind in (("INT_RIGHT", 1), ("INT_SRIGHT", -1)):
        sides = match(value, name)
        if sides is None:
            continue
        source = sides[0]
        bits = 8 * size_of(source)
        by = constant(sides[1])
        if by is not None and kind < 0 < found.multiplier and only_sign(source, by, found.x):
            return kind
        if by != bits - 1:
            return 0
        # `x` scaled by a number of the multiplier's sign, whole and fitting, has the
        # sign of the product: `x` itself, a product of it, or a quotient.
        other = Scaled(source, True, 1, 0, bits) if source is found.x else scaled(source)
        if (
            other is not None
            and other.x is found.x
            and other.signed
            and other.live >= bits
            and other.multiplier * found.multiplier > 0
            and _fits(other, bits)
        ):
            return kind
    return 0


def rounded(name: str, first: SSAValue, second: SSAValue, size: int) -> tuple[SSAValue, int] | None:
    """The `x` of `size` bytes and the divisor of C's division that a sum or a difference,
    `name`, is in its low bytes: the quotient rounded down, plus one for a negative `x`."""
    for top, sign, swapped in ((first, second, False), (second, first, True)):
        found = scaled(top)
        if found is None or not found.signed or size_of(found.x) != size or found.live < 8 * size:
            continue
        d, kind = divisor(found), sign_of(sign, found)
        # The sign as a number, zero or one, is added.
        if d is not None and name == "INT_ADD" and kind == 1:
            return found.x, d
        # The sign spread over the register, zero or minus one, is taken away.
        # Taking the quotient from it instead negates: a division by the negative.
        if d is not None and name == "INT_SUB" and kind == -1:
            return found.x, -d if swapped else d
    return None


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
    found = rounded(name, first, second, b.size)
    return None if found is None else b.op("INT_SDIV", found[0], b.const(found[1]))


# How many sums and products deep the terms of a sum are looked for.
_DEEP = 6


def terms_of(value: SSAValue, times: int = 1, depth: int = _DEEP) -> list[tuple[SSAValue, int]]:
    """The values a sum is made of, each with how many times it is in it."""
    owner, name = value.owner, name_of(value)
    if (
        not isinstance(owner, Compute)
        or name not in ("INT_ADD", "INT_SUB", "INT_MULT")
        or not depth
    ):
        return [(value, times)]
    first, second = owner.inputs
    if name == "INT_MULT":
        known = constant(second)
        if known is None:
            return [(value, times)]
        return terms_of(first, times * as_signed(known, 8 * size_of(value)), depth - 1)
    other = times if name == "INT_ADD" else -times
    return terms_of(first, times, depth - 1) + terms_of(second, other, depth - 1)


@rule(GROUP, "INT_SUB", "INT_ADD")
def spread_division(op: Compute, b: Builder) -> SSAValue | None:
    """`k * top - k * sign` is `k * (x / d)` where `top - sign` is `x / d`, also when they are
    apart in a longer sum: `x - (x / 10) * 10` has the two halves of the quotient in it."""
    terms = terms_of(op.result)
    for (top, k), (sign, m) in permutations(terms, 2):
        if abs(k) != abs(m):
            continue
        found = rounded("INT_ADD" if k == m else "INT_SUB", top, sign, b.size)
        if found is not None:
            x, d = found
            terms.remove((top, k))
            terms.remove((sign, m))
            quotient = b.op("INT_SDIV", x, b.const(abs(d)))
            return summed([*terms, (quotient, k if d > 0 else -k)], b)
    return None


def summed(terms: list[tuple[SSAValue, int]], b: Builder) -> SSAValue:
    """The sum of values, each so many times, those that are taken away last."""
    total: SSAValue | None = None
    for value, times in sorted(terms, key=lambda term: term[1] < 0):
        many = value if abs(times) == 1 else b.op("INT_MULT", value, b.const(abs(times)))
        if total is None:
            total = many if times > 0 else b.op("INT_2COMP", many)
        else:
            total = b.op("INT_ADD" if times > 0 else "INT_SUB", total, many)
    assert total is not None
    return total


def biased(value: SSAValue, x: SSAValue) -> int | None:
    """The `k` of `value` when it is `2**k - 1` for a negative `x` and zero otherwise."""
    sides = match(value, "INT_RIGHT")
    by = constant(sides[1]) if sides is not None else None
    bits = 8 * size_of(x)
    # Two to the width less one is no positive number of the width.
    if sides is None or by is None or by < 2:
        return None
    alike = Scaled(shifted_from(x, sides[0]) or x, True, 1, 0, bits)
    if sign_of(value, alike) == 1:
        return 1
    return bits - by if sign_of(sides[0], alike) == -1 else None


def shifted_from(x: SSAValue, sign: SSAValue) -> SSAValue | None:
    """The `n < 0 ? n + 2**k - 1 : n` that `sign` is, or is the sign of, where `x` is
    `n / 2**k`: that is the number shifted, and so has its sign."""
    inner, division = match(sign, "INT_SRIGHT"), match(x, "INT_SDIV")
    number = sign if inner is None else inner[0]
    if division is None:
        return None
    found = raised_by(number) or raised_sum(number)
    if found is None or not same(found[0], division[0]):
        return None
    return number if constant(division[1]) == found[1] + 1 else None


def raised_sum(value: SSAValue) -> tuple[SSAValue, int] | None:
    """The `x` and the `2**k - 1` of a sum of `x` and what `biased` reads."""
    total = match(value, "INT_ADD")
    for x, bias in (total, total[::-1]) if total is not None else ():
        if (k := biased(bias, x)) is not None:
            return x, (1 << k) - 1
    return None


@rule(GROUP, "INT_SRIGHT")
def power_division(op: Compute, b: Builder) -> SSAValue | None:
    """`(x + b) >> k`, `b` being `2**k - 1` for a negative `x` and zero otherwise, is `x / 2**k`."""
    found, k = raised_sum(op.inputs[0]), constant(op.inputs[1])
    if found is None or k is None or found[1] != (1 << k) - 1:
        return None
    return b.op("INT_SDIV", found[0], b.const(1 << k))


def below_zero(value: SSAValue) -> tuple[SSAValue, bool] | None:
    """The `x` of a test `x < 0`, however it is written, and whether it holds where it is."""
    turned = match(value, "BOOL_NEGATE")
    if turned is not None:
        found = below_zero(turned[0])
        return None if found is None else (found[0], not found[1])
    for name, number in (("INT_SLESS", 0), ("INT_SLESSEQUAL", -1)):
        sides = match(value, name)
        if sides is None:
            continue
        ones = (1 << 8 * size_of(sides[0])) - 1
        if constant(sides[1]) == number & ones:
            return sides[0], True
        # `-1 < x` and `0 <= x` hold where it is not.
        if constant(sides[0]) == ~number & ones:
            return sides[1], False
    return None


def asked_at(edge: Edge) -> Edge:
    """The way out of a test that leads to `edge`, with at most one block between."""
    before = predecessors(edge.source)
    branches = isinstance(edge.source.last_op, cf.ConditionalBranchOp)
    return edge if branches or len(before) != 1 else before[0]


def raised_below_zero(value: SSAValue) -> tuple[SSAValue, SSAValue] | None:
    """The `x` and the `y` of a value that is `y` where `x` is below 0, and else `x`."""
    ways = predecessors(value.block) if isinstance(value, BlockArgument) else []
    if len(ways) != 2 or not isinstance(value, BlockArgument):
        return None
    first, second = map(asked_at, ways)
    test = first.source.last_op
    if first.source is not second.source or first.index == second.index:
        return None
    flag = test.cond.owner if isinstance(test, cf.ConditionalBranchOp) else None
    found = below_zero(flag.input) if isinstance(flag, BoolOp) else None
    if found is None:
        return None
    # The first way of a test is where it holds.
    below, other = ways if (first.index == 0) == found[1] else reversed(ways)
    x = other.operands[value.index]
    return (x, below.operands[value.index]) if same(x, found[0]) else None


def with_number(value: SSAValue) -> tuple[SSAValue, int]:
    """A value as another and the number added to it."""
    sides = match(value, "INT_ADD")
    more = constant(sides[1]) if sides is not None else None
    return (value, 0) if sides is None or more is None else (sides[0], more)


def raised_by(value: SSAValue) -> tuple[SSAValue, int] | None:
    """The `x` and the number `n` of a value that is `x + n` where `x` is below 0, and else
    `x`."""
    found = raised_below_zero(value)
    if found is None:
        return None
    (x, least), (raised, most) = map(with_number, found)
    return (found[0], (most - least) % (1 << 8 * size_of(value))) if same(x, raised) else None


@rule(GROUP, "INT_SRIGHT")
def chosen_division(op: Compute, b: Builder) -> SSAValue | None:
    """`(x < 0 ? x + 2**k - 1 : x) >> k`, chosen by a jump or a conditional move, is
    `x / 2**k`."""
    found, k = raised_by(op.inputs[0]), constant(op.inputs[1])
    # Two to the width less one is no positive number of the width.
    if found is None or k is None or not 0 < k < 8 * b.size - 1 or found[1] != (1 << k) - 1:
        return None
    return b.op("INT_SDIV", found[0], b.const(1 << k))


@rule(GROUP, "INT_SUB")
def power_remainder(op: Compute, b: Builder) -> SSAValue | None:
    """`((x + b) & (2**k - 1)) - b`, with `b` as `power_division` has it, is `x % 2**k`."""
    masked, bias = op.inputs
    widened = match(masked, "INT_ZEXT")
    sides = match(masked if widened is None else widened[0], "INT_AND")
    if sides is None:
        return None
    # The mask is a constant, which `simplify` keeps on the right. It may be all that keeps
    # the low half of a sum.
    low, cut = constant(sides[1]), match(sides[0], "SUBPIECE")
    whole = (
        cut[0] if widened is not None and cut is not None and constant(cut[1]) == 0 else sides[0]
    )
    added = match(whole, "INT_ADD")
    if low is None or added is None or low & (low + 1) or size_of(whole) != b.size:
        return None
    for x, other in ((added[0], added[1]), (added[1], added[0])):
        if same(other, bias) and biased(bias, x) == low.bit_length():
            return b.op("INT_SREM", x, b.const(low + 1))
    return None


@rule(GROUP, "INT_AND")
def masked_quotient(op: Compute, b: Builder) -> SSAValue | None:
    """A quotient's top half with its low `k` bits cleared is `(x / d) << k`.

    It is, when the same top half shifted right by `k` is `x / d`: how a
    compiler makes three times a quotient by three, as twice it plus it.
    """
    value, mask = op.inputs
    high = constant(mask)
    found = scaled(value)
    bits = 8 * b.size
    if high is None or found is None or found.signed or found.live < bits:
        return None
    low = (1 << bits) - high
    if size_of(found.x) != b.size or low & (low - 1):
        return None
    k = low.bit_length() - 1
    d = divisor(Scaled(found.x, False, found.multiplier, found.shift + k, bits))
    return (
        None if d is None else b.op("INT_LEFT", b.op("INT_DIV", found.x, b.const(d)), b.const(k, 4))
    )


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


def end_around(value: SSAValue, low: SSAValue) -> SSAValue | None:
    """The `high` of `value` when it is the top half of `low:low + high:high`.

    That top half is `low + high` with the carry out of it added back, which is
    `low + high` modulo `2**bits - 1`.
    """
    piece = match(value, "SUBPIECE")
    total = match(piece[0], "INT_ADD") if piece is not None else None
    if piece is None or total is None or constant(piece[1]) != size_of(value):
        return None
    halves = [match(side, "PIECE") for side in total]
    for mine, other in ((halves[0], halves[1]), (halves[1], halves[0])):
        if (
            mine is not None
            and other is not None
            and same(mine[0], low)
            and same(mine[1], low)
            and same(other[0], other[1])
        ):
            return other[0]
    return None


@rule(GROUP, "INT_MULT")
def exact_quotient(op: Compute, b: Builder) -> SSAValue | None:
    """`(low - s % d) * inverse` is the low half of `high:low / d`.

    Here `s` is the top half of `low:low + high:high`, `d` divides `2**bits - 1`,
    and `inverse` times `d` is one modulo `2**bits`. Then `s` is `high:low`
    modulo `2**bits - 1`, so `s % d` is `high:low % d`, and `high:low` less it is
    `d` times the quotient: the low half of that times `inverse` is the low
    half of the quotient. It is how gcc divides a number of two words by such
    a `d`, after Granlund and Montgomery's exact division.
    """
    difference, inverse = op.inputs
    sides = match(difference, "INT_SUB")
    rest = match(sides[1], "INT_REM") if sides is not None else None
    k = constant(inverse)
    d = constant(rest[1]) if rest is not None else None
    whole = 1 << (8 * b.size)
    if sides is None or rest is None or k is None or not d or (whole - 1) % d or d * k % whole != 1:
        return None
    high = end_around(rest[0], sides[0])
    if high is None:
        return None
    # ponytail: the low half of the quotient only, as the corpus has; gcc's top half of
    # it is a sum of products of the halves, left as it is until a program needs it.
    size = 2 * b.size
    x = b.op("PIECE", high, sides[0], size=size)
    return b.op("SUBPIECE", b.op("INT_DIV", x, b.const(d, size), size=size), b.const(0, 4))


def low_half(wide: SSAValue, narrow: SSAValue) -> bool:
    """Whether `narrow` is the low half of `wide`: what it widens, or a constant's."""
    for name in ("INT_ZEXT", "INT_SEXT"):
        inner = match(wide, name)
        if inner is not None:
            return same(inner[0], narrow)
    number, low = constant(wide), constant(narrow)
    return number is not None and low is not None and number % (1 << 8 * size_of(narrow)) == low


@rule(GROUP, "PIECE")
def whole_product(op: Compute, b: Builder) -> SSAValue | None:
    """The top half of `a * b` joined to the product of their low halves is `a * b`.

    The low half of a product is the product of the low halves of its sides.
    """
    high, low = op.inputs
    top = match(high, "SUBPIECE")
    product = match(top[0], "INT_MULT") if top is not None else None
    sides = match(low, "INT_MULT")
    if (
        top is None
        or product is None
        or sides is None
        or constant(top[1]) != size_of(low)
        or size_of(top[0]) != b.size
    ):
        return None
    for first, second in ((sides[0], sides[1]), (sides[1], sides[0])):
        if low_half(product[0], first) and low_half(product[1], second):
            return top[0]
    return None


def sign_word(value: SSAValue, n: int) -> SSAValue | None:
    """For `zext(sext(x)[n:]) << 8n`, the top half of `x` widened with its sign moved to
    the top of a number of `2n` bytes, `x`."""
    moved = match(value, "INT_LEFT")
    top = match(moved[0], "INT_ZEXT") if moved and constant(moved[1]) == 8 * n else None
    piece = match(top[0], "SUBPIECE") if top and size_of(top[0]) == n else None
    if piece is None or constant(piece[1]) != n or size_of(piece[0]) != 2 * n:
        return None
    widened = match(piece[0], "INT_SEXT")
    return widened[0] if widened is not None else None


@rule(GROUP, "INT_OR")
def joined_sign(op: Compute, b: Builder) -> SSAValue | None:
    """`zext(sext(x)[n:]) << 8n | zext(x)`, for `x` of `n` bytes, is `sext(x)`.

    The top half of `x` widened with its sign is all copies of that sign. It is how
    x86's `cdq` and `cqo` give `idiv` a number of two words to divide.
    """
    for high, low in (op.inputs, op.inputs[::-1]):
        inner = match(low, "INT_ZEXT")
        if inner is None or 2 * size_of(inner[0]) != b.size:
            continue
        x = sign_word(high, size_of(inner[0]))
        if x is not None and same(x, inner[0]):
            return b.op("INT_SEXT", x)
    return None


def narrow_number(value: SSAValue, size: int) -> int | None:
    """A constant that `size` bytes hold with its sign, as a number of `size` bytes."""
    number = constant(value)
    if number is None:
        return None
    wide, bits = 8 * size_of(value), 8 * size
    whole = as_signed(number, wide)
    return whole % (1 << bits) if -(1 << (bits - 1)) <= whole < 1 << (bits - 1) else None


@rule(GROUP, "SUBPIECE")
def narrow_division(op: Compute, b: Builder) -> SSAValue | None:
    """The low part of a signed quotient or remainder of numbers widened with their sign
    is the quotient or remainder of the numbers themselves: `(int32_t)((int64_t)x % 8)`
    is `x % 8`.

    It holds for every pair: the least number over -1 has a quotient that wraps to the
    same number both ways, and a division by 0 is one both ways.
    """
    whole, offset = op.inputs
    for name in ("INT_SDIV", "INT_SREM"):
        sides = match(whole, name)
        if sides is None or constant(offset) != 0:
            continue
        x, y = match(sides[0], "INT_SEXT"), match(sides[1], "INT_SEXT")
        if x is None or size_of(x[0]) != b.size:
            continue
        if y is not None and size_of(y[0]) == b.size:
            return b.op(name, x[0], y[0])
        d = narrow_number(sides[1], b.size)
        if d is not None:
            return b.op(name, x[0], b.const(d))
    return None


# The ways two floating point numbers can stand to each other, one bit for each.
_LESS, _EQUAL, _GREATER, _FIRST_NAN, _SECOND_NAN, _BOTH_NAN = (1 << way for way in range(6))
_EVERY_WAY = 63
# The ways each comparison of `a` with `b` is true in, and with the sides exchanged.
_WAYS = {
    "FLOAT_LESS": (_LESS, _GREATER),
    "FLOAT_LESSEQUAL": (_LESS | _EQUAL, _GREATER | _EQUAL),
    "FLOAT_EQUAL": (_EQUAL, _EQUAL),
    "FLOAT_NOTEQUAL": (_EVERY_WAY & ~_EQUAL, _EVERY_WAY & ~_EQUAL),
}
_JOINS = frozenset({"BOOL_OR", "INT_OR", "BOOL_AND", "INT_AND"})
# How far up a value is read. What compilers write for one comparison is five deep.
_DEEPEST = 6


def _compared(value: SSAValue, depth: int = _DEEPEST) -> tuple[SSAValue, SSAValue] | None:
    """The two sides of the first floating point comparison `value` is made of."""
    name, owner = name_of(value), value.owner
    if not isinstance(owner, Compute) or not depth:
        return None
    if name in _WAYS:
        return owner.inputs[0], owner.inputs[1]
    if name in _JOINS or name == "BOOL_NEGATE":
        return next(filter(None, (_compared(each, depth - 1) for each in owner.inputs)), None)
    return None


def _ways(value: SSAValue, sides: tuple[SSAValue, SSAValue], depth: int = _DEEPEST) -> int | None:
    """The ways `sides` can stand in for which `value` is true, if they alone decide it."""
    name, owner = name_of(value), value.owner
    if not isinstance(owner, Compute) or not depth:
        return None
    a, b = sides
    first = owner.inputs[0]
    if name == "FLOAT_NAN":
        found = _FIRST_NAN | _BOTH_NAN if same(first, a) else 0
        return found | (_SECOND_NAN | _BOTH_NAN if same(first, b) else 0) or None
    if name in _WAYS:
        second = owner.inputs[1]
        if same(first, a) and same(second, b):
            return _WAYS[name][0]
        return _WAYS[name][1] if same(first, b) and same(second, a) else None
    if name != "BOOL_NEGATE" and name not in _JOINS:
        return None
    found = [_ways(each, sides, depth - 1) for each in owner.inputs]
    parts = [ways for ways in found if ways is not None]
    if len(parts) < len(found):
        return None
    if name == "BOOL_NEGATE":
        return _EVERY_WAY & ~parts[0]
    return parts[0] | parts[1] if name in ("BOOL_OR", "INT_OR") else parts[0] & parts[1]


def _is_number(value: SSAValue) -> bool:
    """Whether a value is a constant that is no NaN."""
    bits = constant(value)
    number = None if bits is None else decode(bits, size_of(value))
    return number is not None and not math.isnan(number)


@rule(GROUP, "FLOAT_NAN")
def nan_of_number(op: Compute, b: Builder) -> SSAValue | None:
    """A constant that is a number is no NaN."""
    return b.const(0) if _is_number(op.inputs[0]) else None


@rule(GROUP, *sorted(_JOINS))
def one_comparison(op: Compute, b: Builder) -> SSAValue | None:
    """Several flags of one floating point comparison, as the comparison they come to."""
    sides = _compared(op.result) if b.size == 1 else None
    ways = None if sides is None else _ways(op.result, sides)
    if sides is None or ways is None:
        return None
    possible = _EVERY_WAY
    if _is_number(sides[0]):
        possible &= ~(_FIRST_NAN | _BOTH_NAN)
    if _is_number(sides[1]):
        possible &= ~(_SECOND_NAN | _BOTH_NAN)
    for (name, true_in), at in product(_WAYS.items(), (0, 1)):
        if not (ways ^ true_in[at]) & possible:
            return b.op(name, sides[at], sides[1 - at])
        if not (ways ^ ~true_in[at]) & possible:
            return b.op("BOOL_NEGATE", b.op(name, sides[at], sides[1 - at]))
    return None


def _raised(edge: Edge, b: Builder) -> SSAValue | None:
    """The flag that is set when the test a block ends with goes this way."""
    flag = cast("cf.ConditionalBranchOp", edge.source.last_op).cond.owner
    if not isinstance(flag, BoolOp):
        return None
    return b.op("BOOL_NEGATE", flag.input) if edge.index else flag.input


def _one_test(first: Edge, second: Edge) -> Builder | None:
    """What works out whether either way is taken, if the two test one comparison."""
    if (first.successor, *first.operands) != (second.successor, *second.operands):
        return None
    b = Builder(1)
    flags = _raised(first, b), _raised(second, b)
    if flags[0] is not None and flags[1] is not None:
        either = b.op("BOOL_OR", flags[0], flags[1])
        if one_comparison(cast("Compute", either.owner), b) is not None:
            return b
    # What was made would else count as readers of the flags.
    for op in reversed(b.made):
        op.erase()
    return None


def _way_past(block: Block) -> Edge | None:
    """The way past `block` of the one test that leads there, if all the block does is test
    something else."""
    before = predecessors(block)
    if len(before) != 1 or block.args or before[0].source is block:
        return None
    lasts = before[0].source.last_op, block.last_op
    if not all(isinstance(last, cf.ConditionalBranchOp) for last in lasts):
        return None
    alone = all(op is block.last_op or harmless(op) for op in block.ops)
    return Edge(before[0].source, 1 - before[0].index) if alone else None


def join_test(block: Block) -> bool:
    """Do the test of `block` with the one before it, where they are one comparison.

    A processor may need two jumps for `a == b`: one for a side that is no number, and
    one for the numbers.
    """
    away = _way_past(block)
    if away is None:
        return False
    for index, edge in enumerate(successor_edges(block)):
        test = _one_test(away, edge)
        if test is None:
            continue
        on = Edge(block, 1 - index)
        flag = BoolOp.build(operands=[test.made[-1].results[0]], result_types=[i1])
        jump = cf.ConditionalBranchOp(
            flag.result, away.successor, away.operands, on.successor, on.operands
        )
        Rewriter.replace_op(cast("Operation", block.last_op), [*test.made, flag, jump], [])
        away.source.erase_op(cast("Operation", away.source.last_op))
        Rewriter.inline_block(block, InsertPoint.at_end(away.source))
        return True
    return False


def _read_back(region: Region) -> None:
    """Run the rules here and the simplifying ones in turns, until none has an answer."""
    simplify(region)
    while run_rules(region, (GROUP,)):
        simplify(region)


@register_pass
class Idioms:
    name = "idioms"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        region = body_of(module)
        _read_back(region)
        while any([join_test(block) for block in tuple(region.blocks)[1:]]):
            _read_back(region)
