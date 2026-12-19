"""What each p-code operation computes, as a bit-vector expression."""

from __future__ import annotations

from collections.abc import Sequence

from ouroboros.emulation import floating
from ouroboros.sleigh.types import OPCODE_NUMBERS as OP
from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr


def _amount(by: Expr, width: int) -> Expr:
    """A shift amount as wide as the value shifted; anything too big becomes the width."""
    if by.width <= width:
        return E.zext(by, width)
    big = E.ult(E.const(width, by.width), by)
    return E.ite(big, E.const(width, width), E.extract(by, 0, width))


def _top(a: Expr) -> Expr:
    return E.extract(a, a.width - 1, 1)


def _magnitude(a: Expr) -> Expr:
    return E.ite(_top(a), E.neg(a), a)


def _signed_divide(a: Expr, b: Expr, remainder: bool) -> Expr:
    """Division that rounds toward zero; the remainder takes the dividend's sign."""
    if remainder:
        found = E.urem(_magnitude(a), _magnitude(b))
        return E.ite(_top(a), E.neg(found), found)
    found = E.udiv(_magnitude(a), _magnitude(b))
    return E.ite(E.xor(_top(a), _top(b)), E.neg(found), found)


_COUNTED: dict[tuple[Expr, int], Expr] = E.kept_builds()


def _count_ones(a: Expr, width: int) -> Expr:
    total = _COUNTED.get((a, width))
    if total is None:
        total = E.const(0, width)
        for at in range(a.width):
            total = E.add(total, E.zext(E.extract(a, at, 1), width))
        _COUNTED[a, width] = total
    return total


def _leading_zeros(a: Expr, width: int) -> Expr:
    found = E.const(a.width, width)
    for at in range(a.width):
        found = E.ite(E.extract(a, at, 1), E.const(a.width - 1 - at, width), found)
    return found


# What `compute` gave, by the operation, the width and the values. A walk
# computes the same operation of the same values many times over.
_COMPUTED: dict[tuple[object, ...], Expr | None] = E.kept_builds()


def compute(code: int, args: Sequence[Expr], width: int) -> Expr | None:
    """The result of operation `code`, `width` bits wide, or None when it is not modelled."""
    key = (code, width, *args)
    if key in _COMPUTED:
        return _COMPUTED[key]
    found = _compute(code, args, width)
    _COMPUTED[key] = found
    return found


def _compute(code: int, args: Sequence[Expr], width: int) -> Expr | None:
    name = _NAMES[code]
    a = args[0]
    if name in floating.NAMES:
        # Floating point is computed on numbers only; with an unknown in it, it is unknown.
        if not all(arg.is_const for arg in args):
            return None
        bits = floating.operate(
            name, [arg.const for arg in args], [arg.width // 8 for arg in args], width // 8
        )
        return None if bits is None else E.const(bits, width)
    if name in _TWO:
        b = args[1]
        if name in ("INT_LEFT", "INT_RIGHT", "INT_SRIGHT"):
            b = _amount(b, a.width)
        return _fit(_TWO[name](a, b), width)
    if name in ("COPY", "INT_ZEXT"):
        return _fit(a, width)
    if name == "INT_SEXT":
        return E.sext(a, width)
    if name == "INT_2COMP":
        return E.neg(a)
    if name == "INT_NEGATE":
        return E.not_(a)
    if name == "BOOL_NEGATE":
        return E.xor(a, E.const(1, a.width))
    if name == "POPCOUNT":
        return _count_ones(a, width)
    if name == "LZCOUNT":
        return _leading_zeros(a, width)
    if name == "PIECE":
        return E.concat(a, args[1])
    if name == "SUBPIECE":
        low = 8 * args[1].const
        if low >= a.width:
            return E.const(0, width)
        return _fit(E.extract(a, low, min(width, a.width - low)), width)
    return None


def _fit(a: Expr, width: int) -> Expr:
    return E.zext(a, width) if a.width <= width else E.extract(a, 0, width)


def _low(a: Expr) -> Expr:
    return E.and_(a, E.const(1, a.width))


def _carry(a: Expr, b: Expr) -> Expr:
    wide = a.width + 1
    return E.extract(E.add(E.zext(a, wide), E.zext(b, wide)), a.width, 1)


def _signed_carry(a: Expr, b: Expr) -> Expr:
    total = E.add(a, b)
    return _top(E.and_(E.xor(a, total), E.xor(b, total)))


def _signed_borrow(a: Expr, b: Expr) -> Expr:
    total = E.sub(a, b)
    return _top(E.and_(E.xor(a, b), E.xor(a, total)))


_NAMES = {number: name for name, number in OP.items()}
_TWO = {
    "INT_ADD": E.add,
    "INT_SUB": E.sub,
    "INT_MULT": E.mul,
    "INT_AND": E.and_,
    "INT_OR": E.or_,
    "INT_XOR": E.xor,
    "INT_LEFT": E.shl,
    "INT_RIGHT": E.lshr,
    "INT_SRIGHT": E.ashr,
    "INT_DIV": E.udiv,
    "INT_REM": E.urem,
    "INT_SDIV": lambda a, b: _signed_divide(a, b, False),
    "INT_SREM": lambda a, b: _signed_divide(a, b, True),
    "INT_EQUAL": E.eq,
    "INT_NOTEQUAL": E.ne,
    "INT_LESS": E.ult,
    "INT_LESSEQUAL": E.ule,
    "INT_SLESS": E.slt,
    "INT_SLESSEQUAL": E.sle,
    "INT_CARRY": _carry,
    "INT_SCARRY": _signed_carry,
    "INT_SBORROW": _signed_borrow,
    # A truth value is its lowest bit, whatever else a register happened to hold.
    "BOOL_AND": lambda a, b: _low(E.and_(a, b)),
    "BOOL_OR": lambda a, b: _low(E.or_(a, b)),
    "BOOL_XOR": lambda a, b: _low(E.xor(a, b)),
}
