"""Shifts joined that move every bit of a number to another place in it: a rotation, of two that
go opposite ways by counts that add up to its width, and a byte swap.
"""

from __future__ import annotations

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import SSAValue

from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.expressions import drop, number, placed, replaced, same

# The other way round.
TURNED = {"rotl": "rotr", "rotr": "rotl"}


def keeps(cast: clike.CastOp, bits: int) -> bool:
    """Whether a cast of a whole number keeps what it is modulo `bits`, a power of two:
    it is to a whole number of as many bits as `bits` needs, or more."""
    kind = cast.result.type
    whole = isinstance(kind, clike.IntType) and isinstance(cast.operand.type, clike.IntType)
    return whole and (1 << kind.bits.data) % bits == 0


def residue(value: SSAValue, bits: int) -> tuple[SSAValue, int]:
    """`value` modulo `bits`, a power of two, as plus or minus what is left of it with the
    masks, casts, negations and subtractions from a multiple of `bits` taken off that
    keep it so: `-n & 31` and `32 - n` are both minus `n` modulo 32."""
    sign = 1
    while True:
        op = value.owner
        if isinstance(op, clike.UnaryOp) and op.op.data == "-":
            value, sign = op.operand, -sign
        elif isinstance(op, clike.CastOp) and keeps(op, bits):
            value = op.operand
        elif not isinstance(op, clike.BinaryOp):
            return value, sign
        elif op.op.data == "&" and (mask := number(op.rhs)) is not None and keeps_mask(mask, bits):
            value = op.lhs
        elif op.op.data == "-" and (whole := number(op.lhs)) is not None and whole % bits == 0:
            value, sign = op.rhs, -sign
        else:
            return value, sign


def keeps_mask(mask: int, bits: int) -> bool:
    """Whether `x & mask` is `x` modulo `bits`, a power of two: the mask's lowest bits,
    as many as `bits` needs, are all ones."""
    return (mask + 1) % bits == 0


def rotation(op: clike.BinaryOp) -> None:
    """`(x << n) | (x >> (32 - n))` as `rotl32(x, n)`, and the other ways compilers and
    people write it, which `turn` names. Where a count is the width or more, or less
    than 0, C gives the shifts no meaning, so a rotation is a meaning they may take; a
    count masked into range makes them one."""
    left, right = op.lhs.owner, op.rhs.owner
    if (
        op.op.data != "|"
        or not isinstance(left, clike.BinaryOp)
        or not isinstance(right, clike.BinaryOp)
    ):
        return
    first = left.op.data
    if first == ">>":
        left, right = right, left
    if (left.op.data, right.op.data) != ("<<", ">>"):
        return
    x, kind = left.lhs, left.lhs.type
    if not isinstance(kind, clike.IntType) or kind.signed.data or kind.bits.data not in (32, 64):
        return
    if not same(x, right.lhs) or {left.result.type, right.result.type, op.result.type} != {kind}:
        return
    found = turn(left, right, first, kind.bits.data)
    if found is None:
        return
    made = cs.applied(found[0], [x, found[1]], kind)
    placed(made, op)
    replaced(op, made.result, list(op.operands))


def turn(
    left: clike.BinaryOp, right: clike.BinaryOp, first: str, width: int
) -> tuple[str, SSAValue] | None:
    """The way and the count of the rotation that `left`, a `<<`, and `right`, a `>>`,
    of one number of `width` bits make, where `first` is the one written first: counts
    that are numbers adding up to the width, turning the way the first shift does, by
    its count; or each count plus or minus one number modulo the width, turning the way
    the shift by that number goes."""
    a, b = number(left.rhs), number(right.rhs)
    if a is not None and b is not None:
        if (a + b) % width:
            return None
        return ("rotl", left.rhs) if first == "<<" else ("rotr", right.rhs)
    n, sign = residue(left.rhs, width)
    m, other = residue(right.rhs, width)
    if sign != -other or not same(n, m):
        return None
    return ("rotl" if sign == 1 else "rotr"), n


# For each bit of a number, lowest first, the bit of another number it is, or None
# for a bit that is always 0.
Moved = list[int | None]


def moved(value: SSAValue) -> tuple[SSAValue, Moved] | None:
    """Where each bit of a whole number comes from: where it is one number moved by
    shifts and masks by numbers, casts between whole numbers, and `|`, `^` or `+` of
    parts that have no bit set in common, that number, and its bits as `Moved` says;
    otherwise the value itself, a number of its own. None for an operator C works out in
    another type than the one it gives, whose value its bits do not say."""
    kind, op = value.type, value.owner
    assert isinstance(kind, clike.IntType)
    found = None
    if isinstance(op, clike.CastOp) and isinstance(inner := op.operand.type, clike.IntType):
        inside = moved(op.operand)
        found = None if inside is None else (inside[0], widened(inside[1], inner, kind))
    elif isinstance(op, clike.BinaryOp) and exact(op):
        found = parts(op, kind)
    elif isinstance(op, clike.BinaryOp | clike.UnaryOp | clike.SelectOp):
        return None
    return found or (value, list(range(kind.bits.data)))


def exact(op: clike.BinaryOp) -> bool:
    """Whether C works a whole-number operator out in the type it gives, as it does where
    that type is an `int`'s width or more and its sides have it, but for a shift's count."""
    kind = op.result.type
    if not isinstance(kind, clike.IntType) or kind.bits.data < 32 or op.lhs.type != kind:
        return False
    return op.op.data in ("<<", ">>") or op.rhs.type == kind


def parts(op: clike.BinaryOp, kind: clike.IntType) -> tuple[SSAValue, Moved] | None:
    """The bits of `|`, `^` or `+` of two numbers moved from one, or of one number moved
    by a mask or a shift by a number."""
    symbol = op.op.data
    if symbol in ("|", "^", "+"):
        return joined(moved(op.lhs), moved(op.rhs))
    found, by = moved(op.lhs), number(op.rhs)
    if symbol not in ("&", "<<", ">>") or found is None or by is None:
        return None
    bits = shifted(symbol, by, found[1], kind)
    return None if bits is None else (found[0], bits)


def joined(
    a: tuple[SSAValue, Moved] | None, b: tuple[SSAValue, Moved] | None
) -> tuple[SSAValue, Moved] | None:
    """The bits of `|`, `^` or `+` of two numbers moved from one, where no bit is set in
    both, as then each of the three gives the bits of either."""
    if a is None or b is None or not same(a[0], b[0]):
        return None
    pairs = list(zip(a[1], b[1], strict=True))
    if any(p is not None and q is not None for p, q in pairs):
        return None
    return a[0], [q if p is None else p for p, q in pairs]


def shifted(symbol: str, by: int, bits: Moved, kind: clike.IntType) -> Moved | None:
    """`bits` after `& by`, `<< by` or `>> by` in `kind`; None for a shift by more than
    the width, which C gives no meaning."""
    width = kind.bits.data
    if symbol == "&":
        return [bit if by >> at & 1 else None for at, bit in enumerate(bits)]
    if not 0 <= by < width:
        return None
    if symbol == "<<":
        return ([None] * by + bits)[:width]
    return bits[by:] + [bits[-1] if kind.signed.data else None] * by


def widened(bits: Moved, inner: clike.IntType, kind: clike.IntType) -> Moved:
    """`bits`, of a number of type `inner`, converted to `kind`: cut, or widened with
    copies of the sign where `inner` is signed and zeros where it is not."""
    width = kind.bits.data
    if width <= len(bits):
        return bits[:width]
    return bits + [bits[-1] if inner.signed.data else None] * (width - len(bits))


def byte_swap(op: clike.BinaryOp | clike.CastOp) -> bool:
    """`(x >> 24) | ((x >> 8) & 0xff00) | ((x << 8) & 0xff0000) | (x << 24)` as
    `bswap32(x)`: each byte of an unsigned number of 16, 32 or 64 bits moved to the
    other end, by any shifts and masks, as people write it and as x86's `bswap` and
    AArch64's `rev` are lifted. One of 16 bits is worked out in an `int`, and so is
    found at the cast back to 16 bits. A wider number with the bytes of its low part
    swapped is cast to the swap's type first."""
    kind = op.result.type
    if not isinstance(kind, clike.IntType) or kind.signed.data:
        return False
    width = kind.bits.data
    found = moved(op.result)
    if width not in (16, 32, 64) or found is None:
        return False
    x, bits = found
    if bits != [(width // 8 - 1 - at // 8) * 8 + at % 8 for at in range(width)]:
        return False
    if x.type != kind:
        cast = clike.CastOp(operands=[x], result_types=[kind])
        placed(cast, op)
        x = cast.result
    made = cs.applied("bswap", [x], kind)
    placed(made, op)
    replaced(op, made.result, list(op.operands))
    return True


def counted(op: cs.ApplyOp) -> None:
    """A rotation by its count with what `residue` takes off taken off, and turned the
    other way where that was a negation: `rotr32(x, -n & 31)` is `rotl32(x, n)`."""
    x, count = op.arguments
    kind = x.type
    assert isinstance(kind, clike.IntType)
    n, sign = residue(count, kind.bits.data)
    if n is count:
        return
    op.operands[1] = n
    if sign == -1:
        op.properties["abstraction"] = StringAttr(TURNED[op.abstraction.data])
    drop(count)
