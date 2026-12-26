"""Numbers as the languages of C's family keep them.

What a value comes to in a type of so many bits with or without a sign, what type two sides
of an operator are worked out in, and what each operator does.
"""

from __future__ import annotations

import operator

from ouroboros.core import floating

# A C type as a run needs it: its width in bits, whether it is signed, and for a pointer
# the size of what it points at (0 for a whole number, and `REAL` for a floating-point one).
Kind = tuple[int, bool, int]
INT: Kind = (32, True, 0)
# What stands in that last place for a floating-point number.
REAL = -1
REAL_OPERATIONS = {
    "+": "FLOAT_ADD", "-": "FLOAT_SUB", "*": "FLOAT_MULT", "/": "FLOAT_DIV",
    "==": "FLOAT_EQUAL", "!=": "FLOAT_NOTEQUAL", "<": "FLOAT_LESS", "<=": "FLOAT_LESSEQUAL",
    ">": "FLOAT_LESS", ">=": "FLOAT_LESSEQUAL",
}  # fmt: skip
ARITHMETIC = {
    "+": operator.add, "-": operator.sub, "*": operator.mul,
    "&": operator.and_, "|": operator.or_, "^": operator.xor,
}  # fmt: skip
COMPARE = {
    "==": operator.eq, "!=": operator.ne, "<": operator.lt,
    "<=": operator.le, ">": operator.gt, ">=": operator.ge,
}  # fmt: skip


def fit(value: int, kind: Kind) -> int:
    """`value` converted to `kind`, as C converts a whole number."""
    bits, signed, _ = kind
    if bits == 1:
        return int(value != 0)
    value &= (1 << bits) - 1
    if signed and value >> (bits - 1):
        return value - (1 << bits)
    return value


def converted(value: int, given: Kind, wanted: Kind) -> int | None:
    """`value` of type `given` converted to `wanted`, as C converts one kind of number to
    another. A floating-point number is held as the bits it is kept in."""
    if given[2] != REAL and wanted[2] != REAL:
        return fit(value, wanted)
    if wanted[0] == 1:
        # Any number but zero is true, and so is one that is nothing when cut to a whole one.
        return real_operated("!=", value, given, 0, INT)
    name = "INT2FLOAT" if given[2] != REAL else "FLOAT2FLOAT" if wanted[2] == REAL else "TRUNC"
    if name == "INT2FLOAT":
        # A bit more, so that the top bit of an unsigned number is not taken for a sign.
        given = (given[0] + 8, True, 0)
    raw = value & ((1 << given[0]) - 1)
    made = floating.operate(name, [raw], [given[0] // 8], max(1, wanted[0] // 8))
    return None if made is None else fit(made, wanted)


def real_operated(symbol: str, a: int, ka: Kind, b: int, kb: Kind) -> int | None:
    """`a symbol b` where either side is a floating-point number: the other is made one,
    and both the wider of the two."""
    kind = max((k for k in (ka, kb) if k[2] == REAL), key=lambda k: k[0])
    sides = [converted(a, ka, kind), converted(b, kb, kind)]
    name = REAL_OPERATIONS.get(symbol)
    if name is None or None in sides:
        return None
    swapped = symbol in (">", ">=")
    given = [side for side in (reversed(sides) if swapped else sides) if side is not None]
    size = kind[0] // 8
    return floating.operate(name, given, [size, size], size)


def promoted(kind: Kind) -> Kind:
    return INT if not kind[2] and kind[0] < 32 else kind


def common(a: Kind, b: Kind) -> Kind:
    """The type C works an operator out in, for sides of types `a` and `b`. Addresses are
    compared as unsigned numbers."""
    a, b = promoted(a), promoted(b)
    if REAL in (a[2], b[2]):
        return max((kind for kind in (a, b) if kind[2] == REAL), key=lambda kind: kind[0])
    if a[2] or b[2]:
        return (max(a[0], b[0]), False, 0)
    if a[1] == b[1]:
        return a if a[0] >= b[0] else b
    unsigned, signed = (b, a) if a[1] else (a, b)
    return unsigned if unsigned[0] >= signed[0] else signed


def divided(a: int, b: int, symbol: str) -> int | None:
    """`a / b` or `a % b` as C works them out, rounding towards zero."""
    if not b:
        return None
    quotient = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        quotient = -quotient
    return quotient if symbol == "/" else a - b * quotient


def joined(symbol: str, a: int | None, b: int | None) -> int | None:
    """`a && b` or `a || b`, known where the side that is known decides it."""
    if symbol == "&&":
        if a == 0 or b == 0:
            return 0
        return None if a is None or b is None else 1
    if (a is not None and a != 0) or (b is not None and b != 0):
        return 1
    return None if a is None or b is None else 0
