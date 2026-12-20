"""Types for a raised function's variables from what is done with them: a variable whose
value is only ever an address read or written at one type is a pointer to that type.
After rev.ng's data layout analysis, read for its ideas; none of its code is here.
"""

from __future__ import annotations

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import c
from ouroboros.passes.c_idioms import drop
from ouroboros.passes.context import FunctionContext

COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">="})
# A number added to an address that is this large or larger is taken for the address of
# a table the variable indexes, not for the offset of a field in what it points at.
# ponytail: a structure of 4096 bytes or more is not seen through; the program's map of
# its memory would tell an address from an offset.
FIELDS = 4096


def size_of(kind: Attribute) -> int | None:
    """The bytes a whole number of type `kind` takes, where it takes whole bytes."""
    if isinstance(kind, c.IntType) and kind.bits.data % 8 == 0:
        return kind.bits.data // 8
    return None


def pointee(op: Operation | None) -> Attribute | None:
    """What a cast to a pointer points at, where that has a size."""
    if not isinstance(op, c.CastOp) or not isinstance(op.result.type, c.PointerType):
        return None
    kind = op.result.type.pointee
    return kind if size_of(kind) else None


def user(value: SSAValue) -> Operation | None:
    """The one operation that reads a value of an expression."""
    uses = list(value.uses)
    return uses[0].operation if len(uses) == 1 else None


def number_of(value: SSAValue) -> c.ConstOp:
    owner = value.owner
    assert isinstance(owner, c.ConstOp)
    return owner


def signed(value: SSAValue) -> int | None:
    """A number of an expression, as the signed whole number its bits are."""
    owner = value.owner
    kind = value.type
    if not isinstance(owner, c.ConstOp) or not isinstance(kind, c.IntType):
        return None
    number = owner.value.data
    bits = kind.bits.data
    return number - (1 << bits) if number >= 0 and number >> (bits - 1) else number


def stride(op: Operation | None) -> int | None:
    """The bytes `p + k` or `p - k` adds to `p`, where `k` is a number, or the bytes
    each step of `i` adds in `p + i * k` or `p + (i << k)`."""
    if not isinstance(op, c.BinaryOp) or op.op.data not in ("+", "-"):
        return None
    number = signed(op.rhs)
    if number is not None:
        return None if abs(number) >= FIELDS else number if op.op.data == "+" else -number
    scale = op.rhs.owner
    if op.op.data == "-" or not isinstance(scale, c.BinaryOp):
        return None
    factor = signed(scale.rhs)
    if scale.op.data == "*" and factor is not None and factor > 0:
        return factor
    if scale.op.data == "<<" and factor is not None and 0 <= factor < 8:
        return 1 << factor
    return None


def variable(value: SSAValue) -> bool:
    return isinstance(value.owner, c.ParamOp | c.LocalOp)


def base(value: SSAValue) -> SSAValue | None:
    """The variable an address is worked out from: `p`, or `p` in a `p + k` of `stride`."""
    owner = value.owner
    if isinstance(owner, c.BinaryOp) and stride(owner) is not None:
        owner = owner.lhs.owner
    if isinstance(owner, c.ReadOp) and variable(owner.place):
        return owner.place
    return None


def zero(value: SSAValue) -> bool:
    owner = value.owner
    return isinstance(owner, c.ConstOp) and owner.value.data == 0


def statement(assign: c.AssignOp) -> bool:
    """Whether an assignment is a statement of its own, which nothing else reads."""
    yielded = user(assign.result)
    return isinstance(yielded, c.YieldOp) and isinstance(yielded.parent_op(), c.ExprOp)


class Evidence:
    """What the reads and writes of a function's variables say of the ones that hold
    addresses: which go together, by being copied or compared one to the other, which
    are read or written through at which type, what is added to them, and which are
    used in a way that only a whole number can be."""

    def __init__(self) -> None:
        self.parent: dict[SSAValue, SSAValue] = {}
        self.kinds: dict[SSAValue, set[Attribute]] = {}
        self.strides: dict[SSAValue, set[int]] = {}
        self.refused: set[SSAValue] = set()

    def find(self, place: SSAValue) -> SSAValue:
        while (above := self.parent.get(place, place)) is not place:
            place = above
        return place

    def join(self, a: SSAValue, b: SSAValue) -> None:
        a, b = self.find(a), self.find(b)
        if a is not b:
            self.parent[b] = a

    def note(self, place: SSAValue, kind: Attribute | None, moved: int = 0) -> None:
        self.kinds.setdefault(place, set()).update([kind] if kind else [])
        self.strides.setdefault(place, set()).add(moved)

    def read(self, place: SSAValue, read: c.ReadOp) -> None:
        """What one read of a variable, or an address worked out from it, says of it."""
        value = read.result
        reader = user(value)
        moved = 0
        if isinstance(reader, c.BinaryOp) and reader.lhs is value and stride(reader) is not None:
            moved = stride(reader) or 0
            value = reader.result
            reader = user(value)
        self.note(place, pointee(reader), moved)
        if pointee(reader):
            return
        if isinstance(reader, c.BinaryOp) and reader.op.data in COMPARISONS:
            self.compared(place, reader, value)
        elif isinstance(reader, c.AssignOp) and reader.value is value:
            self.copied(place, reader)
        elif not isinstance(reader, c.CallOp) or reader.callee is None:
            self.refused.add(place)

    def compared(self, place: SSAValue, comparison: c.BinaryOp, value: SSAValue) -> None:
        other = comparison.rhs if comparison.lhs is value else comparison.lhs
        if (found := base(other)) is not None:
            self.join(place, found)
        elif not zero(other) or comparison.op.data not in ("==", "!="):
            self.refused.add(place)

    def copied(self, place: SSAValue, assign: c.AssignOp) -> None:
        if variable(assign.place):
            self.join(place, assign.place)
        else:
            self.refused.add(place)

    def used(self, place: SSAValue, op: Operation, index: int) -> None:
        """What one use of a variable says of it: a read, an assignment, or neither."""
        if isinstance(op, c.ReadOp):
            self.read(place, op)
        elif not isinstance(op, c.AssignOp) or index or op.op.data or not statement(op):
            self.refused.add(place)

    def classes(self) -> dict[SSAValue, list[SSAValue]]:
        found: dict[SSAValue, list[SSAValue]] = {}
        for place in self.parent:
            found.setdefault(self.find(place), []).append(place)
        return found

    def kind_of(self, places: list[SSAValue]) -> Attribute | None:
        """The one type a class of variables is reached through, if they hold addresses."""
        if any(place in self.refused for place in places):
            return None
        widths = {c.held(place) for place in places}
        kinds = {kind for place in places for kind in self.kinds.get(place, ())}
        if len(kinds) != 1 or len(widths) != 1:
            return None
        width = widths.pop()
        if not isinstance(width, c.IntType) or width.signed.data:
            return None
        kind = kinds.pop()
        size = size_of(kind) or 0
        strides = {step for place in places for step in self.strides.get(place, ())}
        return kind if all(step % size == 0 for step in strides) else None


def gathered(function: c.FuncOp) -> Evidence:
    evidence = Evidence()
    declared = [op for op in function.body.block.ops if isinstance(op, c.ParamOp | c.LocalOp)]
    evidence.parent = {op.results[0]: op.results[0] for op in declared}
    for op in declared:
        place = op.results[0]
        if isinstance(op, c.LocalOp) and op.init.blocks:
            evidence.refused.add(place)
        for use in list(place.uses):
            evidence.used(place, use.operation, use.index)
    return evidence


def rescaled(sum_: c.BinaryOp, size: int) -> None:
    """`p + k`, `p - k`, `p + i * k` or `p + (i << k)` in bytes, written in elements of
    `size` bytes."""
    number = signed(sum_.rhs)
    if number is not None:
        moved = number if sum_.op.data == "+" else -number
        number_of(sum_.rhs).properties["value"] = IntAttr(abs(moved) // size)
        sum_.properties["op"] = StringAttr("-" if moved < 0 else "+")
        return
    scale = sum_.rhs.owner
    assert isinstance(scale, c.BinaryOp)
    factor = signed(scale.rhs) or 0
    multiplied = scale.op.data == "*"
    left = factor // size if multiplied else factor - size.bit_length() + 1
    if left == int(multiplied):
        sum_.set_operands([sum_.lhs, scale.lhs])
        drop(scale.result)
    else:
        number_of(scale.rhs).properties["value"] = IntAttr(left)


def reached(read: SSAValue, pointer: c.PointerType) -> None:
    """What reads a read of a variable made a pointer, written for one."""
    reader = user(read)
    if isinstance(reader, c.BinaryOp) and stride(reader) is not None and reader.lhs is read:
        rescaled(reader, size_of(pointer.pointee) or 1)
        read = Rewriter.replace_value_with_new_type(reader.result, pointer)
        reader = user(read)
        through = user(reader.results[0]) if pointee(reader) and reader else None
        if isinstance(through, c.DerefOp) and isinstance(read.owner, c.BinaryOp):
            subscript(read.owner, through)
            return
    if pointee(reader):
        assert reader is not None
        reader.results[0].replace_all_uses_with(read)
        Rewriter.erase_op(reader)


def subscript(sum_: c.BinaryOp, deref: c.DerefOp) -> None:
    """`*(p + i)` as `p[i]`, and `*(p - k)` as `p[-k]`."""
    index = sum_.rhs
    if sum_.op.data == "-":
        number_of(index).properties["value"] = IntAttr(-number_of(index).value.data)
    cast = deref.pointer.owner
    made = c.SubscriptOp(operands=[sum_.lhs, index], result_types=[deref.result.type])
    Rewriter.replace_op(deref, made)
    assert isinstance(cast, Operation)
    Rewriter.erase_op(cast)
    Rewriter.erase_op(sum_)


def written(assign: c.AssignOp, pointer: c.PointerType) -> None:
    """An assignment to a variable made a pointer: of an address worked out from one
    like it as it is, and of anything else as an address, by a cast."""
    Rewriter.replace_value_with_new_type(assign.result, pointer)
    value = assign.value
    if value.type == pointer or zero(value):
        return
    cast = c.CastOp(operands=[value], result_types=[pointer])
    block = assign.parent_block()
    assert block is not None
    block.insert_op_before(cast, assign)
    assign.set_operands([assign.place, cast.result])


def retyped(places: list[SSAValue], kind: Attribute) -> None:
    """The variables of a class made pointers to `kind`, with what reads and writes them."""
    pointer = c.PointerType(kind)
    made = [Rewriter.replace_value_with_new_type(place, c.LValueType(pointer)) for place in places]
    for op in [use.operation for place in made for use in list(place.uses)]:
        if isinstance(op, c.ReadOp):
            reached(Rewriter.replace_value_with_new_type(op.result, pointer), pointer)
        elif isinstance(op, c.AssignOp):
            written(op, pointer)


@register_pass
class Pointers:
    """Makes a variable that only ever holds an address, read or written through at one
    type, a pointer to that type, so that `*(uint8_t *)(p + 1)` reads `p[1]`; what is
    copied into one, compared with one or stepped with one goes with it."""

    name = "c_pointers"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, c.FuncOp))
        evidence = gathered(function)
        for places in evidence.classes().values():
            kind = evidence.kind_of(places)
            if kind is not None:
                retyped(places, kind)
