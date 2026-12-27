"""Writes out what Java's rules ask for and C's do not.

The passes before this one may ask a number whether it is not 0, take a truth for a number, and
leave a number to be cut where it is put in a narrower place. Java has a type for truths that
is none of its numbers, and cuts no number that it is not told to.
"""

from __future__ import annotations

from collections.abc import Callable

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import drop, negated, number, placed, replaced
from ouroboros.passes.clike.operators import keeps_every
from ouroboros.passes.context import FunctionContext

INT = clike.IntType.of(32, True)
Number = clike.IntType | clike.FloatType


def is_unsigned(kind: Attribute) -> bool:
    """Whether a type is one of the numbers without a sign that Java lacks."""
    return isinstance(kind, clike.IntType) and kind.bits.data >= 32 and not kind.signed.data


def with_sign(kind: Attribute) -> Attribute:
    """The type that Java has for the numbers of another: one without a sign that it lacks is
    kept in the one with it."""
    if isinstance(kind, clike.IntType) and is_unsigned(kind):
        return clike.IntType.of(kind.bits.data, True)
    return kind


def widens(kind: Attribute, wanted: Attribute) -> bool:
    """Whether Java puts a number of one type where one of another goes by itself."""
    if isinstance(wanted, clike.FloatType):
        real = isinstance(kind, clike.FloatType)
        return isinstance(kind, clike.IntType) or (real and kind.width.data <= wanted.width.data)
    return keeps_every(with_sign(wanted), with_sign(kind))


def constant(value: int, kind: Attribute, before: Operation) -> SSAValue:
    made = clike.ConstOp(properties={"value": IntAttr(value)}, result_types=[kind])
    placed(made, before)
    return made.result


def is_not_nothing(value: SSAValue, before: Operation) -> SSAValue:
    """`x != 0`, or `x != null`."""
    made = clike.BinaryOp(
        operands=[value, constant(0, value.type, before)],
        properties={"op": StringAttr("!=")},
        result_types=[clike.BOOL],
    )
    placed(made, before)
    return made.result


def one_or_none(value: SSAValue, kind: Attribute, before: Operation) -> SSAValue:
    """`t ? 1 : 0`."""
    sides = [constant(side, kind, before) for side in (1, 0)]
    made = clike.SelectOp(operands=[value, *sides], result_types=[kind])
    placed(made, before)
    return made.result


def cast(value: SSAValue, kind: Attribute, before: Operation) -> SSAValue:
    made = clike.CastOp(operands=[value], result_types=[kind])
    placed(made, before)
    return made.result


def converted(value: SSAValue, wanted: Attribute, before: Operation) -> SSAValue:
    """`value` as Java takes it where one of type `wanted` goes."""
    kind, known = value.type, number(value)
    if kind == wanted or not isinstance(wanted, Number):
        return value
    if known is not None and isinstance(wanted, clike.IntType) and isinstance(kind, clike.IntType):
        return constant(known, wanted, before)
    if wanted == clike.BOOL:
        return is_not_nothing(value, before)
    if kind == clike.BOOL:
        return one_or_none(value, wanted, before)
    if not isinstance(kind, Number) or widens(kind, wanted):
        return value
    return cast(value, wanted, before)


def of_statement(holder: Operation | None, op: Operation, returns: Attribute) -> Attribute | None:
    """The type a statement needs the expression that `op` ends to have."""
    if isinstance(holder, clike.IfOp | clike.Loop) and op.parent_region() is holder.cond:
        return clike.BOOL
    if isinstance(holder, clike.ReturnOp):
        return returns
    if isinstance(holder, clike.SwitchOp):
        return INT
    return clike.held(holder.result) if isinstance(holder, clike.LocalOp) else None


def compared_with(op: clike.BinaryOp, index: int) -> Attribute | None:
    """The type a comparison needs one side to have. Two truths may be the same or not, and so
    may a truth and a 0 or 1, which is one as well then; any other truth is taken as a number."""
    own, other = op.operands[index], op.operands[1 - index]
    kinds = {own.type, other.type}
    truths = all(side.type == clike.BOOL or number(side) in (0, 1) for side in (own, other))
    if clike.BOOL in kinds and truths and op.op.data in ("==", "!="):
        return clike.BOOL
    return (kinds - {clike.BOOL} or {INT}).pop() if own.type == clike.BOOL else None


def put_into(op: clike.AssignOp) -> Attribute | None:
    """The type an assignment needs its value to have. One with an operator works that out
    first and cuts what it gives by itself, so only truths and numbers are told apart."""
    place = clike.held(op.place)
    apart = (place == clike.BOOL) != (op.value.type == clike.BOOL)
    return place if apart or not op.op.data else None


def wanted_by(op: Operation, index: int, returns: Attribute) -> Attribute | None:
    """The type an operation needs its operand `index` to have; None where any will do."""
    match op:
        case clike.YieldOp():
            return of_statement(op.parent_op(), op, returns)
        case clike.BinaryOp(op=StringAttr(data="&&" | "||")):
            return clike.BOOL
        case clike.UnaryOp(op=StringAttr(data="!")):
            return clike.BOOL
        case clike.SelectOp() if index == 0:
            return clike.BOOL
        case clike.BinaryOp() if op.op.data in clike.OPPOSITE:
            return compared_with(op, index)
        case clike.BinaryOp(op=StringAttr(data="<<" | ">>")) | clike.SubscriptOp() if index == 1:
            return INT
        case clike.BinaryOp() | clike.UnaryOp() | clike.SelectOp():
            return op.results[0].type
        case clike.AssignOp() if index == 1:
            return put_into(op)
    return None


def widened_to(op: Operation, index: int, returns: Attribute) -> Attribute | None:
    """The type Java itself widens a number to where an operation takes it as operand `index`;
    None where it does not, or where that is not looked into."""
    match op:
        case clike.BinaryOp(op=StringAttr(data="<<" | ">>")) | clike.UnaryOp():
            return INT
        case clike.BinaryOp():
            other = op.operands[1 - index]
            # Of two that are widened, one has to say so.
            beside = isinstance(other.owner, clike.CastOp) and other.owner.implicit is not None
            return None if beside else other.type
        case clike.AssignOp() if index == 1 and op.op.data not in ("", "<<", ">>"):
            return clike.held(op.place)  # worked out as `place op value` is
        case clike.SelectOp():
            return None
    return wanted_by(op, index, returns)


def told(op: Operation, returns: Attribute) -> None:
    """Have each operand of an operation be of the type that Java needs there."""
    for index, value in enumerate(op.operands):
        wanted = wanted_by(op, index, returns)
        made = value if wanted is None else converted(value, wanted, op)
        if made is not value:
            op.operands[index] = made
            drop(value)
    if isinstance(op, clike.UnaryOp) and op.op.data == "!":
        inner = op.operand
        if isinstance(inner.owner, clike.BinaryOp) and negated(inner) is inner:
            replaced(op, inner, [])


def cast_told(op: Operation, returns: Attribute) -> None:
    """A cast to a truth, or of one, as Java has it."""
    if not isinstance(op, clike.CastOp):
        return
    if (op.operand.type == clike.BOOL) != (op.result.type == clike.BOOL):
        replaced(op, converted(op.operand, op.result.type, op), [])


def passed(op: Operation, returns: Attribute) -> None:
    """Have what a call passes say which of several methods is meant: a cast is written, and so
    is that of a number, which by itself is an `int`."""
    if not isinstance(op, clike.CallOp | clike.NewOp):
        return
    for index, value in enumerate(op.operands):
        kind, known = value.type, number(value)
        if isinstance(value.owner, clike.CastOp):
            value.owner.implicit = None
        elif known is not None and kind in (clike.IntType.of(8, True), clike.IntType.of(16, True)):
            op.operands[index] = cast(constant(known, INT, op), kind, op)
            drop(value)


def implied(op: Operation, returns: Attribute) -> None:
    """Mark a cast that Java makes by itself: of a number that is put in a wider place, or
    that an operator takes beside one of the wider type."""
    if not isinstance(op, clike.CastOp) or not widens(op.operand.type, op.result.type):
        return
    use = next(iter(op.result.uses), None)
    if use is None or clike.BOOL in (op.operand.type, op.result.type):
        return
    wanted = widened_to(use.operation, use.index, returns)
    if wanted is not None and with_sign(wanted) == with_sign(op.result.type):
        op.implicit = IntAttr(1)


# What is done to every operation of a function, one after another.
STEPS: tuple[Callable[[Operation, Attribute], None], ...] = (cast_told, passed, told, implied)


def write_out(function: clike.FuncOp) -> None:
    for step in STEPS:
        for op in list(function.walk()):
            step(op, function.returns)


def told_apart(function: clike.FuncOp) -> None:
    """Give a variable another name where one of its name can be seen: C lets a block have its
    own `i` beside that of the block around it, and Java does not."""
    variables = [op for op in function.walk() if isinstance(op, clike.Variable)]
    names = {op.sym_name.data for op in variables}
    for index, op in enumerate(variables):
        name, count = op.sym_name.data, 1
        # What stands before it in a block that holds it, it sees.
        seen = {
            other.sym_name.data
            for other in variables[:index]
            if (block := other.parent_block()) is not None and block.find_ancestor_op_in_block(op)
        }
        while op.sym_name.data in seen or (count > 1 and op.sym_name.data in names):
            count += 1
            op.properties["sym_name"] = StringAttr(f"{name}_{count}")


@register_pass
class JavaConvert:
    """Tells truths from numbers, and cuts a number where Java has to be told to."""

    name = "java_convert"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for function in [op for op in module.ops if isinstance(op, clike.FuncOp)]:
            write_out(function)
            told_apart(function)
