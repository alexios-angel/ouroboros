"""What the languages of C's family write alike: how tightly an operator binds, a number, a
text in quotes. Every printer of one of them takes its words from here."""

from __future__ import annotations

import io
import math
from decimal import Context
from fractions import Fraction
from itertools import zip_longest
from string import hexdigits

from ouroboros.core import floating

INDENT = "    "
# What is written for a value the program never set. Any number will do.
UNDEFINED = "0 /* undefined */"

# Precedence levels, tightest first. C's and Rust's agree where it matters here.
PRIMARY, UNARY, MULTIPLY, ADD, SHIFT, RELATION, EQUALITY, AND, XOR, OR, LOGIC_AND, LOGIC_OR = range(
    12
)
LOOSEST = 20

# How tightly each binary operator binds.
LEVEL_OF = {
    "*": MULTIPLY, "/": MULTIPLY, "%": MULTIPLY, "+": ADD, "-": ADD, "<<": SHIFT, ">>": SHIFT,
    "<": RELATION, "<=": RELATION, ">": RELATION, ">=": RELATION, "==": EQUALITY,
    "!=": EQUALITY, "&": AND, "^": XOR, "|": OR, "&&": LOGIC_AND, "||": LOGIC_OR,
}  # fmt: skip

# What `math.h` calls the operations on floating-point numbers that C has no operator for.
NAMED_REALS = {
    "FLOAT_NAN": "isnan", "FLOAT_ABS": "fabs", "FLOAT_SQRT": "sqrt",
    "CEIL": "ceil", "FLOOR": "floor", "ROUND": "round",
}  # fmt: skip


def number(value: int, bits: int, signed: bool = False) -> str:
    value &= (1 << bits) - 1
    if signed and value >> (bits - 1):
        return f"-{number((1 << bits) - value, bits)}"
    return str(value) if value < 1024 else hex(value)


def decimal(value: int, bits: int) -> str | None:
    """The shortest digits that read back as the floating-point number `value` holds the
    bits of; None for one that has none, such as an infinity."""
    known = floating.exact(value, bits // 8)
    if known is None or known != known or floating.encode(known, bits // 8) != value:
        return None
    if isinstance(known, Fraction):
        parts = known.as_integer_ratio()
        shorter = (str(Context(prec=count).divide(*parts)) for count in range(1, 22))
        # What a double says of it is tried first, as `100.0` reads better than `1E+2`.
        tried = (repr(floating.as_float(known)), *shorter)
        digits = next(text for text in tried if floating.encode(floating.read(text), 10) == value)
    elif not math.isfinite(known):
        return None
    else:
        digits = repr(known)
    if bits == 32:
        tried = (f"{known:.{count}g}" for count in range(1, 10))
        digits = next(repr(n) for n in map(float, tried) if floating.encode(n, 4) == value)
    return digits if any(letter in digits for letter in ".eE") else f"{digits}.0"


# The letters C has an escape of its own for that is used here.
ESCAPED = {"\n": "\\n", "\t": "\\t"}
# What stands for another sign after `??` in C before C23, if the compiler is asked for that:
# `??/` is a backslash then.
TRIGRAPHS = "=/'()!<>-"


def quote(text: str, greedy: bool = True) -> str:
    """Bytes, given as text of a letter each, as a literal. `greedy` is for C, which takes
    every digit after `\\x` for one of the number: one that such a digit follows is written
    in base eight, where a number has three digits at most."""
    out = io.StringIO()
    before = ""
    for char, after in zip_longest(text, text[1:], fillvalue=""):
        if char in '"\\' or (greedy and before == char == "?" and after and after in TRIGRAPHS):
            out.write("\\" + char)
        elif char in ESCAPED:
            out.write(ESCAPED[char])
        elif char.isprintable() and (char.isascii() or ord(char) > 0xFF):
            out.write(char)
        elif greedy and after and after in hexdigits:
            out.write(f"\\{ord(char):03o}")
        else:
            out.write(f"\\x{ord(char):02x}")
        before = char
    return f'"{out.getvalue()}"'
