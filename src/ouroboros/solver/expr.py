"""Bit-vector expressions.

An expression is immutable and shared: building the same one twice gives the
same object, so equality is identity and a dictionary keyed by expression is
cheap. Simplification happens as an expression is built. A truth value is a
one-bit vector.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from itertools import count
from typing import Any, Final

CONST: Final = "const"
VAR: Final = "var"
COMMUTATIVE: Final = frozenset({"add", "mul", "and", "or", "xor", "eq"})


class Expr:
    """One node. `value` holds a constant's number, a variable's name or a slice's low bit."""

    __slots__ = ("args", "names", "number", "op", "value", "width")

    def __init__(
        self, op: str, width: int, args: tuple[Expr, ...], value: int | str | None, number: int
    ) -> None:
        self.op = op
        self.width = width
        self.args = args
        self.value = value
        self.number = number
        names: frozenset[str] = frozenset((value,)) if isinstance(value, str) else frozenset()
        for arg in args:
            names |= arg.names
        # The unknowns this expression is made from.
        self.names = names

    @property
    def is_const(self) -> bool:
        return self.op == CONST

    @property
    def const(self) -> int:
        assert isinstance(self.value, int)
        return self.value

    def __repr__(self) -> str:
        if self.op == CONST:
            return f"{self.value:#x}:{self.width}"
        if self.op == VAR:
            return f"{self.value}:{self.width}"
        inner = ", ".join(map(repr, self.args))
        extra = "" if self.value is None else f", {self.value}"
        return f"{self.op}({inner}{extra})"


_TABLE: dict[tuple[object, ...], Expr] = {}
# Numbers are never handed out twice, so an expression kept across `forget` stays distinct.
_NUMBERS = count()


def _make(op: str, width: int, args: tuple[Expr, ...] = (), value: int | str | None = None) -> Expr:
    key = (op, width, value, *(arg.number for arg in args))
    found = _TABLE.get(key)
    if found is None:
        found = Expr(op, width, args, value, next(_NUMBERS))
        _TABLE[key] = found
    return found


def forget() -> None:
    """Drop every shared expression. For use between functions, to keep memory flat."""
    _TABLE.clear()
    for kept in _KEPT:
        kept.clear()
    for kept in (TRUE, FALSE):
        _TABLE[(CONST, 1, kept.value)] = kept


def mask(width: int) -> int:
    return (1 << width) - 1


def signed(value: int, width: int) -> int:
    return value - (1 << width) if value >> (width - 1) & 1 else value


def const(value: int, width: int) -> Expr:
    return _make(CONST, width, value=value & mask(width))


def var(name: str, width: int) -> Expr:
    return _make(VAR, width, value=name)


TRUE: Final = const(1, 1)
FALSE: Final = const(0, 1)


def _udiv(a: int, b: int, width: int) -> int:
    return mask(width) if b == 0 else a // b


def _urem(a: int, b: int, width: int) -> int:
    return a if b == 0 else a % b


def _ashr(a: int, b: int, width: int) -> int:
    return (signed(a, width) >> min(b, width)) & mask(width)


# What each two-operand operation computes on numbers of one width.
FOLD: Final[dict[str, Callable[[int, int, int], int]]] = {
    "add": lambda a, b, w: a + b,
    "sub": lambda a, b, w: a - b,
    "mul": lambda a, b, w: a * b,
    "and": lambda a, b, w: a & b,
    "or": lambda a, b, w: a | b,
    "xor": lambda a, b, w: a ^ b,
    "shl": lambda a, b, w: a << b if b < w else 0,
    "lshr": lambda a, b, w: a >> b if b < w else 0,
    "ashr": _ashr,
    "udiv": _udiv,
    "urem": _urem,
    "eq": lambda a, b, w: int(a == b),
    "ult": lambda a, b, w: int(a < b),
    "slt": lambda a, b, w: int(signed(a, w) < signed(b, w)),
}
TRUTH: Final = frozenset({"eq", "ult", "slt"})


def _binary(op: str, a: Expr, b: Expr) -> Expr:
    assert a.width == b.width, (op, a, b)
    width = a.width
    out = 1 if op in TRUTH else width
    if a.is_const and b.is_const:
        return const(FOLD[op](a.const, b.const, width), out)
    if op in COMMUTATIVE and (a.is_const or (not b.is_const and a.number > b.number)):
        # Constants go second, and the rest in one fixed order, so equal things look equal.
        a, b = b, a
    full = mask(width)
    if b.is_const:
        k = b.const
        if k == 0:
            if op in ("add", "sub", "or", "xor", "shl", "lshr", "ashr"):
                return a
            if op in ("mul", "and"):
                return b
            if op == "ult":
                return FALSE
        if k == full and op == "and":
            return a
        if k == full and op == "or":
            return b
        if k == 1 and op in ("mul", "udiv"):
            return a
        if k >= width and op in ("shl", "lshr"):
            return const(0, width)
        if op == "sub":
            return _binary("add", a, const(-k, width))
        if op == "add" and a.op == "add" and a.args[1].is_const:
            return _binary("add", a.args[0], const(a.args[1].const + k, width))
        if op == "eq" and width == 1:
            return a if k else not_(a)
    if a is b:
        if op in ("and", "or"):
            return a
        if op in ("xor", "sub", "ult", "slt", "urem"):
            return const(0, out)
        if op == "eq":
            return TRUE
    return _make(op, out, (a, b))


def add(a: Expr, b: Expr) -> Expr:
    return _binary("add", a, b)


def sub(a: Expr, b: Expr) -> Expr:
    return _binary("sub", a, b)


def mul(a: Expr, b: Expr) -> Expr:
    return _binary("mul", a, b)


def and_(a: Expr, b: Expr) -> Expr:
    return _binary("and", a, b)


def or_(a: Expr, b: Expr) -> Expr:
    return _binary("or", a, b)


def xor(a: Expr, b: Expr) -> Expr:
    return _binary("xor", a, b)


def shl(a: Expr, b: Expr) -> Expr:
    return _binary("shl", a, b)


def lshr(a: Expr, b: Expr) -> Expr:
    return _binary("lshr", a, b)


def ashr(a: Expr, b: Expr) -> Expr:
    return _binary("ashr", a, b)


def udiv(a: Expr, b: Expr) -> Expr:
    """Unsigned division. Dividing by zero gives all ones, as SMT-LIB defines it."""
    return _binary("udiv", a, b)


def urem(a: Expr, b: Expr) -> Expr:
    """Unsigned remainder. A zero divisor gives the dividend."""
    return _binary("urem", a, b)


def eq(a: Expr, b: Expr) -> Expr:
    return _binary("eq", a, b)


def ult(a: Expr, b: Expr) -> Expr:
    return _binary("ult", a, b)


def slt(a: Expr, b: Expr) -> Expr:
    return _binary("slt", a, b)


def not_(a: Expr) -> Expr:
    if a.is_const:
        return const(~a.const, a.width)
    if a.op == "not":
        return a.args[0]
    return _make("not", a.width, (a,))


def neg(a: Expr) -> Expr:
    return sub(const(0, a.width), a) if a.is_const else add(not_(a), const(1, a.width))


def ne(a: Expr, b: Expr) -> Expr:
    return not_(eq(a, b))


def ule(a: Expr, b: Expr) -> Expr:
    return not_(ult(b, a))


def sle(a: Expr, b: Expr) -> Expr:
    return not_(slt(b, a))


def ite(test: Expr, then: Expr, other: Expr) -> Expr:
    assert test.width == 1 and then.width == other.width
    if test.is_const:
        return then if test.const else other
    if then is other:
        return then
    if then.width == 1 and then.is_const and other.is_const:
        return test if then.const else not_(test)
    return _make("ite", then.width, (test, then, other))


def extract(a: Expr, low: int, width: int) -> Expr:
    """The `width` bits of `a` from bit `low` up."""
    assert low >= 0 and low + width <= a.width and width > 0, (a, low, width)
    if width == a.width:
        return a
    if a.is_const:
        return const(a.const >> low, width)
    if a.op == "extract":
        assert isinstance(a.value, int)
        return extract(a.args[0], a.value + low, width)
    if a.op == "concat":
        high, lower = a.args
        if low + width <= lower.width:
            return extract(lower, low, width)
        if low >= lower.width:
            return extract(high, low - lower.width, width)
    if a.op in ("zext", "sext") and low + width <= a.args[0].width:
        return extract(a.args[0], low, width)
    return _make("extract", width, (a,), low)


def concat(high: Expr, low: Expr) -> Expr:
    if high.is_const and low.is_const:
        return const(high.const << low.width | low.const, high.width + low.width)
    if high.op == "extract" and low.op == "extract" and high.args[0] is low.args[0]:
        # Two neighbouring slices of one value are one slice.
        assert isinstance(high.value, int) and isinstance(low.value, int)
        if high.value == low.value + low.width:
            return extract(low.args[0], low.value, high.width + low.width)
    if high.op == "extract" and high.value == low.width and high.args[0] is low:
        return extract(low, 0, high.width + low.width)
    return _make("concat", high.width + low.width, (high, low))


# Dictionaries that keep what was built of expressions, by what it was built from.
# Building it again would make no node, since every node it made stays in the table
# until `forget`, so what is kept is what would be built, and the numbers handed out
# later are the same. `forget` empties them with the table.
_KEPT: list[dict[Any, Any]] = []


def kept_builds() -> dict[Any, Any]:
    """A dictionary for what a function built of expressions, emptied by `forget`."""
    found: dict[Any, Any] = {}
    _KEPT.append(found)
    return found


_JOINED: dict[tuple[Expr, ...], Expr] = kept_builds()
_SPLIT: dict[Expr, tuple[Expr, ...]] = kept_builds()


def joined(parts: tuple[Expr, ...]) -> Expr:
    """The parts side by side, the highest first: `concat` of each with what is before it."""
    found = _JOINED.get(parts)
    if found is None:
        found = parts[0]
        for part in parts[1:]:
            found = concat(found, part)
        _JOINED[parts] = found
    return found


def bytes_of(a: Expr) -> tuple[Expr, ...]:
    """The bytes of `a`, the lowest first."""
    found = _SPLIT.get(a)
    if found is None:
        found = tuple(extract(a, 8 * index, 8) for index in range(a.width // 8))
        _SPLIT[a] = found
    return found


def zext(a: Expr, width: int) -> Expr:
    assert width >= a.width
    if width == a.width:
        return a
    return const(a.const, width) if a.is_const else _make("zext", width, (a,))


def sext(a: Expr, width: int) -> Expr:
    assert width >= a.width
    if width == a.width:
        return a
    return const(signed(a.const, a.width), width) if a.is_const else _make("sext", width, (a,))


def all_of(tests: list[Expr]) -> Expr:
    found = TRUE
    for test in tests:
        found = and_(found, test)
    return found


def post_order(roots: list[Expr]) -> list[Expr]:
    """Every node under `roots`, each after its operands, without recursion."""
    seen: set[int] = set()
    order: list[Expr] = []
    stack: list[tuple[Expr, bool]] = [(root, False) for root in reversed(roots)]
    while stack:
        node, done = stack.pop()
        if done:
            order.append(node)
        elif node.number not in seen:
            seen.add(node.number)
            stack.append((node, True))
            stack.extend((arg, False) for arg in node.args)
    return order


def evaluate(roots: list[Expr], model: Mapping[str, int]) -> list[int]:
    """The value of each root when every unknown has the value `model` gives it, or zero."""
    values: dict[int, int] = {}
    for node in post_order(roots):
        got = [values[arg.number] for arg in node.args]
        width = node.width
        if node.op == CONST:
            value = node.const
        elif node.op == VAR:
            assert isinstance(node.value, str)
            value = model.get(node.value, 0)
        elif node.op in FOLD:
            value = FOLD[node.op](got[0], got[1], node.args[0].width)
        elif node.op == "not":
            value = ~got[0]
        elif node.op == "ite":
            value = got[1] if got[0] else got[2]
        elif node.op == "extract":
            assert isinstance(node.value, int)
            value = got[0] >> node.value
        elif node.op == "concat":
            value = got[0] << node.args[1].width | got[1]
        elif node.op == "zext":
            value = got[0]
        elif node.op == "sext":
            value = signed(got[0], node.args[0].width)
        else:
            raise ValueError(node.op)
        values[node.number] = value & mask(width)
    return [values[root.number] for root in roots]
