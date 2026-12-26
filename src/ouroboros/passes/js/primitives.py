"""JavaScript's operators on primitive values, as the language computes them.

Adapted from ctcompile's `analysis/js_primitives.py`
by the same author. Changed here: text is `str`, operators are named by their
JavaScript spelling, that engine's own quirks are dropped for what the
standard says, and the bitwise operators are added.

A number is a `float`, `null` is `None`, and `undefined` is `UNDEFINED`.
"""

from __future__ import annotations

import math
from decimal import Decimal
from enum import Enum
from typing import Final


class _Undefined(Enum):
    UNDEFINED = "undefined"


UNDEFINED: Final = _Undefined.UNDEFINED
type Primitive = float | bool | str | _Undefined | None

# A string longer than this is never folded.
LONGEST_STRING = 65536
_NAN = float("nan")
# What JavaScript trims from both ends of text it reads as a number.
_SPACE = " \t\n\r\f\v" + "".join(
    map(chr, (0xA0, 0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF))
)


def truthy(value: Primitive) -> bool:
    match value:
        case bool():
            return value
        case float():
            return value != 0 and not math.isnan(value)
        case str():
            return bool(value)
        case _:
            return False


def type_of(value: Primitive) -> str:
    match value:
        case bool():
            return "boolean"
        case float():
            return "number"
        case str():
            return "string"
        case None:
            return "object"
        case _:
            return "undefined"


def string_to_number(text: str) -> float:
    body = text.strip(_SPACE)
    if not body:
        return 0.0
    if len(body) > 2 and body[0] == "0":
        radix = {"x": 16, "o": 8, "b": 2}.get(body[1].lower())
        if radix is not None:
            digits = body[2:]
            # Digits only: `int` would also take a sign, spaces and underscores.
            if not digits.isalnum() or not digits.isascii():
                return _NAN
            try:
                return float(int(digits, radix))
            except ValueError:
                return _NAN
    sign = 1.0
    rest = body
    if rest[0] in "+-":
        sign = -1.0 if rest[0] == "-" else 1.0
        rest = rest[1:]
    if rest == "Infinity":
        return sign * math.inf
    if not rest or not all(c in "0123456789.eE+-" for c in rest) or rest[0] in "+-eE":
        return _NAN
    try:
        return sign * float(rest)
    except ValueError:
        return _NAN


def number_to_string(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == 0:
        return "0"
    if abs(value) < 1e15 and value == int(value):
        return str(int(value))
    # The shortest digits that read back as the same double, as 0.<digits> * 10^n.
    _, found, exponent = Decimal(repr(abs(value))).as_tuple()
    digits = "".join(map(str, found))
    assert isinstance(exponent, int)
    n = len(digits) + exponent
    digits = digits.rstrip("0")
    k = len(digits)
    if k <= n <= 21:
        text = digits + "0" * (n - k)
    elif 0 < n <= 21:
        text = f"{digits[:n]}.{digits[n:]}"
    elif -6 < n <= 0:
        text = "0." + "0" * -n + digits
    else:
        mantissa = digits if k == 1 else f"{digits[0]}.{digits[1:]}"
        text = f"{mantissa}e{'-' if n - 1 < 0 else '+'}{abs(n - 1)}"
    return f"-{text}" if value < 0 else text


def to_number(value: Primitive) -> float:
    match value:
        case bool():
            return 1.0 if value else 0.0
        case float():
            return value
        case str():
            return string_to_number(value)
        case None:
            return 0.0
        case _:
            return _NAN


def to_string(value: Primitive) -> str:
    match value:
        case bool():
            return "true" if value else "false"
        case float():
            return number_to_string(value)
        case str():
            return value
        case None:
            return "null"
        case _:
            return "undefined"


def to_int32(value: Primitive) -> int:
    number = to_number(value)
    if not math.isfinite(number):
        return 0
    whole = int(number) & 0xFFFFFFFF
    return whole - 0x100000000 if whole & 0x80000000 else whole


def _divide(left: float, right: float) -> float:
    try:
        return left / right
    except ZeroDivisionError:
        if math.isnan(left) or left == 0:
            return _NAN
        return math.copysign(math.inf, left) * math.copysign(1.0, right)


def _remainder(left: float, right: float) -> float:
    try:
        return math.fmod(left, right)
    except ValueError:
        return _NAN


def _is_odd_integer(value: float) -> bool:
    return math.isfinite(value) and value == int(value) and int(value) % 2 == 1


def _power(base: float, exponent: float) -> float:
    if math.isnan(exponent):
        return _NAN
    if exponent == 0:
        return 1.0
    if math.isinf(exponent) and abs(base) == 1:
        return _NAN
    try:
        return math.pow(base, exponent)
    except OverflowError:
        return -math.inf if base < 0 and _is_odd_integer(exponent) else math.inf
    except ValueError:
        if base == 0:
            negative = math.copysign(1.0, base) < 0 and _is_odd_integer(exponent)
            return -math.inf if negative else math.inf
        return _NAN


def strict_equals(left: Primitive, right: Primitive) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        return left == right
    return type(left) is type(right) and left == right


def loose_equals(left: Primitive, right: Primitive) -> bool:
    nullish = (left is None or left is UNDEFINED, right is None or right is UNDEFINED)
    if any(nullish):
        return all(nullish)
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    return to_number(left) == to_number(right)


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-be", "surrogatepass")


def _ordered(how: str, left: Primitive, right: Primitive) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        a, b = _utf16(left), _utf16(right)
        less, greater = a < b, a > b
    else:
        x, y = to_number(left), to_number(right)
        if math.isnan(x) or math.isnan(y):
            return False
        less, greater = x < y, x > y
    return {"<": less, "<=": not greater, ">": greater, ">=": not less}[how]


def binary(how: str, left: Primitive, right: Primitive) -> Primitive | tuple[()]:
    """What `left how right` gives, or `()` for an operator that is not folded."""
    match how:
        case "+":
            if isinstance(left, str) or isinstance(right, str):
                return to_string(left) + to_string(right)
            return to_number(left) + to_number(right)
        case "-":
            return to_number(left) - to_number(right)
        case "*":
            return to_number(left) * to_number(right)
        case "/":
            return _divide(to_number(left), to_number(right))
        case "%":
            return _remainder(to_number(left), to_number(right))
        case "**":
            return _power(to_number(left), to_number(right))
        case "&":
            return float(to_int32(left) & to_int32(right))
        case "|":
            return float(to_int32(left) | to_int32(right))
        case "^":
            return float(to_int32(left) ^ to_int32(right))
        case "<<":
            return float(to_int32(float(to_int32(left) << (to_int32(right) & 31))))
        case ">>":
            return float(to_int32(left) >> (to_int32(right) & 31))
        case ">>>":
            return float((to_int32(left) & 0xFFFFFFFF) >> (to_int32(right) & 31))
        case "===":
            return strict_equals(left, right)
        case "!==":
            return not strict_equals(left, right)
        case "==":
            return loose_equals(left, right)
        case "!=":
            return not loose_equals(left, right)
        case "<" | "<=" | ">" | ">=":
            return _ordered(how, left, right)
        case _:
            return ()


def unary(how: str, value: Primitive) -> Primitive | tuple[()]:
    """What `how value` gives, or `()` for an operator that is not folded."""
    match how:
        case "!":
            return not truthy(value)
        case "void":
            return UNDEFINED
        case "+":
            return to_number(value)
        case "-":
            return -to_number(value)
        case "~":
            return float(~to_int32(value))
        case "typeof":
            return type_of(value)
        case _:
            return ()
