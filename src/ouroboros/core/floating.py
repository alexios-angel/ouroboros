"""Floating point p-code operations on known values.

A value is held as the bits the processor holds it in: IEEE single and double, and
the x87's ten byte form. The arithmetic is Python's: IEEE double, and for ten bytes that
of fractions, which is exact until the result is rounded.

ponytail: the rounding mode is always to nearest, and a square root of ten bytes has a
double's 53 bits of fraction.
"""

from __future__ import annotations

import math
import struct
from fractions import Fraction

NAMES = frozenset(
    {
        "FLOAT_EQUAL", "FLOAT_NOTEQUAL", "FLOAT_LESS", "FLOAT_LESSEQUAL", "FLOAT_NAN",
        "FLOAT_ADD", "FLOAT_DIV", "FLOAT_MULT", "FLOAT_SUB", "FLOAT_NEG", "FLOAT_ABS",
        "FLOAT_SQRT", "INT2FLOAT", "FLOAT2FLOAT", "TRUNC", "CEIL", "FLOOR", "ROUND",
    }
)  # fmt: skip
_PACK = {4: "<f", 8: "<d"}
_EXTENDED_BIAS = 16383


def exact(bits: int, size: int) -> float | Fraction | None:
    """The number that `size` bytes of `bits` stand for, or None for a size nobody reads. One
    of ten bytes is a fraction, except where only a float says it: a zero with a sign, an
    infinity, no number at all."""
    if size in _PACK:
        return struct.unpack(_PACK[size], bits.to_bytes(size, "little"))[0]
    if size != 10:
        return None
    sign = -1 if bits >> 79 & 1 else 1
    exponent, fraction = bits >> 64 & 0x7FFF, bits & (1 << 64) - 1
    if exponent == 0x7FFF:
        return sign * math.inf if fraction << 1 & (1 << 64) - 1 == 0 else math.nan
    if not fraction:
        return sign * 0.0
    return sign * fraction * Fraction(2) ** (max(exponent, 1) - _EXTENDED_BIAS - 63)


def read(digits: str) -> float | Fraction:
    """The number that digits say, with every digit of it."""
    try:
        return Fraction(digits)
    except ValueError:
        return float(digits)


def as_float(value: float | Fraction) -> float:
    """The double nearest to a number, an infinity for one out of its reach."""
    try:
        return float(value)
    except OverflowError:
        return math.inf if value > 0 else -math.inf


def decode(bits: int, size: int) -> float | None:
    """The number that `size` bytes of `bits` stand for, as a double."""
    known = exact(bits, size)
    return None if known is None else as_float(known)


def encode(value: float | Fraction, size: int) -> int | None:
    """The bits of `value` in `size` bytes."""
    if size == 10:
        return _extended(value)
    if size not in _PACK:
        return None
    value = as_float(value)
    try:
        return int.from_bytes(struct.pack(_PACK[size], value), "little")
    except OverflowError:
        return encode(math.copysign(math.inf, value), size)


def _extended(value: float | Fraction) -> int:
    """The bits of `value` in the x87's ten bytes."""
    if isinstance(value, float):
        sign = (math.copysign(1.0, value) < 0) << 79
        if math.isnan(value):
            return 0x7FFF << 64 | 3 << 62
        if math.isinf(value):
            return sign | 0x7FFF << 64 | 1 << 63
        if value == 0:
            return sign
    held = abs(Fraction(value))
    sign = (value < 0) << 79
    if not held:
        return sign
    # One too low where the top bit does not fit, which the rounding then says.
    exponent = held.numerator.bit_length() - held.denominator.bit_length() - 1
    if held >= Fraction(2) ** (exponent + 1):
        exponent += 1
    exponent = max(exponent, 1 - _EXTENDED_BIAS)
    fraction = round(held * Fraction(2) ** (63 - exponent))
    if fraction >> 64:
        fraction, exponent = fraction >> 1, exponent + 1
    if exponent > _EXTENDED_BIAS:
        return sign | 0x7FFF << 64 | 1 << 63
    # A number too small for its top bit to be set has the exponent zero.
    return sign | (exponent + _EXTENDED_BIAS if fraction >> 63 else 0) << 64 | fraction


def divide(a: float | Fraction, b: float | Fraction) -> float | Fraction:
    if b != 0:
        return a / b
    if a == 0 or math.isnan(a):
        return math.nan
    return math.copysign(math.inf, a) * math.copysign(1.0, b)


def met(a: float | Fraction, b: float | Fraction, sums: bool = False) -> float | Fraction:
    """`a` as it takes part in a sum with `b`, or in a product or a quotient. Beside a zero,
    an infinity or no number at all, which are floats, a fraction counts by its sign alone,
    but a sum with a zero is the fraction."""
    if isinstance(a, Fraction) == isinstance(b, Fraction):
        return a
    if isinstance(a, Fraction):
        return a if sums and not b else 1.0 if a > 0 else -1.0
    return Fraction(0) if sums and not a else a


def _is_finite(a: float | Fraction) -> bool:
    return isinstance(a, Fraction) or math.isfinite(a)


def operate(name: str, values: list[int], sizes: list[int], out: int) -> int | None:
    """The result of one floating point operation on known bits, or None when undefined."""
    if name == "INT2FLOAT":
        bits = 8 * sizes[0]
        whole = values[0] - (1 << bits) if values[0] >> (bits - 1) else values[0]
        return encode(whole, out)
    numbers = [exact(value, size) for value, size in zip(values, sizes, strict=True)]
    if None in numbers:
        return None
    a = numbers[0]
    b = numbers[1] if len(numbers) > 1 else 0.0
    assert a is not None and b is not None
    if name == "FLOAT_EQUAL":
        return int(a == b)
    if name == "FLOAT_NOTEQUAL":
        return int(a != b)
    if name == "FLOAT_LESS":
        return int(a < b)
    if name == "FLOAT_LESSEQUAL":
        return int(a <= b)
    if name == "FLOAT_NAN":
        return int(a != a)
    if name == "TRUNC":
        # What a processor stores for a number that does not fit differs by processor.
        return int(a) & (1 << 8 * out) - 1 if _is_finite(a) else None
    if len(numbers) > 1:
        sums = name in ("FLOAT_ADD", "FLOAT_SUB")
        a, b = met(a, b, sums), met(b, a, sums)
    return encode(_worked_out(name, a, b), out)


def _worked_out(name: str, a: float | Fraction, b: float | Fraction) -> float | Fraction:
    """What an operation that gives a number gives, before it is rounded to its size."""
    if name == "FLOAT_ADD":
        return a + b
    if name == "FLOAT_SUB":
        return a - b
    if name == "FLOAT_MULT":
        return a * b
    if name == "FLOAT_DIV":
        return divide(a, b)
    if name == "FLOAT_NEG":
        return -a
    if name == "FLOAT_ABS":
        return abs(a)
    if name == "FLOAT_SQRT":
        return math.sqrt(as_float(a)) if a >= 0 else math.nan
    if name == "FLOAT2FLOAT" or not _is_finite(a):
        return a
    if name == "CEIL":
        return math.ceil(a)
    return math.floor(a) if name == "FLOOR" else math.floor(a + Fraction(1, 2))
