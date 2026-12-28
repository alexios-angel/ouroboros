"""Bit-vector expressions.

An expression is immutable and shared: building the same one twice gives the
same object, so equality is identity and a dictionary keyed by expression is
cheap. Simplification happens as an expression is built. A truth value is a
one-bit vector.

They are kept in one table, which `crates/ouro-solver` has in Rust. What an
operation gives is what SMT-LIB says: dividing by zero gives all ones and
leaves the dividend, and a shift by the width or more leaves nothing, or the
sign.
"""

from __future__ import annotations

from functools import partial, reduce
from typing import Final

from ouroboros._ouro import Expr, Exprs

CONST: Final = "const"
VAR: Final = "var"

_TABLE: Final = Exprs()

const = _TABLE.const
var = _TABLE.var
TRUE: Final = const(1, 1)
FALSE: Final = const(0, 1)

add = partial(_TABLE.binary, "add")
sub = partial(_TABLE.binary, "sub")
mul = partial(_TABLE.binary, "mul")
and_ = partial(_TABLE.binary, "and")
or_ = partial(_TABLE.binary, "or")
xor = partial(_TABLE.binary, "xor")
shl = partial(_TABLE.binary, "shl")
lshr = partial(_TABLE.binary, "lshr")
ashr = partial(_TABLE.binary, "ashr")
udiv = partial(_TABLE.binary, "udiv")
urem = partial(_TABLE.binary, "urem")
eq = partial(_TABLE.binary, "eq")
ult = partial(_TABLE.binary, "ult")
slt = partial(_TABLE.binary, "slt")
not_ = _TABLE.not_
neg = _TABLE.neg
ite = _TABLE.ite
extract = _TABLE.extract
concat = _TABLE.concat
zext = _TABLE.zext
sext = _TABLE.sext

post_order = _TABLE.post_order
evaluate = _TABLE.evaluate
known_bits = _TABLE.known_bits
unknowns = _TABLE.unknowns
guess = _TABLE.guess
is_ruled_out = _TABLE.is_ruled_out
search = _TABLE.search


def ne(a: Expr, b: Expr) -> Expr:
    return not_(eq(a, b))


def ule(a: Expr, b: Expr) -> Expr:
    return not_(ult(b, a))


def sle(a: Expr, b: Expr) -> Expr:
    return not_(slt(b, a))


def joined(parts: tuple[Expr, ...]) -> Expr:
    """The parts side by side, the highest first: `concat` of each with what is before it."""
    return reduce(concat, parts)


def bytes_of(a: Expr) -> tuple[Expr, ...]:
    """The bytes of `a`, the lowest first."""
    return tuple(extract(a, 8 * index, 8) for index in range(a.width // 8))
