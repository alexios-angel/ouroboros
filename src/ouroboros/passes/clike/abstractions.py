"""The abstractions of the `cs` dialect, found in a function raised to C.

A choice between two numbers by their order is their `min` or `max`, a `min` of a `max`
of numbers is a `clamp`, and a choice between a number and its negation by its sign is
its `abs`; a variable given a number only where the number is the larger of the two, or
the smaller, is given their `max` or `min`; two shifts of one number, one each way, whose
counts add up to its width, are a rotation; and a value kept in a variable while one
place takes another's and then is given back is a `swap`. The counts of ones and of
leading zeros that p-code has and C has not are `popcount` and `clz`, and so are a sum of
the counts of the ones of each byte of a number, and a loop that takes the lowest one off
a number and counts it until none is left. A loop that walks the bits of a number to its
highest one, or to its lowest, as x86's `bsr` and `bsf` are lifted, is the number of that
bit, from the count of its leading zeros, or of its trailing zeros, `ctz`. Each is put
where the C that did its work was, and nothing it rests on is guessed: a rewrite holds
for every input C gives a meaning to. A local array given its first values by stores
before anything else is done with it is declared with them: as text, as zeros, or as a
list of the values of its first elements.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from itertools import chain
from typing import Any, NamedTuple, TypeGuard, cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike, cs
from ouroboros.dialects.clike import CODE
from ouroboros.passes.c.casts import implied
from ouroboros.passes.clike.copies import fold
from ouroboros.passes.clike.counted import binary, load, put, read_later, walks
from ouroboros.passes.clike.effects import effects
from ouroboros.passes.clike.expressions import (
    bits,
    drop,
    expression,
    handed_on,
    number,
    reads,
    same,
    size_of,
    tree,
    variable,
)
from ouroboros.passes.clike.fills import filled, numbers_read
from ouroboros.passes.clike.numbers import fit
from ouroboros.passes.clike.operators import dereferenced
from ouroboros.passes.clike.signatures import takes, typed
from ouroboros.passes.clike.statements import (
    assignment,
    away,
    holds_statements,
    statement_blocks,
    work_of,
)
from ouroboros.passes.context import FunctionContext

# The comparisons a choice of the smaller or the larger is made by, and whether each,
# true, says its left side is the smaller.
SMALLER = {"<": True, "<=": True, ">": False, ">=": False}
# The other way round.
TURNED = {"rotl": "rotr", "rotr": "rotl"}
# The counts of p-code that C has no operator for, and the abstraction each is.
COUNTS = {"POPCOUNT": "popcount", "LZCOUNT": "clz"}
# An abstraction found, and the values it is of.
Found = tuple[str, list[SSAValue]] | None


def placed(made: Operation, before: Operation) -> None:
    """`made` put right before `before`, in its block."""
    block = before.parent_block()
    assert block is not None
    block.insert_op_before(made, before)


def replaced(op: Operation, made: SSAValue, old: list[SSAValue]) -> None:
    """`made` read where what `op` gives was, and `op` and what only it read taken away."""
    op.results[0].replace_all_uses_with(made)
    Rewriter.erase_op(op)
    for value in old:
        drop(value)


def peeled(then: SSAValue, otherwise: SSAValue) -> tuple[SSAValue, SSAValue, list[clike.CastOp]]:
    """The arms of a choice with the casts they share taken off, the outermost first:
    `t ? (T)a : (T)b` is `(T)(t ? a : b)` where `a` and `b` are of one type."""
    casts: list[clike.CastOp] = []
    x, y = then.owner, otherwise.owner
    while isinstance(x, clike.CastOp) and isinstance(y, clike.CastOp):
        if x.result.type != y.result.type or x.operand.type != y.operand.type:
            break
        if x.properties != y.properties:
            break
        casts.append(x)
        then, otherwise = x.operand, y.operand
        x, y = then.owner, otherwise.owner
    return then, otherwise, casts


def recast(value: SSAValue, casts: list[clike.CastOp], before: clike.SelectOp) -> SSAValue:
    """`value` cast again as `casts` cast it, each cast made right before the choice
    `before`, and to its type by a cast C makes anyway where that is another."""
    for old in reversed(casts):
        made = clike.CastOp(
            operands=[value], properties=dict(old.properties), result_types=[old.result.type]
        )
        placed(made, before)
        value = made.result
    if value.type != before.result.type:
        implicit = {"implicit": IntAttr(1)}
        made = clike.CastOp(
            operands=[value], properties=implicit, result_types=[before.result.type]
        )
        placed(made, before)
        value = made.result
    return value


def set_as(select: clike.SelectOp) -> Attribute | None:
    """The type of the place a choice is set to and to nothing else, which C converts it
    to."""
    use = select.result.get_unique_use()
    user = None if use is None else use.operation
    return clike.held(user.place) if isinstance(user, clike.AssignOp) else None


def extreme(test: clike.BinaryOp, then: SSAValue, otherwise: SSAValue) -> Found:
    """`a < b ? a : b` as `min(a, b)` and `a <= b ? b : a` as `max(a, b)`, and so on for
    each comparison: where the two are equal, either is the value."""
    a, b = test.lhs, test.rhs
    kind = a.type
    if not isinstance(kind, clike.IntType) or kind.bits.data == 1 or b.type != kind:
        return None
    smaller = SMALLER[test.op.data]
    if same(then, a) and same(otherwise, b):
        return "min" if smaller else "max", [then, otherwise]
    if same(then, b) and same(otherwise, a):
        return "max" if smaller else "min", [otherwise, then]
    return None


def set_if(branch: clike.IfOp) -> clike.AssignOp | None:
    """For `if (t) m = v;`, with no `else`, the assignment of the variable `m`."""
    if any(block.ops for block in branch.otherwise.blocks):
        return None
    statements = [op for block in branch.then.blocks for op in block.ops]
    found = assignment(statements[0]) if len(statements) == 1 else None
    return found if found is not None and variable(found.place) else None


def kept_extreme(branch: clike.IfOp) -> tuple[clike.AssignOp, str] | None:
    """For `if (v > m) m = v;` and the like, the assignment and `max` or `min`: the test
    compares a read of `m` with `v`, or with `v` cast to `m`'s type, as setting `m`
    converts it. That `v` is worked out alike in both says it has no effect."""
    assign = set_if(branch)
    test = expression(branch.cond)
    if assign is None or not isinstance(test, clike.BinaryOp) or test.op.data not in SMALLER:
        return None
    others = [side for side in (test.lhs, test.rhs) if not reads(side, assign.place)]
    if len(others) != 1:
        return None
    other = others[0]
    cut = other.owner
    plain = same(other, assign.value)
    if not plain and not (isinstance(cut, clike.CastOp) and same(cut.operand, assign.value)):
        return None
    found = extreme(test, other, test.rhs if other is test.lhs else test.lhs)
    return None if found is None else (assign, found[0])


def extreme_kept(branch: clike.IfOp) -> None:
    """`if (v > m) m = v;` as `m = max(m, v);`, `v` cast to `m`'s type where it is
    another, and so on for each comparison and for `min`."""
    found = kept_extreme(branch)
    if found is None:
        return
    assign, name = found
    place = assign.place
    read = clike.ReadOp(operands=[place], result_types=[clike.held(place)])
    placed(read, assign)
    value = assign.value
    if value.type != clike.held(place):
        cast = clike.CastOp(operands=[value], result_types=[clike.held(place)])
        placed(cast, assign)
        value = cast.result
    made = cs.applied(name, [read.result, value], clike.held(place))
    placed(made, assign)
    assign.set_operands([place, made.result])
    statement = assign.parent_op()
    assert statement is not None
    statement.detach()
    placed(statement, branch)
    Rewriter.erase_op(branch)


def kept_before(value: SSAValue) -> clike.AssignOp | None:
    """The `t = e;` right before the statement that reads `value`, a variable `t`, and that
    changes nothing before it has."""
    read = value.owner
    statement = read.parent_op() if isinstance(read, clike.ReadOp) else None
    if not isinstance(statement, clike.ExprOp | clike.ReturnOp | clike.IfOp):
        return None
    top = expression(statement.regions[0])
    made = assignment(statement.prev_op)
    if (
        made is None
        or not variable(made.place)
        or made.place not in cast(clike.ReadOp, read).operands
    ):
        return None
    return None if effects(op for op in statement.regions[0].walk() if op is not top) else made


def negated_of(value: SSAValue) -> SSAValue | None:
    """The `x` that `value` is `-x` of, by itself or as a variable set to that right before."""
    kept = kept_before(value)
    negation = (value if kept is None else kept.value).owner
    minus = isinstance(negation, clike.UnaryOp) and negation.op.data == "-"
    return negation.operands[0] if minus and value.type == negation.operands[0].type else None


def absolute(test: clike.BinaryOp, then: SSAValue, otherwise: SSAValue) -> Found:
    """`x < 0 ? -x : x` and `-x < 0 ? x : -x` as `abs(x)`, where `x` is a signed number of
    an `int` or wider, so that `-x` is of its type."""
    kind = test.lhs.type
    if number(test.rhs) != 0 or not isinstance(kind, clike.IntType):
        return None
    if not kind.signed.data or kind.bits.data < 32:
        return None
    # The least number is its own negation, so either arm is right where a test of `-x` differs
    # from one of `x`.
    turned = negated_of(test.lhs)
    if SMALLER[test.op.data] is (turned is None):
        minus, plain = then, otherwise
    else:
        minus, plain = otherwise, then
    x = test.lhs if turned is None else turned
    negated = negated_of(minus)
    return ("abs", [plain]) if negated and same(negated, x) and same(plain, x) else None


def applied(found: tuple[str, list[SSAValue]], minus: bool, before: clike.SelectOp) -> SSAValue:
    """The abstraction found, or the negation of it, worked out right before a choice."""
    name, arguments = found
    made: Operation = cs.applied(name, arguments, arguments[0].type)
    placed(made, before)
    if minus:
        properties, kind = {"op": StringAttr("-")}, arguments[0].type
        made = clike.UnaryOp(operands=made.results, properties=properties, result_types=[kind])
        placed(made, before)
    return made.results[0]


def as_tested(arm: SSAValue, test: clike.BinaryOp) -> SSAValue:
    """The side of `test` that is `arm` cast, or else `arm`."""
    for side in (test.lhs, test.rhs):
        cut = side.owner
        if isinstance(cut, clike.CastOp) and same(cut.operand, arm):
            return side
    return arm


def cut_alike(
    test: clike.BinaryOp, arm: SSAValue, other: SSAValue
) -> tuple[clike.CastOp, SSAValue] | None:
    """For `x > 12 ? 12 : (uint8_t)x`, the cast and the 12 of the test, which gives the 12
    of the `other` arm when it is cast like that."""
    cast, constant = arm.owner, number(other)
    if not isinstance(cast, clike.CastOp) or constant is None:
        return None
    if not bits(cast.operand) >= bits(arm) > 1:
        return None
    for side in (test.lhs, test.rhs):
        held = number(side)
        if held is not None and side.type == cast.operand.type:
            return (cast, side) if (held - constant) % 2 ** bits(arm) == 0 else None
    return None


def chosen(select: clike.SelectOp) -> None:
    """A choice that is a `min`, a `max`, an `abs` or an `-abs`, as that, under the casts both
    its arms had. An arm may lack the cast its side of the test has where the choice is set to
    a place of that type, which casts it: `m = (int32_t)v <= m ? m : v;`."""
    test = select.cond.owner
    if not isinstance(test, clike.BinaryOp) or test.op.data not in SMALLER:
        return
    then, otherwise, casts = peeled(select.then, select.otherwise)
    if (cut := cut_alike(test, then, otherwise)) is not None:
        casts.append(cut[0])
        then, otherwise = cut[0].operand, cut[1]
    elif (cut := cut_alike(test, otherwise, then)) is not None:
        casts.append(cut[0])
        then, otherwise = cut[1], cut[0].operand
    outer = casts[0].result.type if casts else then.type
    if outer != select.result.type and set_as(select) is None:
        return
    if not casts and set_as(select) == test.lhs.type:
        then, otherwise = as_tested(then, test), as_tested(otherwise, test)
    found = extreme(test, then, otherwise) or absolute(test, then, otherwise)
    minus = found is None and (found := absolute(test, otherwise, then)) is not None
    if found is None:
        return
    kept = kept_before(test.lhs)
    made = applied(found, minus, select)
    replaced(select, recast(made, casts, select), list(select.operands))
    if kept is not None:
        unread(kept.place)


# A number kept between two others

# The other of `min` and `max`: a clamp is a `min` of a `max`, or a `max` of a `min`.
OTHER = {"min": "max", "max": "min"}


def with_number(op: cs.ApplyOp) -> tuple[SSAValue, SSAValue] | None:
    """For a `min` or a `max` of a value and a number, either way round, the value and
    the number."""
    first, second = op.arguments
    if number(second) is not None:
        return first, second
    return (second, first) if number(first) is not None else None


def clamped(op: cs.ApplyOp) -> None:
    """`min(max(x, lo), hi)` and `max(min(x, hi), lo)` as `clamp(x, lo, hi)`, where `lo`
    and `hi` are numbers and `lo` is at most `hi`, for which the two are one: C++'s
    `std::clamp` asks that, and the Linux kernel's `clamp` is the first."""
    outer = with_number(op)
    inner = None if outer is None else outer[0].owner
    wanted = OTHER[op.abstraction.data]
    if outer is None or not isinstance(inner, cs.ApplyOp) or inner.abstraction.data != wanted:
        return
    kept = with_number(inner)
    if kept is None:
        return
    low, high = (kept[1], outer[1]) if op.abstraction.data == "min" else (outer[1], kept[1])
    kind = cast(clike.IntType, op.result.type)
    held = (kind.bits.data, bool(kind.signed.data), 0)
    if fit(cast(int, number(low)), held) > fit(cast(int, number(high)), held):
        return
    made = cs.applied("clamp", [kept[0], low, high], kind)
    placed(made, op)
    replaced(op, made.result, list(op.operands))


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


def operated(op: clike.BinaryOp) -> None:
    """The abstraction an operator may be the top of: a byte swap, a count of the ones of
    each byte of a number, or a rotation."""
    if byte_swap(op):
        return
    if op.op.data == "+":
        bytes_counted(op)
    else:
        rotation(op)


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


def unsigned(value: SSAValue, before: Operation) -> SSAValue:
    """`value`, cast right before `before` to the unsigned number of its width where it is
    signed: the counts C23 and C++20 name take only unsigned numbers."""
    kind = value.type
    assert isinstance(kind, clike.IntType)
    if not kind.signed.data:
        return value
    made = clike.CastOp(operands=[value], result_types=[clike.IntType.of(kind.bits.data)])
    placed(made, before)
    return made.result


def count(op: clike.IntrinsicOp) -> None:
    """p-code's `POPCOUNT(x)` and `LZCOUNT(x)` as `popcount64(x)` and `clz64(x)`: the ones
    of `x`, and the zeros above its highest one, which are all of them where `x` is 0."""
    name = COUNTS.get(op.callee.data)
    if name is None or not isinstance(op.arguments[0].type, clike.IntType):
        return
    made = cs.applied(name, [unsigned(op.arguments[0], op)], op.result.type)
    placed(made, op)
    replaced(op, made.result, [])


def byte_of(value: SSAValue) -> tuple[SSAValue, int] | None:
    """`(uint8_t)(x >> 8 * k)` as `x` and `k`, and `(uint8_t)x` as `x` and 0."""
    cut = value.owner
    if not isinstance(cut, clike.CastOp) or cut.result.type != clike.IntType.of(8):
        return None
    shift = cut.operand.owner
    if not isinstance(shift, clike.BinaryOp) or shift.op.data != ">>":
        return cut.operand, 0
    by = number(shift.rhs)
    return (shift.lhs, by // 8) if by is not None and by % 8 == 0 else None


def summed(value: SSAValue) -> list[SSAValue]:
    """The terms of a sum: `a + b + c` is `a`, `b` and `c`."""
    op = value.owner
    if not isinstance(op, clike.BinaryOp) or op.op.data != "+":
        return [value]
    return [*summed(op.lhs), *summed(op.rhs)]


def counted_byte(term: SSAValue) -> tuple[SSAValue, int] | None:
    """`popcount8((uint8_t)(x >> 8 * k))` as `x` and `k`."""
    op = term.owner
    if not isinstance(op, cs.ApplyOp) or op.abstraction.data != "popcount":
        return None
    return byte_of(op.arguments[0])


def bytes_counted(op: clike.BinaryOp) -> None:
    """A sum of the ones of each byte of a number, which is how AArch64 counts the ones of
    a number (`cnt`, then `addv`), as the count of its ones: `popcount64(x)`. The sum is
    64 at most, so a type of 8 bits holds it as well as a wider one."""
    terms = summed(op.result)
    found = [pair for term in terms if (pair := counted_byte(term)) is not None]
    if len(found) != len(terms):
        return
    x = found[0][0]
    kind = x.type
    if not isinstance(kind, clike.IntType) or not all(same(y, x) for y, _ in found):
        return
    if sorted(k for _, k in found) != list(range(kind.bits.data // 8)):
        return
    made = cs.applied("popcount", [unsigned(x, op)], op.result.type)
    placed(made, op)
    replaced(op, made.result, list(op.operands))


def cleared(statement: Operation) -> SSAValue | None:
    """For `x &= x - 1;`, which takes the lowest one off `x`, the variable `x`."""
    assign = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    if (
        not isinstance(assign, clike.AssignOp)
        or assign.op.data != "&"
        or not variable(assign.place)
    ):
        return None
    minus = assign.value.owner
    if not isinstance(minus, clike.BinaryOp) or minus.op.data != "-" or number(minus.rhs) != 1:
        return None
    return assign.place if reads(minus.lhs, assign.place) else None


def stepped_up(statement: Operation) -> SSAValue | None:
    """For `n++;`, `++n;` or `n += 1;`, the variable `n`."""
    found = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    if not isinstance(found, clike.StepOp | clike.AssignOp) or found.op.data != "+":
        return None
    if isinstance(found, clike.AssignOp) and number(found.value) != 1:
        return None
    return found.place if variable(found.place) else None


def ones_of(loop: clike.WhileOp) -> tuple[SSAValue, SSAValue] | None:
    """For `while (x != 0) { x &= x - 1; n++; }`, its two statements either way round,
    `x` and `n`: a whole number read nowhere after the loop, and a count of a type of a
    byte or wider, which holds the 64 ones a number has at most."""
    statements = list(loop.body.block.ops)
    if len(statements) != 2:
        return None
    pairs = [(cleared(a), stepped_up(b)) for a, b in (statements, statements[::-1])]
    x, n = next(((x, n) for x, n in pairs if x is not None and n is not None), (None, None))
    test = expression(loop.cond)
    if x is None or n is None or x is n or not isinstance(test, clike.BinaryOp):
        return None
    if test.op.data != "!=" or number(test.rhs) != 0 or not reads(test.lhs, x):
        return None
    kinds = (clike.held(x), clike.held(n))
    if not all(isinstance(kind, clike.IntType) and kind.bits.data >= 8 for kind in kinds):
        return None
    after = (use.operation for use in x.uses if isinstance(use.operation, clike.ReadOp))
    return (x, n) if all(loop.is_ancestor(read) for read in after) else None


def ones_counted(loop: clike.WhileOp) -> None:
    """`while (x != 0) { x &= x - 1; n++; }` as `n += popcount64(x);`, and right after
    `n = 0;` as `n = popcount64(x);`."""
    found = ones_of(loop)
    if found is None:
        return
    x, n = found
    start = assignment(loop.prev_op)
    if start is None or start.place is not n or number(start.value) != 0:
        start = added_to(n, loop)
    read = clike.ReadOp(operands=[x], result_types=[clike.held(x)])
    placed(read, start)
    made = cs.applied("popcount", [unsigned(read.result, start)], clike.held(n))
    placed(made, start)
    old = start.value
    start.set_operands([n, made.result])
    drop(old)
    Rewriter.erase_op(loop)


def added_to(n: SSAValue, before: Operation) -> clike.AssignOp:
    """`n += 0;`, put right before `before`, for a count to be added to `n`."""
    zero = clike.ConstOp(properties={"value": IntAttr(0)}, result_types=[clike.held(n)])
    properties = {"op": StringAttr("+")}
    added = clike.AssignOp(
        operands=[n, zero.result], properties=properties, result_types=[clike.held(n)]
    )
    work = Block([zero, added, clike.YieldOp(operands=[added.result])])
    placed(clike.ExprOp(regions=[Region(work)]), before)
    return added


# The highest and the lowest one of a number, found by a loop

# How x86's `bsr` and `bsf` are lifted, by the way their index `i` steps: down from the top
# bit while `x >> i` is 0, to the highest one of `x`, whose number is its width less one
# less its leading zeros; or up from bit 0 while `x >> i & 1` is 0, to the lowest, whose
# number is its trailing zeros. Stepping down, the test may mask the bit or not, as both
# find the highest one; stepping up it must, as `x >> i` is not 0 from the start.
SCANS = {"-": "clz", "+": "ctz"}


def read_variable(value: SSAValue) -> SSAValue | None:
    """The variable `value` reads, if it is a read of one."""
    read = value.owner
    return read.place if isinstance(read, clike.ReadOp) and variable(read.place) else None


def bit_of(value: SSAValue) -> tuple[SSAValue, bool]:
    """`v & 1` as `v` and True, and anything else as itself and False."""
    mask = value.owner
    if isinstance(mask, clike.BinaryOp) and mask.op.data == "&" and number(mask.rhs) == 1:
        return mask.lhs, True
    return value, False


def bit_compared(
    test: Operation | Block | None, symbol: str
) -> tuple[SSAValue, SSAValue, bool] | None:
    """For `x >> i != 0`, where `symbol` is `!=`, the variables `x` and `i`, `x` a whole
    number, and False; for `(x >> i & 1) != 0` the same and True."""
    if not isinstance(test, clike.BinaryOp) or test.op.data != symbol or number(test.rhs) != 0:
        return None
    shifted, masked = bit_of(test.lhs)
    shift = shifted.owner
    if not isinstance(shift, clike.BinaryOp) or shift.op.data != ">>":
        return None
    x, i = read_variable(shift.lhs), read_variable(shift.rhs)
    if x is None or i is None or x is i:
        return None
    return (x, i, masked) if isinstance(clike.held(x), clike.IntType) else None


def bit_tested(statement: Operation) -> tuple[SSAValue, SSAValue, SSAValue, bool] | None:
    """For `t = x >> i != 0;`, the variable `t` and what `bit_compared` gives."""
    assign = assignment(statement)
    if assign is None or not variable(assign.place):
        return None
    found = bit_compared(assign.value.owner, "!=")
    return None if found is None else (assign.place, *found)


def negates(op: Operation | None, t: SSAValue) -> bool:
    """Whether `op` is `!t`."""
    return isinstance(op, clike.UnaryOp) and op.op.data == "!" and reads(op.operand, t)


def stepped_by_one(statement: Operation, t: SSAValue, i: SSAValue) -> tuple[SSAValue, str] | None:
    """For `if (!t) n = i - 1;`, with no `else`, the variable `n` and "-"; for `n = i + 1`
    in its place, `n` and "+"."""
    if not isinstance(statement, clike.IfOp) or statement.otherwise.block.first_op is not None:
        return None
    body = list(statement.then.block.ops)
    step = assignment(body[0]) if len(body) == 1 else None
    by = None if step is None else step.value.owner
    if step is None or not isinstance(by, clike.BinaryOp) or by.op.data not in SCANS:
        return None
    if not negates(expression(statement.cond), t) or number(by.rhs) != 1:
        return None
    return (step.place, by.op.data) if reads(by.lhs, i) and variable(step.place) else None


def index_read(keep: clike.AssignOp, i: SSAValue) -> clike.ReadOp | None:
    """For `r = i;`, where C may cast `i` to the type of `r`, the read of `i`."""
    value = keep.value
    if isinstance(value.owner, clike.CastOp):
        value = value.owner.operand
    read = value.owner
    return read if isinstance(read, clike.ReadOp) and same(read.place, i) else None


def moved_on(statement: Operation, i: SSAValue, n: SSAValue) -> bool:
    """Whether a statement is `i = n;`."""
    step = assignment(statement)
    return step is not None and same(step.place, i) and reads(step.value, n)


class Scan(NamedTuple):
    """A loop that finds a bit of `x`: the variables it sets that nothing reads after it,
    its index `i` first, the way the index steps, and the statement `r = i;`."""

    x: SSAValue
    temporaries: tuple[SSAValue, SSAValue, SSAValue]
    way: str
    keep: Operation


def scan_of(loop: clike.DoOp) -> Scan | None:
    """For `do { t = x >> i != 0; if (!t) n = i - 1; r = i; i = n; } while (!t);`, or the
    same with `(x >> i & 1) != 0` and `n = i + 1`, what the loop is made of: five
    variables `t`, `x`, `i`, `n` and `r`."""
    statements = list(loop.body.block.ops)
    found = bit_tested(statements[0]) if len(statements) == 4 else None
    if found is None or not negates(expression(loop.cond), found[0]):
        return None
    t, x, i, masked = found
    stepped = stepped_by_one(statements[1], t, i)
    keep = assignment(statements[2])
    if stepped is None or keep is None or (stepped[1] == "+" and not masked):
        return None
    n, way = stepped
    if len({t, x, i, n, keep.place}) != 5 or not variable(keep.place):
        return None
    if index_read(keep, i) is None or not moved_on(statements[3], i, n):
        return None
    return Scan(x, (i, t, n), way, statements[2])


def nonzero_at(statement: Operation, x: SSAValue) -> bool:
    """Whether the variable `x` is not 0 where `statement` is run, by the `if` right before
    it: it begins the `else` of `if (x == 0)` or what `if (x != 0)` runs, or comes right
    after an `if (x == 0) return;`, which has no `else`."""
    before = statement.prev_op
    guard = statement.parent_op() if before is None else before
    if not isinstance(guard, clike.IfOp):
        return False
    leaves = away(guard.then.block.last_op, set()) and guard.otherwise.block.first_op is None
    if before is not None and not leaves:
        return False
    test = expression(guard.cond)
    if not isinstance(test, clike.BinaryOp) or number(test.rhs) != 0 or not reads(test.lhs, x):
        return False
    held = statement.parent_region() is guard.then
    return (test.op.data, held) in (("==", False), ("!=", True))


def first_bit(x: SSAValue, way: str) -> int:
    """The number of the bit of `x` a walk starts at: its highest where the walk goes down,
    and 0 where it goes up."""
    kind = clike.held(x)
    assert isinstance(kind, clike.IntType)
    return kind.bits.data - 1 if way == "-" else 0


def bit_number(x: SSAValue, way: str, kind: Attribute, before: Operation) -> SSAValue:
    """The number of the bit of `x` a walk ends at, worked out right before `before` as a
    `kind`: `63 - clz64(x)`, for 64 bits, where the walk goes down, and `ctz64(x)` where it
    goes up."""
    ops: list[Operation] = []
    value = load(x, ops)
    put(ops, before)
    count = cs.applied(SCANS[way], [unsigned(value, before)], kind)
    ops = [count]
    found = count.result
    if way == "-":
        highest = clike.ConstOp(
            properties={"value": IntAttr(first_bit(x, way))}, result_types=[kind]
        )
        ops.append(highest)
        found = binary("-", highest.result, found, ops)
    put(ops, before)
    return found


def bit_walked_to(loop: clike.ForOp) -> None:
    """`for (i = 63; x >> i == 0; i--) {}`, for an `x` of 64 bits, as `i = 63 - clz64(x);`,
    and `for (i = 0; (x >> i & 1) == 0; i++) {}` as `i = ctz64(x);`: the walks of
    `bit_found` where their one test stands before each step. Where `x` is 0 they would not
    end either."""
    begin, step = expression(loop.init), expression(loop.step)
    found = bit_compared(expression(loop.cond), "==")
    if found is None or not isinstance(begin, clike.AssignOp) or not isinstance(step, clike.StepOp):
        return
    x, i, masked = found
    way = step.op.data
    if begin.op.data or begin.place is not i or step.place is not i:
        return
    if number(begin.value) != first_bit(x, way) or not (masked or way == "-"):
        return
    if loop.body.block.first_op is None and nonzero_at(loop, x):
        start = begin.value
        begin.set_operands([i, bit_number(x, way, start.type, begin)])
        drop(start)
        Rewriter.replace_op(loop, clike.ExprOp(regions=[loop.detach_region(loop.init)]))


def bit_found(loop: clike.DoOp) -> None:
    """The loop of `scan_of` as `r = 63 - clz64(x);`, the number of the highest one of an
    `x` of 64 bits, where its index steps down, and as `r = ctz64(x);`, the number of the
    lowest, where it steps up: how x86's `bsr` and `bsf` find them. The loop must not be
    run where `x` is 0, where it would not end. It comes right after its index is set to
    where it starts, 63 or 0, and none of `t`, `i` and `n` is read after it."""
    scan = scan_of(loop)
    begin = loop.prev_op
    start = assignment(begin)
    if scan is None or begin is None or start is None:
        return
    if number(start.value) != first_bit(scan.x, scan.way):
        return
    if not same(start.place, scan.temporaries[0]) or not nonzero_at(begin, scan.x):
        return
    if not any(read_later(place, loop) for place in scan.temporaries):
        scanned(scan, begin, loop)


def scanned(scan: Scan, begin: Operation, loop: clike.DoOp) -> None:
    """`r = i;` of a loop that finds a bit, with the bit `i` ends at worked out with no
    loop, put where the loop and the statement that starts `i` were."""
    keep = assignment(scan.keep)
    read = None if keep is None else index_read(keep, scan.temporaries[0])
    assert read is not None
    read.result.replace_all_uses_with(bit_number(scan.x, scan.way, read.result.type, read))
    Rewriter.erase_op(read)
    scan.keep.detach()
    placed(scan.keep, begin)
    Rewriter.erase_op(begin)
    Rewriter.erase_op(loop)


def passed(statement: Operation | None, kept: SSAValue, place: list[Operation]) -> bool:
    """Whether `statement` may come before a swap in place of after where `kept` is set
    to what the place holds that `place` works out: it only sets another variable, which
    `place` does not read, from what has no effect."""
    assign = assignment(statement)
    if assign is None or not variable(assign.place) or assign.place is kept:
        return False
    if effects(work_of(assign)):
        return False
    return not any(isinstance(op, clike.ReadOp) and op.place is assign.place for op in place)


def fixed(place: SSAValue) -> bool:
    """Whether a place's address reads no memory, so no store can move it."""
    return not any(isinstance(op, clike.ReadOp) and not variable(op.place) for op in tree(place))


def kept_of(first: Operation) -> tuple[SSAValue, clike.ReadOp] | None:
    """For `t = a;`, `t` and the read of `a`: `t` a variable of the function read once
    more, and `a` a place whose address reads no memory."""
    keep = assignment(first)
    if keep is None or not variable(keep.place) or not isinstance(keep.place.owner, clike.LocalOp):
        return None
    read = keep.value.owner
    if not isinstance(read, clike.ReadOp) or keep.place.uses.get_length() != 2:
        return None
    return (keep.place, read) if fixed(read.place) else None


def past(first: Operation, kept: SSAValue, place: list[Operation]) -> Operation | None:
    """The first statement after `first` that may not come before the swap."""
    statement = first.next_op
    while passed(statement, kept, place):
        assert statement is not None
        statement = statement.next_op
    return statement


def swap_of(first: Operation) -> tuple[clike.AssignOp, clike.ExprOp] | None:
    """For `t = a; a = b; b = t;`, the second's assignment and the third, past statements
    between the first two that may come before the swap; `t` read nowhere else, and `a`
    and `b` places whose addresses read no memory."""
    found = kept_of(first)
    if found is None:
        return None
    kept, read = found
    statement = past(first, kept, tree(read.place))
    second = assignment(statement)
    third = None if statement is None else statement.next_op
    back = assignment(third)
    if second is None or back is None or not isinstance(third, clike.ExprOp):
        return None
    taken, given = second.value.owner, back.value.owner
    if not isinstance(taken, clike.ReadOp) or not isinstance(given, clike.ReadOp):
        return None
    if given.place is not kept or not fixed(taken.place):
        return None
    if not same(second.place, read.place) or not same(back.place, taken.place):
        return None
    if clike.held(read.place) == clike.held(kept) == clike.held(taken.place):
        return second, third
    return None


def swapped(first: Operation) -> None:
    """`t = a; a = b; b = t;` as `swap(a, b);`, `t` taken away."""
    found = swap_of(first)
    if found is None:
        return
    second, third = found
    taken = second.value.owner
    assert isinstance(taken, clike.ReadOp)
    made = cs.SwapOp(operands=[second.place, taken.place], result_types=[clike.VoidType()])
    placed(made, second)
    replaced(second, made.result, [second.value])
    keep = assignment(first)
    assert keep is not None
    local = keep.place.owner
    assert isinstance(local, clike.LocalOp)
    Rewriter.erase_op(first)
    Rewriter.erase_op(third)
    Rewriter.erase_op(local)


def swaps(block: Block) -> None:
    """Every swap among a block's statements."""
    for statement in list(block.ops):
        if statement.parent_block() is block:
            swapped(statement)


def written_in(op: Operation) -> Block | None:
    """The block of statements an operation is written in."""
    block = op.parent_block()
    while block is not None and not holds_statements(block):
        holder = block.parent_op()
        block = None if holder is None else holder.parent_block()
    return block


# Bytes text may hold, where a local array is found to start as a string.
TEXT = frozenset(range(32, 127)) | {9, 10}
BYTE = clike.IntType.of(8)
# A store into a local array: the statement, the byte it starts at, how many bytes it
# has, and the value it stores.
Store = tuple[Operation, int, int, SSAValue]


def array_of(value: SSAValue) -> SSAValue | None:
    """The local array whose address a read gives."""
    owner = value.owner
    if not isinstance(owner, clike.ReadOp) or not isinstance(owner.place.owner, clike.LocalOp):
        return None
    return owner.place if isinstance(clike.held(owner.place), clike.ArrayType) else None


def within(
    base: SSAValue, index: SSAValue | None, place: SSAValue
) -> tuple[SSAValue, int, int] | None:
    """The array `base` reads, and the byte `place` at `base[index]` starts at and its size."""
    array = array_of(base)
    step = 0 if index is None else number(index)
    size = size_of(clike.held(place))
    if array is None or step is None or size is None:
        return None
    element = size_of(cast(clike.ArrayType, clike.held(array)).element)
    return None if element is None else (array, step * element, size)


def spot(place: SSAValue) -> tuple[SSAValue, int, int] | None:
    """The local array a place lies in, the byte it starts at and its size: `a[k]`, `*a`,
    `*(T *)a` or `*(T *)(a + k)`."""
    owner = place.owner
    if isinstance(owner, clike.SubscriptOp):
        return within(owner.base, owner.index, place)
    if not isinstance(owner, clike.DerefOp):
        return None
    pointer = owner.pointer
    if isinstance(pointer.owner, clike.CastOp):
        pointer = pointer.owner.operand
    sum_ = pointer.owner
    if isinstance(sum_, clike.BinaryOp) and sum_.op.data == "+":
        return within(sum_.lhs, sum_.rhs, place)
    return within(pointer, None, place)


def steady(value: SSAValue) -> bool:
    """Whether a value is the same wherever in the function it is worked out: a number, a
    name (a value is never a place: a global is read), or a parameter nothing sets."""
    owner = value.owner
    if isinstance(owner, clike.ReadOp) and isinstance(owner.place.owner, clike.ParamOp):
        return all(isinstance(use.operation, clike.ReadOp) for use in owner.place.uses)
    return isinstance(owner, clike.ConstOp | clike.NameOp)


def stored(statement: Operation) -> tuple[SSAValue, Store] | None:
    """For a statement `p = v;`, `v` steady and `p` in a local array, the array and the store."""
    assign = assignment(statement)
    found = None if assign is None else spot(assign.place)
    if assign is None or found is None or not steady(assign.value):
        return None
    array, offset, size = found
    return array, (statement, offset, size, assign.value)


def stores_into(array: SSAValue, block: Block) -> list[Store]:
    """The stores of numbers into `array` that are statements of `block` and come before
    anything else is done with it."""
    stores = []
    for statement in block.ops:
        if not any(statement.is_ancestor(use.operation) for use in array.uses):
            continue
        store = stored(statement)
        if store is None or store[0] is not array:
            break
        stores.append(store[1])
    return stores


def first_stores(function: clike.FuncOp) -> dict[SSAValue, list[Store]]:
    """The stores of numbers into each local array that are statements of the function's
    own block and come before anything else is done with the array."""
    block = function.body.block
    return {
        op.result: stores_into(op.result, block)
        for op in block.ops
        if isinstance(op, clike.LocalOp) and isinstance(clike.held(op.result), clike.ArrayType)
    }


def image(stores: list[Store], total: int, bigendian: bool) -> bytes | None:
    """The bytes stores of numbers give the first bytes of an array of `total` bytes, where
    they give every one from the first."""
    data: dict[int, int] = {}
    for _, offset, size, value in stores:
        known = number(value)
        if known is None:
            return None
        made = (known % (1 << 8 * size)).to_bytes(size, "big" if bigendian else "little")
        data.update(zip(range(offset, offset + size), made, strict=True))
    if sorted(data) != list(range(len(data))) or len(data) > total:
        return None
    return bytes(data[index] for index in range(len(data)))


def text_of(data: bytes) -> str | None:
    """The text bytes are, where they are text and then zeros only."""
    text, zero, rest = data.partition(b"\0")
    if not text or not zero or rest.strip(b"\0") or not set(text) <= TEXT:
        return None
    return text.decode("ascii")


# An element a store gives: the byte it starts at, and the value it is given or the
# number it is.
Part = tuple[int, SSAValue | int]


def parts_of(store: Store, width: int, bigendian: bool) -> list[Part] | None:
    """The elements of `width` bytes a store gives: one, where it gives one, and the parts of
    a number, in the order the target keeps its bytes, where it gives several of more than
    a byte each. A number given to bytes is not split: it may be a structure's or text's."""
    _, offset, size, value = store
    if not width or size % width:
        return None
    if size == width:
        return [(offset, value)]
    known = number(value)
    if known is None or width == 1:
        return None
    order = "big" if bigendian else "little"
    data = (known % (1 << 8 * size)).to_bytes(size, order)
    starts = range(0, size, width)
    return [(offset + at, int.from_bytes(data[at : at + width], order)) for at in starts]


def split(stores: list[Store], width: int, bigendian: bool) -> list[list[Part]]:
    """The elements of `width` bytes each store gives, or none where one gives part of one."""
    found = [parts_of(store, width, bigendian) for store in stores]
    return [] if any(parts is None for parts in found) else cast(list[list[Part]], found)


def made_of(value: SSAValue | int, kind: Attribute) -> SSAValue:
    """An element's value: a number made one of `kind`, as the signed number its bits are
    where `kind` is signed."""
    if not isinstance(value, int):
        return value
    bits = 8 * (size_of(kind) or 0)
    if isinstance(kind, clike.IntType) and kind.signed.data and value >> (bits - 1):
        value -= 1 << bits
    return clike.ConstOp(properties={"value": IntAttr(value)}, result_types=[kind]).result


def listed(stores: list[Store], held: clike.ArrayType, bigendian: bool) -> list[SSAValue] | None:
    """The values an array's first elements are given, where its stores give each from the
    first once, a store of a number of several elements giving each its part; zeros at the
    end left off."""
    width = size_of(held.element) or 0
    parts = split(stores, width, bigendian)
    given = dict(part for found in parts for part in found)
    count = sum(map(len, parts))
    every = list(range(0, count * width, width))
    if not parts or len(given) != count or sorted(given) != every or count > held.count.data:
        return None
    values = [made_of(given[at], held.element) for at in every]
    while len(values) > 1 and number(values[-1]) == 0:
        values.pop()
    return values


def besides(array: SSAValue, stores: list[Store]) -> list[Operation]:
    """All that is done with an array but its stores."""
    statements = [store[0] for store in stores]
    return [
        use.operation
        for use in array.uses
        if not any(statement.is_ancestor(use.operation) for statement in statements)
    ]


def handed(array: SSAValue, stores: list[Store]) -> bool:
    """Whether an array holds bytes, or all else done with it hands its address on."""
    if size_of(cast(clike.ArrayType, clike.held(array)).element) == 1:
        return True
    return all(
        isinstance(op, clike.ReadOp) and handed_on(op.result) for op in besides(array, stores)
    )


def pointed_at(array: SSAValue, stores: list[Store]) -> set[Attribute] | None:
    """What all else done with an array but its stores casts its address to point at, where
    all else hands its address on."""
    others = besides(array, stores)
    if not all(isinstance(op, clike.ReadOp) and handed_on(op.result) for op in others):
        return None
    casts = [use.operation for op in others for use in op.results[0].uses]
    return {
        kind.pointee
        for op in casts
        if isinstance(op, clike.CastOp) and isinstance(kind := op.result.type, clike.PointerType)
    }


def fits(value: SSAValue | int, width: int) -> bool:
    """Whether half the bits of an element of `width` bytes hold its value, as the signed
    number its bits are; a value that is no number does."""
    known = value if isinstance(value, int) else number(value)
    if known is None:
        return True
    half = 1 << (4 * width - 1)
    bits = known % (1 << 8 * width)
    return bits < half or bits >= (1 << 8 * width) - half


def element_width(
    array: SSAValue, stores: list[Store], bigendian: bool
) -> tuple[int, list[list[Part]]] | None:
    """The bytes of each element of an array only its stores say the elements of, and the
    elements of that width each store gives: the one whole number its address is cast to
    point at, or, where it is not cast to point at one, the widest of 8, 4 and 2 bytes at
    which half the bits of each element hold it."""
    held = cast(clike.ArrayType, clike.held(array))
    pointed = pointed_at(array, stores)
    if pointed is None or len(pointed) > 1:
        return None
    total = held.count.data * (size_of(held.element) or 0)
    for width in [size_of(kind) or 0 for kind in pointed] or [8, 4, 2]:
        parts = split(stores, width, bigendian)
        if not parts or total % width:
            continue
        if pointed or all(fits(value, width) for found in parts for _, value in found):
            return width, parts
    return None


def regrouped(array: SSAValue, stores: list[Store], bigendian: bool) -> clike.ArrayType | None:
    """The array of whole numbers an array holds, of the width `element_width` finds, where
    a store gives it several of them at once, as a compiler gives an array its list."""
    found = element_width(array, stores, bigendian)
    if found is None or all(len(parts) == 1 for parts in found[1]):
        return None
    width, held = found[0], cast(clike.ArrayType, clike.held(array))
    total = held.count.data * (size_of(held.element) or 0)
    return clike.ArrayType(clike.IntType.of(8 * width), IntAttr(total // width))


def list_of(
    array: SSAValue, stores: list[Store], bigendian: bool
) -> tuple[clike.ArrayType, list[SSAValue]] | None:
    """The array an array is declared as with a list, and the list: of the elements
    `regrouped` finds in it, or else of the values its stores give its own."""
    for held in (regrouped(array, stores, bigendian), cast(clike.ArrayType, clike.held(array))):
        values = None if held is None else listed(stores, held, bigendian)
        if held is not None and values is not None:
            return held, values
    return None


def declared_with(array: SSAValue, stores: list[Store], start: list[Operation]) -> None:
    """The stores taken away, and the array declared with what the last of `start` works
    out; a value taken from a store is moved."""
    for op in start:
        if op.parent_block() is not None:
            op.detach()
    for statement, *_ in stores:
        Rewriter.erase_op(statement)
    local = array.owner
    assert isinstance(local, clike.LocalOp)
    local.init.add_block(Block([*start, clike.YieldOp(operands=[start[-1].results[0]])]))


def as_bytes(array: SSAValue) -> None:
    """An array of wider numbers made one of bytes, and what reads it a pointer to bytes."""
    held = cast(clike.ArrayType, clike.held(array))
    element = size_of(held.element) or 1
    if element != 1:
        made = clike.ArrayType(BYTE, IntAttr(held.count.data * element))
        array = Rewriter.replace_value_with_new_type(array, clike.LValueType(made))
        for use in list(array.uses):
            Rewriter.replace_value_with_new_type(use.operation.results[0], clike.PointerType(BYTE))


def uncast(value: SSAValue) -> None:
    """Each cast of a value to the type it has taken away."""
    for op in [use.operation for use in list(value.uses)]:
        if isinstance(op, clike.CastOp) and op.result.type == value.type:
            op.result.replace_all_uses_with(value)
            Rewriter.erase_op(op)


def as_elements(array: SSAValue, whole: clike.ArrayType) -> None:
    """An array made one of `whole`'s elements where it is one of others, what reads it a
    pointer to them, and a cast of that to such a pointer taken away."""
    if clike.held(array) == whole:
        return
    array = Rewriter.replace_value_with_new_type(array, clike.LValueType(whole))
    pointer = clike.PointerType(whole.element)
    for use in list(array.uses):
        uncast(Rewriter.replace_value_with_new_type(use.operation.results[0], pointer))


def started(array: SSAValue, stores: list[Store], bigendian: bool) -> None:
    """The array declared with text, with zeros or with a list of the values its stores
    give it, where they give it one."""
    held = cast(clike.ArrayType, clike.held(array))
    data = image(stores, held.count.data * (size_of(held.element) or 0), bigendian)
    text = None if data is None else text_of(data)
    if text is not None and handed(array, stores):
        literal = clike.StringOp(
            properties={"text": StringAttr(text)}, result_types=[clike.PointerType(BYTE)]
        )
        declared_with(array, stores, [literal])
        as_bytes(array)
    elif data is not None and not any(data):
        zero = clike.ConstOp(properties={"value": IntAttr(0)}, result_types=[held.element])
        declared_with(
            array, stores, [zero, clike.ListOp(operands=[[zero.result]], result_types=[held])]
        )
    elif (found := list_of(array, stores, bigendian)) is not None:
        whole, values = found
        made = clike.ListOp(operands=[values], result_types=[whole])
        # A steady value is worked out by an operation, never given as a block's argument.
        moved = [cast(Operation, value.owner) for value in values]
        declared_with(array, stores, [*moved, made])
        as_elements(array, whole)


def arrays_started(function: clike.FuncOp, bigendian: bool) -> None:
    """A local array whose first elements are given steady values, by stores before anything
    else is done with it, is declared with them: with text where its bytes are text and
    then zeros (`char s[32] = "abc";`), with zeros (`= {0}`) where they are all zero, and
    else with the values that stores of whole elements give each element from the first
    (`= {3, 9, add}`), a store of a number of several elements at once giving each its
    part. An array given several at once is first made an array of the elements `regrouped`
    finds. The elements after those stored start as zeros, where nothing gave them a
    value."""
    if any(isinstance(op, clike.LabelOp | clike.GotoOp) for op in function.walk()):
        return
    for array, stores in first_stores(function).items():
        if stores:
            started(array, stores, bigendian)


# Calls through a table of the program's functions


def set_once(place: SSAValue) -> SSAValue | None:
    """What a local variable is set to by the one statement that sets it, where all else
    reads it: a read before it reads what was never given a value."""
    sets = [use.operation for use in place.uses if not isinstance(use.operation, clike.ReadOp)]
    assign = sets[0] if len(sets) == 1 else None
    if not isinstance(assign, clike.AssignOp) or assign.op.data:
        return None
    return assign.value


def only_read(array: SSAValue) -> bool:
    """Whether a local array's address goes only to subscripts whose elements are read."""
    decayed = [use.operation for use in array.uses]
    if not all(isinstance(op, clike.ReadOp) for op in decayed):
        return False
    uses = [use for op in decayed for use in op.results[0].uses]
    if not all(isinstance(use.operation, clike.SubscriptOp) for use in uses):
        return False
    elements = [use.operation.results[0] for use in uses]
    return all(isinstance(use.operation, clike.ReadOp) for value in elements for use in value.uses)


def table_of(value: SSAValue) -> clike.ListOp | None:
    """The list a local array that is only read is declared with, where `value` is one
    of its elements, read through casts and a local variable set once."""
    while isinstance(value.owner, clike.CastOp):
        value = value.owner.operand
    owner = value.owner
    if isinstance(owner, clike.ReadOp) and isinstance(owner.place.owner, clike.LocalOp):
        given = set_once(owner.place)
        owner = None if given is None else given.owner
    if not isinstance(owner, clike.ReadOp) or not isinstance(owner.place.owner, clike.SubscriptOp):
        return None
    array = array_of(owner.place.owner.base)
    return None if array is None or not only_read(array) else list_declared(array.owner)


def list_declared(local: Operation | Block) -> clike.ListOp | None:
    """The list a local array is declared with."""
    start = local.init if isinstance(local, clike.LocalOp) and local.init.blocks else None
    last = None if start is None else start.block.last_op
    listed = last.operands[0].owner if isinstance(last, clike.YieldOp) else None
    return listed if isinstance(listed, clike.ListOp) else None


def function_of(value: SSAValue, program: ProgramDB) -> str | None:
    """The name of the function of the program a value is: by its name, or by a number
    where the function starts."""
    owner, known = value.owner, number(value)
    if isinstance(owner, clike.NameOp):
        found = program.function_named(owner.text.data)
    else:
        found = None if known is None else program.function_at(known)
    return None if found is None else found.name


def entries_named(listed: clike.ListOp, program: ProgramDB, address: int) -> None:
    """A list of whole numbers as wide as an address, two or more of which are functions of
    the program and the rest zeros, with each number where a function starts written as
    its name, as a store of several at once loses them."""
    values = list(listed.elements)
    names = [function_of(value, program) for value in values]
    kept = [name for name, value in zip(names, values, strict=True) if number(value) != 0]
    width = size_of(cast(clike.ArrayType, listed.result.type).element)
    if width != address or len(kept) < 2 or None in kept:
        return
    for index, (value, name) in enumerate(zip(values, names, strict=True)):
        entry = number(value)
        if name is not None and entry is not None:
            properties = {"text": StringAttr(name), "address": IntAttr(entry)}
            made = clike.NameOp(properties=properties, result_types=[CODE])
            placed(made, listed)
            listed.operands[index] = made.result
            drop(value)


def lists_named(function: clike.FuncOp, context: FunctionContext | None) -> None:
    """Each list a local array of `function` is declared with, with the functions it holds
    named by `entries_named`."""
    program = None if context is None else context.analysis.program
    if context is None or program is None:
        return
    for op in function.body.block.ops:
        listed = list_declared(op)
        if listed is not None:
            entries_named(listed, program, context.analysis.pointer_size)


def taken_by_all(program: ProgramDB, listed: clike.ListOp) -> int | None:
    """How many values each function a table lists takes, where it lists only functions
    of the program and they all take as many."""
    named = [value.owner for value in listed.elements]
    counts = {takes(program, op.text.data) for op in named if isinstance(op, clike.NameOp)}
    if len(counts) != 1 or not all(isinstance(op, clike.NameOp) for op in named):
        return None
    return counts.pop()


def table_call_cut(call: clike.CallOp, program: ProgramDB) -> Block | None:
    """A call through a table of the program's functions given only as many values as
    they take, which is all they read, with a variable only what was cut read taken away
    by `unread`; the block of statements it is written in, where it was cut."""
    listed = None if call.callee is not None else table_of(call.arguments[0])
    count = None if listed is None else taken_by_all(program, listed)
    if count is None or len(call.arguments) <= 1 + count:
        return None
    extra = call.arguments[1 + count :]
    if any(effects(tree(value)) for value in extra):
        return None
    read = [op.place for value in extra for op in tree(value) if isinstance(op, clike.ReadOp)]
    call.set_operands(call.operands[: 1 + count])
    for value in dict.fromkeys(extra):
        drop(value)
    for place in dict.fromkeys(read):
        unread(place)
    return written_in(call)


def unread(place: SSAValue) -> None:
    """Take away the statements that set a variable nothing reads, where working out what
    they set it to changes nothing, and the variable too where it is a local one."""
    users = [use.operation for use in place.uses]
    sets = [op for op in users if assignment(op.parent_op()) is op]
    if len(sets) != len(users) or any(effects(work_of(op)) for op in sets):
        return
    for op in sets:
        statement = op.parent_op()
        assert statement is not None
        Rewriter.erase_op(statement)
    if isinstance(place.owner, clike.LocalOp):
        Rewriter.erase_op(place.owner)


def kind_listed(program: ProgramDB, listed: clike.ListOp) -> clike.FunctionType | None:
    """The type each function a table lists has by its stored signature, where it lists
    only functions of the program and they all have one type."""
    named = [value.owner for value in listed.elements]
    kinds = {typed(program, op.text.data) if isinstance(op, clike.NameOp) else None for op in named}
    return kinds.pop() if len(kinds) == 1 else None


def elements_of(listed: clike.ListOp) -> list[list[Operation]]:
    """The local array a table is declared with, its reads, the subscripts of what they
    give, and the reads of those, which are the elements read."""
    levels = [[cast(Operation, listed.parent_op())]]
    for _ in range(3):
        levels.append([use.operation for op in levels[-1] for use in op.results[0].uses])
    return levels


def called_with(
    read: Operation, targets: dict[SSAValue, clike.CallOp], count: int
) -> clike.CallOp | None:
    """The call an element of a table is read for, cast to the code it calls, of the
    calls `targets` gives by what each calls through, where nothing else is done with
    the element and the call is given `count` whole numbers, which C converts to what a
    function of the table takes."""
    use = read.results[0].get_unique_use()
    code = None if use is None else use.operation
    call = targets.get(code.result) if isinstance(code, clike.CastOp) else None
    if call is None or len(call.arguments) != 1 + count:
        return None
    return (
        call if all(isinstance(value.type, clike.IntType) for value in call.arguments[1:]) else None
    )


def widens(widened: Operation | Block, param: Attribute) -> TypeGuard[clike.CastOp]:
    """Whether `widened` casts a whole number to one of at least the bits of `param`, so
    that C converting the number or what the cast makes of it to `param` gives the same."""
    if not isinstance(widened, clike.CastOp) or not isinstance(param, clike.IntType):
        return False
    kind = widened.result.type
    whole = isinstance(clike.bare(widened.operand.type), clike.IntType) and isinstance(
        kind, clike.IntType
    )
    return whole and kind.bits.data >= param.bits.data


def returned_as(call: clike.CallOp, kind: Attribute, returns: Attribute) -> None:
    """A call made to give back a value of `kind`, converted to the type it gave before
    by a cast written only where C would not make it."""
    before = call.result.type
    if before == kind:
        return
    uses = [(use.operation, use.index) for use in call.result.uses]
    given = Rewriter.replace_value_with_new_type(call.result, kind)
    back = clike.CastOp(operands=[given], result_types=[before])
    cast(Block, call.parent_block()).insert_op_after(back, call)
    for op, index in uses:
        op.operands[index] = back.result
    implied(back, returns)


def fitted(call: clike.CallOp, kind: clike.FunctionType, returns: Attribute) -> None:
    """A call through a pointer to a function of `kind`: called as it is, not as code;
    handed each value as C converts it, without a cast that keeps every bit the function
    takes; and giving back what the function gives."""
    code = cast(clike.CastOp, call.arguments[0].owner)
    code.result.replace_all_uses_with(code.operand)
    Rewriter.erase_op(code)
    for index, param in enumerate(kind.params, start=1):
        widened = call.operands[index].owner
        if widens(widened, param):
            call.operands[index] = widened.operand
            drop(widened.result)
    returned_as(call, kind.returns, returns)


def retyped(listed: clike.ListOp, kind: clike.FunctionType) -> None:
    """A table of functions, its declaration, and each read of it and of its elements,
    typed as an array of pointers to functions of `kind`."""
    pointer = clike.PointerType(kind)
    whole = clike.ArrayType(pointer, cast(clike.ArrayType, listed.result.type).count)
    names = [cast(Operation, value.owner) for value in listed.elements]
    kinds = [
        clike.LValueType(whole),
        clike.PointerType(pointer),
        clike.LValueType(pointer),
        pointer,
    ]
    levels = [names, [listed], *elements_of(listed)]
    for ops, made in zip(levels, [pointer, whole, *kinds], strict=True):
        for op in ops:
            Rewriter.replace_value_with_new_type(op.results[0], made)


def table_typed(
    listed: clike.ListOp,
    program: ProgramDB,
    targets: dict[SSAValue, clike.CallOp],
    returns: Attribute,
) -> None:
    """A table of the program's functions that is only called through, typed as an array
    of pointers to the type they all have, so that a call through it reads `t[i](a, b)`;
    each call must be given as many values as they take."""
    kind = kind_listed(program, listed)
    if kind is None:
        return
    calls = [called_with(read, targets, len(kind.params)) for read in elements_of(listed)[-1]]
    if any(call is None for call in calls):
        return
    retyped(listed, kind)
    for call in calls:
        fitted(cast(clike.CallOp, call), kind, returns)


def tables_typed(function: clike.FuncOp, program: ProgramDB) -> None:
    """Each table of the program's functions that a call of `function` goes through,
    typed by `table_typed`."""
    calls = [op for op in function.walk() if isinstance(op, clike.CallOp) and op.callee is None]
    targets = {op.arguments[0]: op for op in calls}
    for listed in dict.fromkeys(table_of(op.arguments[0]) for op in calls):
        if listed is not None:
            table_typed(listed, program, targets, function.returns)


# Tables in read-only data

# How a test bounds the index of a subscript worked out after it: by its comparison, and
# whether it held, what is added to the number compared with to give how many elements from
# the first the index is below.
GUARDS = {("<", True): 0, ("<=", True): 1, (">", False): 1, (">=", False): 0}
# The most elements a table is declared with.
LONGEST_TABLE = 1024


def address_of(value: SSAValue) -> int | None:
    """The address in the program an expression is, whatever is in memory: a number, or how
    far past the start of a global."""
    op = value.owner
    if isinstance(op, clike.CastOp):
        return address_of(op.operand)
    if isinstance(op, clike.ReadOp | clike.AddrOp) and isinstance(
        op.operands[0].owner, clike.NameOp
    ):
        known = op.operands[0].owner.address
        starts = isinstance(op, clike.AddrOp) or isinstance(clike.held(op.place), clike.ArrayType)
        return known.data if known is not None and starts else None
    if (
        isinstance(op, clike.BinaryOp)
        and op.op.data == "+"
        and isinstance(value.type, clike.IntType)
    ):
        start, far = address_of(op.lhs), number(op.rhs)
        return None if start is None or far is None else start + far
    return number(value)


def table_address(subscript: clike.SubscriptOp, program: ProgramDB) -> int | None:
    """Where a subscript of an address cast to a pointer to whole numbers reads, where that
    is in a segment of the program nothing writes."""
    base = subscript.base.owner
    if not isinstance(base, clike.CastOp) or not isinstance(base.result.type, clike.PointerType):
        return None
    address = address_of(base.operand)
    segment = None if address is None else program.segment_at(address)
    if segment is None or segment.writable:
        return None
    return address if isinstance(base.result.type.pointee, clike.IntType) else None


def arms_around(op: Operation) -> list[tuple[clike.SelectOp, bool]]:
    """The choices an operation of an expression is in, the nearest first, each with
    whether it is in the arm taken where the test holds. One in a test is taken to be in
    the other arm, which bounds nothing: a test that bounds an index compares the index,
    which no subscript of it is in."""
    found = []
    uses = list(op.results[0].uses)
    while len(uses) == 1 and uses[0].operation.results:
        user = uses[0].operation
        if isinstance(user, clike.SelectOp):
            found.append((user, uses[0].index == 1))
        uses = list(user.results[0].uses)
    return found


def not_left_by(statement: Operation) -> Iterator[Operation | Block | None]:
    """The test of each `if` before a statement of its block that goes elsewhere where it
    holds, as `if (i > 7) return -1;` does, back to a label, which a jump past them may go
    to."""
    before = statement.prev_op
    while before is not None and not isinstance(before, clike.LabelOp):
        if isinstance(before, clike.IfOp) and away(before.then.block.last_op, set()):
            yield expression(before.cond)
        before = before.prev_op


def branches_past(op: Operation) -> Iterator[tuple[Operation | Block | None, bool]]:
    """The test of each `if` that has come out one way by the time `op` is worked out, and
    whether it held."""
    holder: Operation | None = op
    while holder is not None:
        yield from ((test, False) for test in not_left_by(holder))
        arm, holder = holder.parent_region(), holder.parent_op()
        if isinstance(holder, clike.IfOp):
            yield expression(holder.cond), arm is holder.then


def tests_past(subscript: clike.SubscriptOp) -> Iterable[tuple[Operation | Block | None, bool]]:
    """Each test that has come out one way where a subscript is read, and whether it held:
    of the choices it is in, and, where nothing in the function sets what its index
    reads, of the `if`s."""
    choices = ((select.cond.owner, then) for select, then in arms_around(subscript))
    read = [op.result for op in tree(subscript.index) if isinstance(op, clike.ReadOp)]
    return chain(choices, branches_past(subscript) if all(map(steady, read)) else ())


def bound(subscript: clike.SubscriptOp) -> int | None:
    """How many elements from the first a subscript's index is sure to be below: where a
    test before it leaves only an unsigned index below a number, as in `i > 7 ? d : t[i]`,
    or where the index is a mask by a number, `t[x & 0xff]`."""
    index = subscript.index
    kind = index.type
    unsigned = isinstance(kind, clike.IntType) and not kind.signed.data
    for test, then in tests_past(subscript):
        if not unsigned or not isinstance(test, clike.BinaryOp) or not same(test.lhs, index):
            continue
        added = GUARDS.get((test.op.data, then))
        limit = number(test.rhs)
        if added is not None and limit is not None and limit + added > 0:
            return limit + added
    op = index.owner
    mask = number(op.rhs) if isinstance(op, clike.BinaryOp) and op.op.data == "&" else None
    return None if mask is None or mask < 0 else mask + 1


def table_name(program: ProgramDB, address: int) -> str:
    """What a table is called: the program's name for where it is, made a C name, or
    `DAT_` and its address. A name that starts with `$` is a marker the assembler left."""
    name = program.name_at(address) or "$"
    made = "".join(char if char.isalnum() else "_" for char in name)
    return made if made.isidentifier() and name[0] != "$" else f"DAT_{address:08x}"


def constant_array(name: str, element: clike.IntType, values: list[int]) -> clike.LocalOp:
    """A constant array of the numbers `values`, declared with them; zeros at the end are
    left off its list, as the elements after a list start as zeros."""
    held = clike.ArrayType(element, IntAttr(len(values)))
    while len(values) > 1 and values[-1] == 0:
        values = values[:-1]
    elements = [made_of(value, element) for value in values]
    listed = clike.ListOp(operands=[elements], result_types=[held])
    start = [cast(Operation, value.owner) for value in elements]
    return clike.LocalOp(
        properties={"sym_name": StringAttr(name), "constant": IntAttr(1)},
        regions=[Region(Block([*start, listed, clike.YieldOp(operands=[listed.result])]))],
        result_types=[clike.LValueType(held)],
    )


def read_only_table(
    program: ProgramDB, address: int, subscripts: list[clike.SubscriptOp], bigendian: bool
) -> clike.LocalOp | None:
    """The constant array the table at `address` is, where `subscripts` read it as one
    type of whole number and only at indices they bound, and the program holds all of it."""
    kinds = {cast(clike.PointerType, op.base.type).pointee for op in subscripts}
    bounds = [bound(op) for op in subscripts]
    uses = [use.operation for op in subscripts for use in op.result.uses]
    if len(kinds) != 1 or None in bounds or not all(isinstance(op, clike.ReadOp) for op in uses):
        return None
    element = cast(clike.IntType, kinds.pop())
    count = max(cast(list[int], bounds))
    size = element.bits.data // 8
    data = program.read(address, count * size) if count <= LONGEST_TABLE else b""
    if len(data) != count * size:
        return None
    order = "big" if bigendian else "little"
    values = [int.from_bytes(data[at : at + size], order) for at in range(0, len(data), size)]
    return constant_array(table_name(program, address), element, values)


def declared_table(
    function: clike.FuncOp, local: clike.LocalOp, subscripts: list[clike.SubscriptOp]
) -> None:
    """`local` declared first in the function, and each of `subscripts` a subscript of it
    in place of the number its base was."""
    body = function.body.block
    body.insert_op_before(local, cast(Operation, body.first_op))
    for op in subscripts:
        read = clike.ReadOp(operands=[local.result], result_types=[op.base.type])
        placed(read, op)
        old = op.base
        op.operands[0] = read.result
        drop(old)


def tables(function: clike.FuncOp, program: ProgramDB | None, bigendian: bool) -> None:
    """Each table of whole numbers in data of the program nothing writes, that the function
    reads only at indices it bounds, declared as a constant array of what the program
    holds there and read as one: `static const uint32_t DAT_00102040[8] = {10, 21, 32};`."""
    if program is None:
        return
    found: dict[int, list[clike.SubscriptOp]] = {}
    for op in function.walk():
        if (
            isinstance(op, clike.SubscriptOp)
            and (address := table_address(op, program)) is not None
        ):
            found.setdefault(address, []).append(op)
    for address, subscripts in found.items():
        local = read_only_table(program, address, subscripts, bigendian)
        if local is not None:
            declared_table(function, local, subscripts)


def tidied(block: Block) -> None:
    """A block an abstraction was written in, with a value read once written where it is
    read, and a read through a pointer with a number added to it written as an index."""
    fold(block)
    for op in [op for op in block.walk() if isinstance(op, clike.DerefOp)]:
        dereferenced(op)


# What may write each kind of loop as an abstraction, and then each kind of expression and
# choice.
Rules = dict[type[Operation], Callable[[Any], object]]
LOOPS: Rules = {clike.WhileOp: ones_counted, clike.DoOp: bit_found, clike.ForOp: bit_walked_to}
RULES: Rules = {
    clike.SelectOp: chosen,
    clike.IfOp: extreme_kept,
    clike.IntrinsicOp: count,
    clike.BinaryOp: operated,
    clike.CastOp: byte_swap,
}


def rewritten(module: ModuleOp, rules: Rules) -> None:
    """Try the rule for each operation, but one that the rewrite of what it was in took
    away."""
    for op in list(module.walk()):
        if type(op) in rules and op.parent_block() is not None:
            rules[type(op)](op)


@register_pass
class Abstractions:
    """Writes the abstractions of the `cs` dialect where C did their work: `min` and `max` (of
    a choice, or of a variable given a number only where it is the larger, or the smaller),
    `abs`, rotations, byte swaps, counts of bits, loops that count ones or find the highest
    or the lowest one, and `swap`, and a loop that walks an array by pointers or counts
    down as the `for` over an index it was (`counted.py`). Then, in each block it wrote
    one in, a value read once is written where it is read, as `copies` writes it, since
    the work an abstraction took the place of may have read it more than once, and a read
    through a pointer with a number added to it is an index, as `operators` writes it;
    and a rotation's count is read through to what it was masked or negated from. First, a
    local array given its first values by stores is declared with them, and a call through
    such an array of the program's functions is given only as many values as they take,
    and a table of numbers in data nothing writes that is read at indices the function
    bounds is declared as a constant array of what the program holds there. Last, such an
    array of functions that is only called through is typed as an array of pointers to the
    type they have, and a `min` of a `max` of numbers is a `clamp`."""

    name = "abstractions"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        # A function built by hand, with no program, is taken to be little-endian.
        bigendian = context is not None and context.analysis.language.bigendian
        program = None if context is None else context.analysis.program
        for op in module.ops:
            if isinstance(op, clike.FuncOp):
                arrays_started(op, bigendian)
                lists_named(op, context)
                tables(op, program, bigendian)
        calls = [op for op in module.walk() if isinstance(op, clike.CallOp)]
        cut = set() if program is None else {table_call_cut(op, program) for op in calls}
        rewritten(module, LOOPS)
        rewritten(module, RULES)
        for block in statement_blocks(module):
            swaps(block)
        fors = [loop for op in module.ops if isinstance(op, clike.FuncOp) for loop in walks(op)]
        made = cut | {
            written_in(op) for op in module.walk() if isinstance(op, cs.ApplyOp | cs.SwapOp)
        }
        made |= {loop.body.block for loop in fors}
        for op in module.ops:
            if isinstance(op, clike.FuncOp) and fors:
                numbers_read(op)
        made |= {filled(op) for op in list(module.walk()) if isinstance(op, clike.ForOp)}
        for block in statement_blocks(module):
            if block in made:
                tidied(block)
        for op in module.ops:
            if isinstance(op, clike.FuncOp) and program is not None:
                tables_typed(op, program)
        for op in list(module.walk()):
            if isinstance(op, cs.ApplyOp) and op.abstraction.data in TURNED:
                counted(op)
            elif isinstance(op, cs.ApplyOp) and op.abstraction.data in OTHER:
                clamped(op)
