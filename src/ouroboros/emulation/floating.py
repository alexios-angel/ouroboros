"""Floating point p-code operations on known values.

A value is held as the bits the processor holds it in: IEEE single and double, and
the x87's ten byte form. The arithmetic is Python's, which is IEEE double.

ponytail: a ten byte value is rounded to a double's 53 bits of fraction, and the
rounding mode is always to nearest. Carry the 64-bit fraction as a whole number if a
program is ever seen to depend on the last eleven bits.
"""

from __future__ import annotations

import math
import struct

NAMES = frozenset(
    {
        "FLOAT_EQUAL", "FLOAT_NOTEQUAL", "FLOAT_LESS", "FLOAT_LESSEQUAL", "FLOAT_NAN",
        "FLOAT_ADD", "FLOAT_DIV", "FLOAT_MULT", "FLOAT_SUB", "FLOAT_NEG", "FLOAT_ABS",
        "FLOAT_SQRT", "INT2FLOAT", "FLOAT2FLOAT", "TRUNC", "CEIL", "FLOOR", "ROUND",
    }
)  # fmt: skip
_PACK = {4: "<f", 8: "<d"}
_EXTENDED_BIAS = 16383


def decode(bits: int, size: int) -> float | None:
    """The number that `size` bytes of `bits` stand for, or None for a size nobody reads."""
    if size in _PACK:
        return struct.unpack(_PACK[size], bits.to_bytes(size, "little"))[0]
    if size != 10:
        return None
    sign = -1.0 if bits >> 79 & 1 else 1.0
    exponent, fraction = bits >> 64 & 0x7FFF, bits & (1 << 64) - 1
    if exponent == 0x7FFF:
        return sign * math.inf if fraction << 1 & (1 << 64) - 1 == 0 else math.nan
    try:
        return sign * math.ldexp(fraction, max(exponent, 1) - _EXTENDED_BIAS - 63)
    except OverflowError:
        return sign * math.inf


def encode(value: float, size: int) -> int | None:
    """The bits of `value` in `size` bytes."""
    if size == 4:
        try:
            return int.from_bytes(struct.pack("<f", value), "little")
        except OverflowError:
            return int.from_bytes(struct.pack("<f", math.copysign(math.inf, value)), "little")
    if size == 8:
        return int.from_bytes(struct.pack("<d", value), "little")
    if size != 10:
        return None
    sign = (math.copysign(1.0, value) < 0) << 79
    if math.isnan(value):
        return 0x7FFF << 64 | 3 << 62
    if math.isinf(value):
        return sign | 0x7FFF << 64 | 1 << 63
    if value == 0:
        return sign
    fraction, exponent = math.frexp(abs(value))
    return sign | (exponent - 1 + _EXTENDED_BIAS) << 64 | int(fraction * (1 << 64))


def _divide(a: float, b: float) -> float:
    if b != 0:
        return a / b
    if a == 0 or math.isnan(a):
        return math.nan
    return math.copysign(math.inf, a) * math.copysign(1.0, b)


def operate(name: str, values: list[int], sizes: list[int], out: int) -> int | None:
    """The result of one floating point operation on known bits, or None when undefined."""
    if name == "INT2FLOAT":
        bits = 8 * sizes[0]
        whole = values[0] - (1 << bits) if values[0] >> (bits - 1) else values[0]
        return encode(float(whole), out)
    numbers = [decode(value, size) for value, size in zip(values, sizes, strict=True)]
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
        return int(math.isnan(a))
    if name == "TRUNC":
        # What a processor stores for a number that does not fit differs by processor.
        return int(a) & (1 << 8 * out) - 1 if math.isfinite(a) else None
    if name == "FLOAT_ADD":
        result = a + b
    elif name == "FLOAT_SUB":
        result = a - b
    elif name == "FLOAT_MULT":
        result = a * b
    elif name == "FLOAT_DIV":
        result = _divide(a, b)
    elif name == "FLOAT_NEG":
        result = -a
    elif name == "FLOAT_ABS":
        result = abs(a)
    elif name == "FLOAT_SQRT":
        result = math.sqrt(a) if a >= 0 else math.nan
    elif name == "FLOAT2FLOAT" or not math.isfinite(a):
        result = a
    elif name == "CEIL":
        result = float(math.ceil(a))
    elif name == "FLOOR":
        result = float(math.floor(a))
    else:
        result = float(math.floor(a + 0.5))
    return encode(result, out)
