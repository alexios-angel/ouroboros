"""Leaves out the casts C makes without being told, which the tree has written out: of what is
set to a place or given back, of the narrower side of an operator, of an index, and of what a
function of the printf family reads the same without it.
"""

from __future__ import annotations

from xdsl.dialects.builtin import IntAttr, ModuleOp
from xdsl.ir import Attribute, SSAValue
from xdsl.rewriter import Rewriter

import ouroboros.abi.printf as printf
from ouroboros.abi import prototypes
from ouroboros.abi.libraries import library_function
from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import drop, number
from ouroboros.passes.clike.operators import COMPOUND, MIRRORED, keeps_every, straight
from ouroboros.passes.context import FunctionContext

# Operators that convert both sides to one type before they are worked out; a shift
# does not.
CONVERTED = COMPOUND - {"<<", ">>"} | frozenset(MIRRORED)


def implied(op: clike.CastOp, returns: Attribute) -> None:
    """A cast from one whole number to another marked as one C makes anyway, so that it
    is not written: of all of what is assigned to a place, or given back by a function,
    where converting straight to the type of the place, or of what the function gives
    back, gives the same, which C then does; and of one side of an operator, widened to
    at least an `int` of the type of a variable on the other side, which C widens in the
    same way before it works the operator out, for `x += y` as for `x + y`."""
    inner, kind = clike.bare(op.operand.type), op.result.type
    if not isinstance(inner, clike.IntType) or not isinstance(kind, clike.IntType):
        return
    user = next((use.operation for use in op.result.uses), None)
    if isinstance(user, clike.AssignOp) and not user.op.data:
        wanted = clike.held(user.place)
    elif isinstance(user, clike.YieldOp) and isinstance(user.parent_op(), clike.ReturnOp):
        wanted = returns
    elif (
        isinstance(user, clike.BinaryOp | clike.AssignOp) and inner.bits.data < kind.bits.data >= 32
    ):
        if beside(user, op.result) != kind:
            return
        wanted = kind
    else:
        return
    if not straight(wanted, kind, inner):
        return
    if wanted != kind:
        Rewriter.replace_value_with_new_type(op.result, wanted)
    op.properties["implicit"] = IntAttr(1)


def kept(cast: clike.CastOp) -> bool:
    """Whether a cast between whole numbers keeps the number it is given: of a type every
    number of which is one of its own, or masked to fewer bits than make it negative."""
    kind, given = cast.result.type, clike.bare(cast.operand.type)
    if keeps_every(kind, given):
        return True
    masked = cast.operand.owner
    if not isinstance(kind, clike.IntType) or not isinstance(given, clike.IntType):
        return False
    if not isinstance(masked, clike.BinaryOp) or masked.op.data != "&":
        return False
    mask = number(masked.rhs)
    return mask is not None and 0 <= mask < 1 << (kind.bits.data - kind.signed.data)


def indexed(op: clike.SubscriptOp) -> None:
    """No cast on an index that keeps the number it is given, as C indexes by the
    number."""
    while isinstance(cast := op.index.owner, clike.CastOp) and kept(cast):
        op.operands[1] = cast.operand
        drop(cast.result)


def beside(user: clike.BinaryOp | clike.AssignOp, side: SSAValue) -> Attribute | None:
    """What a variable on the other side of `user` from `side` holds, where `user` is an
    operator C works out with both sides converted to one type."""
    if user.op.data not in CONVERTED:
        return None
    if isinstance(user, clike.AssignOp):
        return clike.held(user.place)
    if user.floating is not None:
        return None
    other = (user.rhs if user.lhs is side else user.lhs).owner
    return clike.held(other.place) if isinstance(other, clike.ReadOp) else None


def read_of(op: clike.CallOp, context: FunctionContext) -> dict[int, int]:
    """How many bits a function of the printf family reads of each argument after its
    format, by where that is, as the format's text says: `printf.REAL` of a floating-point
    number. Nothing for any other call, or where the text is not known."""
    name = op.callee.data if op.callee else ""
    known = prototypes.known(name)
    if known is None or known.format is None or known.scans:
        return {}
    analysis, arguments = context.analysis, op.arguments
    template = arguments[known.format].owner if known.format < len(arguments) else None
    if not isinstance(template, clike.StringOp) or not library_function(analysis.program, name):
        return {}
    windows = analysis.program.meta("os") == "windows"
    read = printf.takes(template.text.data, word=analysis.pointer_size, windows=windows)
    return dict(enumerate(read or (), known.format + 1))


def formatted(op: clike.CallOp, context: FunctionContext) -> None:
    """No cast on an argument that a function of the printf family reads at as many
    bits without it."""
    read = read_of(op, context)
    # A call may be given fewer arguments than its format asks for, or more.
    for index, value in enumerate(op.arguments):
        bits = read.get(index, printf.REAL)
        while isinstance(cast := value.owner, clike.CastOp) and unneeded(cast, bits):
            value = cast.operand
            cast.result.replace_all_uses_with(value)
            Rewriter.erase_op(cast)


def unneeded(cast: clike.CastOp, bits: int) -> bool:
    """Whether a function that reads `bits` bits of an argument reads the same without
    this cast between whole numbers: the cast makes at least that many bits, and C
    gives its operand as that many, widened to an `int` where it is narrower."""
    inner, outer = cast.operand.type, cast.result.type
    if not isinstance(inner, clike.IntType) or not isinstance(outer, clike.IntType):
        return False
    return max(inner.bits.data, 32) == bits <= outer.bits.data


@register_pass
class Casts:
    """Leaves out the casts C makes by itself. Which of them say what C would not do is for
    `c_convert` to find, which writes those again."""

    name = "c_casts"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        returns = next(op for op in module.ops if isinstance(op, clike.FuncOp)).returns
        for op in list(module.walk()):
            if op.parent_block() is None:
                continue  # taken out with what read it
            if isinstance(op, clike.CastOp):
                implied(op, returns)
            elif isinstance(op, clike.SubscriptOp):
                indexed(op)
            elif isinstance(op, clike.CallOp):
                formatted(op, context)
