"""Choices between two numbers that have a name: by their order a `min` or a `max`, a `min` of a
`max` of numbers a `clamp`, and one between a number and its negation by its sign an `abs`.
"""

from __future__ import annotations

from typing import cast

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.effects import effects, unread
from ouroboros.passes.clike.expressions import (
    bits,
    expression,
    number,
    placed,
    reads,
    replaced,
    same,
    variable,
)
from ouroboros.passes.clike.numbers import fit
from ouroboros.passes.clike.statements import assignment

# The comparisons a choice of the smaller or the larger is made by, and whether each,
# true, says its left side is the smaller.
SMALLER = {"<": True, "<=": True, ">": False, ">=": False}


# An abstraction found, and the values it is of.
Found = tuple[str, list[SSAValue]] | None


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
