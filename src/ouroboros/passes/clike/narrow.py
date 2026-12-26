"""Gives a variable the narrower type its reads ask of it, and one that only ever holds truths
the type `bool`.
After rev.ng's data layout analysis, read for its ideas; none of its code is here.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Attribute, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import never_itself
from ouroboros.passes.clike.expressions import number, user
from ouroboros.passes.clike.statements import stands_alone
from ouroboros.passes.context import FunctionContext


def written(assign: clike.AssignOp, kind: Attribute) -> None:
    """An assignment to a variable given the type `kind`: of a value of that type, or
    of 0, as it is; of one cast from that type, as it was before the cast; and of
    anything else, by a cast to it."""
    Rewriter.replace_value_with_new_type(assign.result, kind)
    value = assign.value
    if value.type == kind or number(value) == 0:
        return
    widened = value.owner
    if isinstance(widened, clike.CastOp) and widened.operand.type == kind:
        assign.set_operands([assign.place, widened.operand])
        Rewriter.erase_op(widened)
        return
    cast = clike.CastOp(operands=[value], result_types=[kind])
    block = assign.parent_block()
    assert block is not None
    block.insert_op_before(cast, assign)
    assign.set_operands([assign.place, cast.result])


def narrowed(place: SSAValue) -> Attribute | None:
    """The one whole number, no wider than a variable, that every read of it is cast to
    at once, where the variable is otherwise only set, by statements of their own."""
    held = clike.held(place)
    owner = place.owner
    if isinstance(owner, clike.LocalOp) and owner.init.blocks:
        return None
    kinds: set[Attribute] = set()
    for use in place.uses:
        op = use.operation
        if isinstance(op, clike.ReadOp):
            cut = user(op.result)
            kinds.add(cut.result.type if isinstance(cut, clike.CastOp) else held)
        elif not isinstance(op, clike.AssignOp) or op.op.data or not stands_alone(op):
            return None
    kind = kinds.pop() if len(kinds) == 1 else None
    if (
        not isinstance(kind, clike.IntType)
        or not isinstance(held, clike.IntType)
        or kind in (clike.BOOL, held)
    ):
        return None
    return kind if kind.bits.data <= held.bits.data else None


def narrow(place: SSAValue, kind: Attribute) -> None:
    """A variable made the whole number its reads cast it to: each read is that number
    as it is, and what is set to it is cast to it, as C casts it anyway."""
    made = Rewriter.replace_value_with_new_type(place, clike.LValueType(kind))
    for op in [use.operation for use in list(made.uses)]:
        if isinstance(op, clike.AssignOp):
            written(op, kind)
            continue
        read = Rewriter.replace_value_with_new_type(op.results[0], kind)
        cut = user(read)
        assert cut is not None
        cut.results[0].replace_all_uses_with(read)
        Rewriter.erase_op(cut)
    # What cut the variable to that number copies it to itself by now.
    never_itself(made)


def zero_or_one(value: SSAValue) -> bool:
    """A value that is 0 or 1: a truth, or one of those two numbers."""
    return value.type == clike.BOOL or number(value) in (0, 1)


def flag(place: SSAValue) -> bool:
    """A variable of a whole number that is set to truths alone, by statements of their
    own, and is otherwise only read: a `bool` holds all it holds. One only ever set to
    0 is taken for a number that stays 0."""
    owner = place.owner
    held = clike.bare(clike.held(place))
    if (
        not isinstance(owner, clike.LocalOp)
        or owner.init.blocks
        or not isinstance(held, clike.IntType)
    ):
        return False
    uses = [use.operation for use in place.uses]
    sets = [op for op in uses if isinstance(op, clike.AssignOp)]
    if not all(isinstance(op, clike.ReadOp | clike.AssignOp) for op in uses):
        return False
    if any(op.op.data or not stands_alone(op) or not zero_or_one(op.value) for op in sets):
        return False
    return any(number(op.value) != 0 for op in sets)


def flagged(place: SSAValue) -> None:
    """A variable made a `bool`, and what reads it and what is set to it truths."""
    made = Rewriter.replace_value_with_new_type(place, clike.LValueType(clike.BOOL))
    for op in [use.operation for use in list(made.uses)]:
        if isinstance(op, clike.ReadOp):
            Rewriter.replace_value_with_new_type(op.result, clike.BOOL)
        elif isinstance(op, clike.AssignOp):
            Rewriter.replace_value_with_new_type(op.value, clike.BOOL)


@register_pass
class Narrow:
    """Makes a variable whose every read is cast at once to one whole number, no wider
    than it, that number, so that `x = f(); g((uint32_t)x);` reads `x = f(); g(x);` with
    `x` of 32 bits: C casts what is set to it as each read did. A variable set to
    nothing but truths, 0 and 1 is made a `bool`, the flag it is."""

    name = "narrow"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for op in list(module.walk()):
            if not isinstance(op, clike.ParamOp | clike.LocalOp):
                continue
            if kind := narrowed(op.result):
                narrow(op.result, kind)
            elif flag(op.result):
                flagged(op.result)
