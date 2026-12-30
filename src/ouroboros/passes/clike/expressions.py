"""Questions about an expression of the tree that the passes over it share, and the small
changes they make to one: whether two are alike, what reads a place, what works a value out,
and the opposite of a truth.
"""

from __future__ import annotations

from collections.abc import Mapping

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import Attribute, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.dialects.clike import OPPOSITE

# Operations that work out one value wherever they stand in an expression, which has
# no effect before its last operation.


def same(a: SSAValue, b: SSAValue, alias: Mapping[SSAValue, SSAValue] | None = None) -> bool:
    """Whether two values of one expression are one value: the same, or worked out alike,
    with a place `alias` maps taken for the place it maps to, and not for itself."""
    if (alias.get(a, a) if alias else a) is b:
        return True
    x, y = a.owner, b.owner
    if not isinstance(x, clike.Plain) or type(x) is not type(y) or a.type != b.type:
        return False
    assert isinstance(y, Operation)
    return (
        x.properties == y.properties
        and len(x.operands) == len(y.operands)
        and all(same(p, q, alias) for p, q in zip(x.operands, y.operands, strict=True))
    )


def reads(value: SSAValue, place: SSAValue) -> bool:
    owner = value.owner
    return isinstance(owner, clike.ReadOp) and same(owner.place, place)


def bits(value: SSAValue) -> int:
    """How wide a whole number, or a place that holds one, is; 0 for anything else."""
    kind = clike.bare(clike.held(value))
    return kind.bits.data if isinstance(kind, clike.IntType) else 0


def number(value: SSAValue) -> int | None:
    """The whole number a constant is."""
    owner = value.owner
    whole = isinstance(owner, clike.ConstOp) and not isinstance(owner.result.type, clike.FloatType)
    return owner.value.data if whole else None


def drop(value: SSAValue) -> None:
    """Take away what works out `value` once nothing reads it, and so on down."""
    owner = value.owner
    if value.uses or not isinstance(owner, clike.Plain):
        return
    operands = list(owner.operands)
    Rewriter.erase_op(owner)
    for operand in operands:
        drop(operand)


def tree(value: SSAValue) -> list[Operation]:
    """The operations of an expression that work out `value`."""
    op = value.owner
    if not isinstance(op, Operation) or isinstance(op, clike.Variable):
        return []
    return [op, *(found for operand in op.operands for found in tree(operand))]


def expression(region: Region) -> Operation | None:
    """The operation an expression region ends in."""
    value = clike.expression_of(region)
    owner = None if value is None else value.owner
    return owner if isinstance(owner, Operation) else None


def before_cast(value: SSAValue) -> SSAValue:
    """What a whole number of more than one bit was before it was cast: 0 and 1 stay what
    they were."""
    cut = value.owner
    return cut.operand if isinstance(cut, clike.CastOp) and bits(value) > 1 else value


def truth(value: SSAValue) -> SSAValue | None:
    """The truth a value is, by itself or as a whole number."""
    value = before_cast(value)
    return value if value.type == clike.BOOL else None


def negated(value: SSAValue, truth: bool = True) -> SSAValue:
    """The opposite truth of `value`, made by changing its expression where it can. Where
    what is read is a number and not only a truth (`truth` false), `!x` turns over to
    `x` only where `x` is 0 or 1."""
    op = value.owner
    assert isinstance(op, Operation)
    if (
        isinstance(op, clike.UnaryOp)
        and op.op.data == "!"
        and (truth or op.operand.type == clike.BOOL)
    ):
        return op.operand
    if isinstance(op, clike.BinaryOp) and op.floating is None and op.op.data in OPPOSITE:
        op.properties["op"] = StringAttr(OPPOSITE[op.op.data])
        return value
    if isinstance(op, clike.BinaryOp) and op.op.data in ("&&", "||"):
        # De Morgan: the negation goes to both sides and the operator turns over.
        old = list(op.operands)
        op.set_operands([negated(side) for side in old])
        for side in old:
            drop(side)
        op.properties["op"] = StringAttr("||" if op.op.data == "&&" else "&&")
        return value
    made = clike.UnaryOp(
        operands=[value], properties={"op": StringAttr("!")}, result_types=[clike.BOOL]
    )
    block = op.parent_block()
    assert block is not None
    block.insert_op_after(made, op)
    return made.result


def turned_test(guard: clike.IfOp) -> Region:
    """The test of `guard`, the other way round, in a region of its own."""
    cond = Region()
    guard.cond.move_blocks(cond)
    old = clike.expression_of(cond)
    yielded = cond.block.last_op
    assert old is not None and yielded is not None
    yielded.set_operands([negated(old)])
    drop(old)
    return cond


def variable(place: SSAValue) -> bool:
    """Whether a place is a variable whose address is never taken, so that only the
    function's own statements read and write it."""
    return (
        isinstance(place.owner, clike.Variable)
        and place.owner.exposed is None
        and not isinstance(clike.held(place), clike.ArrayType)
        and not any(isinstance(use.operation, clike.AddrOp) for use in place.uses)
    )


def uncast(address: SSAValue) -> SSAValue:
    """What an address is made of by casts that keep all of it."""
    while isinstance(made := address.owner, clike.CastOp) and bits(made.operand) in (0, 64):
        address = made.operand
    return address


def size_of(kind: Attribute) -> int | None:
    """The bytes a number of type `kind` takes, where it takes whole bytes."""
    if isinstance(kind, clike.FloatType):
        return kind.width.data // 8
    if isinstance(kind, clike.IntType) and kind.bits.data % 8 == 0:
        return kind.bits.data // 8
    return None


def user(value: SSAValue) -> Operation | None:
    """The one operation that reads a value of an expression."""
    uses = list(value.uses)
    return uses[0].operation if len(uses) == 1 else None


def handed_on(value: SSAValue) -> bool:
    """Whether a value is only passed to a call, cast, or compared with 0."""
    for use in value.uses:
        op = use.operation
        compared = isinstance(op, clike.BinaryOp) and op.op.data in ("==", "!=")
        if not isinstance(op, clike.CallOp | clike.CastOp) and not (
            compared and number(op.operands[1 - use.index]) == 0
        ):
            return False
    return True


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


def is_mask(op: clike.ConstOp) -> bool:
    """Whether a constant is printed as a mask is: on the right of `&`, `|` or `^`."""
    return any(
        isinstance(use.operation, clike.BinaryOp)
        and use.index == 1
        and use.operation.op.data in "&|^"
        for use in op.result.uses
    )
