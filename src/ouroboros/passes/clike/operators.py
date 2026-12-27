"""Writes an expression by the operators C's family has for it: an assignment that reads the
place it writes as `x += y` or `x++`, a choice between a truth and 0 or 1 as `&&` or `||`, a
number compared with something else on the right, and a cast C makes anyway not at all.
After rev.ng's Clift transforms, read for their ideas; none of their code is here.
"""

from __future__ import annotations

from typing import cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.dialects.clike import OPPOSITE
from ouroboros.passes.clike.effects import effects, told, used
from ouroboros.passes.clike.effects import stepped as steps
from ouroboros.passes.clike.expressions import (
    drop,
    negated,
    number,
    reads,
    tree,
    truth,
)
from ouroboros.passes.clike.statements import stands_alone
from ouroboros.passes.context import FunctionContext

# Operators C has a compound assignment for, and those whose sides can change places.
COMPOUND = frozenset({"+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>"})
COMMUTES = frozenset({"+", "*", "&", "|", "^"})
# A comparison, and the one that asks the same with its sides the other way round.
MIRRORED = {"==": "==", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}


def trades(sum_: clike.BinaryOp) -> bool:
    """Whether the right side, which reads a place, may as well be worked out first: in
    `f() + x` not where `f` may change `x`."""
    work, read = tree(sum_.lhs), tree(sum_.rhs)
    return not (steps(work) & used(read) or (effects(work) and any(told(op, work) for op in read)))


def compound(assign: clike.AssignOp) -> None:
    """`x = x op y` as `x op= y`, and `x = x + y - z` as `x += y - z`, which is the same
    in the arithmetic of whole numbers that wrap, and not in that of floating-point ones,
    where each sum is rounded."""
    top = assign.value.owner
    if assign.op.data or not isinstance(top, clike.BinaryOp) or top.op.data not in COMPOUND:
        return
    place = assign.place
    symbol = top.op.data
    if reads(top.lhs, place) or (symbol in COMMUTES and reads(top.rhs, place) and trades(top)):
        rest = top.rhs if reads(top.lhs, place) else top.lhs
        assign.set_operands([place, rest])
        drop(top.result)
    elif isinstance(top.result.type, clike.FloatType):
        return
    else:
        bottom = top
        while bottom.op.data in ("+", "-") and isinstance(bottom.lhs.owner, clike.BinaryOp):
            bottom = bottom.lhs.owner
        if bottom is top or bottom.op.data != "+" or not reads(bottom.lhs, place):
            return
        # (x + a) - b is x + (a - b): the place comes out from the foot of the chain.
        bottom.result.replace_all_uses_with(bottom.rhs)
        drop(bottom.result)
        symbol = "+"
    assign.properties["op"] = StringAttr(symbol)


def stepped(assign: clike.AssignOp) -> None:
    """`x += 1` as `x++`, or as `++x` where the value it gives is read."""
    one = cast(Operation, assign.value.owner)
    if assign.op.data not in ("+", "-") or number(assign.value) != 1:
        return
    properties = {"op": assign.op, "post": IntAttr(int(stands_alone(assign)))}
    step = clike.StepOp(
        operands=[assign.place], properties=properties, result_types=[assign.result.type]
    )
    Rewriter.replace_op(assign, step)
    drop(one.results[0])


def stepped_first(total: clike.BinaryOp) -> None:
    """`p++ + 1` as `++p`, and `p-- - 1` as `--p`."""
    step = total.lhs.owner
    if not isinstance(step, clike.StepOp) or not step.post.data or total.op != step.op:
        return
    if number(total.rhs) == 1 and total.result.type == step.result.type:
        one = total.rhs
        step.properties["post"] = IntAttr(0)
        total.result.replace_all_uses_with(step.result)
        Rewriter.erase_op(total)
        drop(one)


def logical(select: clike.SelectOp) -> None:
    """`t ? 1 : u` as `t || u` and `t ? u : 0` as `t && u`, and `t ? 0 : u` and
    `t ? u : 1` as the same with `t` turned over, where `u` is a truth: each works out
    `u` exactly when the choice would. It is made a number again where `u` was."""
    test, then, otherwise = select.operands
    if number(then) in (0, 1):
        constant, given = then, otherwise
    else:
        constant, given = otherwise, then
    other = truth(given)
    if number(constant) not in (0, 1) or other is None:
        return
    symbol = "||" if number(constant) else "&&"
    # `t ? 0 : u` and `t ? u : 1` work out `u` where `t` is false.
    left = negated(test) if (constant is then) == (symbol == "&&") else test
    made = clike.BinaryOp(
        operands=[left, other], properties={"op": StringAttr(symbol)}, result_types=[clike.BOOL]
    )
    if given is other:
        Rewriter.replace_op(select, made)
    else:
        whole = clike.CastOp(operands=[made.result], result_types=[select.result.type])
        Rewriter.replace_op(select, [made, whole])
    drop(constant)
    drop(given)


def tested(op: clike.BinaryOp) -> None:
    """A truth made a number and compared with 0 as the truth, and a choice with 0 that
    is compared with 0 as `joined` writes it."""
    symbol = op.op.data
    if symbol not in ("==", "!=") or op.floating is not None or number(op.rhs) != 0:
        return
    if (held := truth(op.lhs)) is not None:
        op.result.replace_all_uses_with(held if symbol == "!=" else negated(held))
        drop(op.result)
    elif isinstance(select := op.lhs.owner, clike.SelectOp) and 0 in map(
        number, select.operands[1:]
    ):
        joined(op, select)


def joined(op: clike.BinaryOp, select: clike.SelectOp) -> None:
    """`(t ? x : 0) != 0` as `t && x != 0` and `(t ? x : 0) == 0` as `!t || x == 0`, and
    the same with the arms the other way round: each works out `x` exactly when the choice
    would."""
    symbol, zero = op.op.data, op.rhs
    test, then, otherwise = select.operands
    last = number(otherwise) == 0
    left = test if last == (symbol == "!=") else negated(test)
    right = clike.BinaryOp(
        operands=[then if last else otherwise, zero],
        properties={"op": StringAttr(symbol)}, result_types=[clike.BOOL],
    )  # fmt: skip
    both = StringAttr("&&" if symbol == "!=" else "||")
    made = clike.BinaryOp(
        operands=[left, right.result], properties={"op": both}, result_types=[clike.BOOL]
    )
    Rewriter.replace_op(op, [right, made])
    drop(select.result)


def turns_freely(value: SSAValue) -> bool:
    """Whether `negated` turns a truth over without making a `!`."""
    op = value.owner
    if isinstance(op, clike.UnaryOp):
        return op.op.data == "!"
    if not isinstance(op, clike.BinaryOp):
        return False
    if op.op.data in ("&&", "||"):
        return all(turns_freely(side) for side in op.operands)
    return op.floating is None and op.op.data in OPPOSITE


def pushed(op: clike.UnaryOp) -> None:
    """`!(a < b)` as `a >= b`, and `!(a < b || !c)` as `a >= b && c`: a `!` taken into
    what it turns over, where that makes no other."""
    inner = op.operand
    if op.op.data != "!" or not isinstance(inner.owner, clike.BinaryOp) or not turns_freely(inner):
        return
    op.result.replace_all_uses_with(negated(inner))
    Rewriter.erase_op(op)


def mirrored(op: clike.BinaryOp) -> None:
    """`1 < x` as `x > 1`: a number compared with something else goes on the right,
    where a reader looks for it. A number reads nothing and changes nothing, so which
    side is worked out first tells nothing."""
    symbol = op.op.data
    if symbol in MIRRORED and number(op.lhs) is not None and number(op.rhs) is None:
        op.set_operands([op.rhs, op.lhs])
        op.properties["op"] = StringAttr(MIRRORED[symbol])


def keeps_every(kind: Attribute, given: Attribute) -> bool:
    """Whether every number of the whole number type `given` is one of `kind` too, so
    that converting one to `kind` keeps it. A truth is a number of one bit here, which
    keeps 0 and 1 and no other."""
    if not isinstance(kind, clike.IntType) or not isinstance(given, clike.IntType):
        return False
    bits, before = kind.bits.data, given.bits.data
    if given.signed.data:
        return bool(kind.signed.data) and bits >= before
    return bits > before or (bits == before and not kind.signed.data)


def straight(kind: Attribute, middle: Attribute, given: Attribute) -> bool:
    """Whether converting a whole number of the type `given` to `middle` and then to
    `kind` gives what converting it straight to `kind` does: `middle` has at least the
    bits of `kind`, of which C keeps the low ones either way, or keeps every number of
    `given`. What a truth becomes is any bit set, which its low bits do not tell, so the
    last conversion may not make one."""
    if not isinstance(kind, clike.IntType) or not isinstance(middle, clike.IntType):
        return False
    if kind == clike.BOOL or not isinstance(given, clike.IntType):
        return False
    return middle.bits.data >= kind.bits.data or keeps_every(middle, given)


def through(op: clike.CastOp) -> None:
    """A cast of a cast made one where `straight` says it converts the same, and no cast
    at all where what the inner cast is given is of the outer type."""
    inner = op.operand.owner
    if not isinstance(inner, clike.CastOp):
        return
    given = clike.bare(inner.operand.type)
    if not straight(op.result.type, inner.result.type, given):
        return
    op.operands[0] = inner.operand
    drop(inner.result)
    if given == op.result.type:
        op.result.replace_all_uses_with(op.operand)
        Rewriter.erase_op(op)


def dereferenced(op: clike.DerefOp) -> None:
    """`*(p + i)` as `p[i]`, for a whole number `i`: what it is added to is the pointer."""
    sum_ = op.pointer.owner
    if not isinstance(sum_, clike.BinaryOp) or sum_.op.data != "+":
        return
    if not isinstance(sum_.rhs.type, clike.IntType):
        return
    made = clike.SubscriptOp(operands=[sum_.lhs, sum_.rhs], result_types=[op.result.type])
    Rewriter.replace_op(op, made)
    Rewriter.erase_op(sum_)


@register_pass
class Operators:
    """Writes the operators of C's family where they say more: `x op= y`, `x++` or `x--` for
    an assignment that reads the place it writes, `&&` or `||` for a choice between a truth
    and 0 or 1 or for one with 0 that is compared with 0, a truth for one compared with 0,
    `!` taken into the comparisons it turns over, a number compared with something else on
    the right, one cast for a cast of a cast where converting straight gives the same, and
    `p[i]` for `*(p + i)`."""

    name = "operators"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for op in list(module.walk()):
            if op.parent_block() is None:
                continue  # taken away by the rewrite of an expression it was in
            if isinstance(op, clike.AssignOp):
                compound(op)
                stepped(op)
            elif isinstance(op, clike.SelectOp):
                logical(op)
            elif isinstance(op, clike.UnaryOp):
                pushed(op)
            elif isinstance(op, clike.BinaryOp):
                mirrored(op)
                stepped_first(op)
                tested(op)
            elif isinstance(op, clike.CastOp):
                through(op)
            elif isinstance(op, clike.DerefOp):
                dereferenced(op)
