"""Types for a raised function's variables from what is done with them: a variable whose
value is only ever an address read or written at one type is a pointer to that type.
After rev.ng's data layout analysis, read for its ideas; none of its code is here.
"""

from __future__ import annotations

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.expressions import drop, number, size_of, user
from ouroboros.passes.clike.narrow import written
from ouroboros.passes.clike.statements import stands_alone
from ouroboros.passes.context import FunctionContext

COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">="})
# A number added to an address that is this large or larger is taken for the address of
# a table the variable indexes, not for the offset of a field in what it points at.
# ponytail: a structure of 4096 bytes or more is not seen through; the program's map of
# its memory would tell an address from an offset.
FIELDS = 4096


def pointee(op: Operation | None) -> Attribute | None:
    """What a cast to a pointer points at, where that has a size."""
    if not isinstance(op, clike.CastOp) or not isinstance(op.result.type, clike.PointerType):
        return None
    kind = op.result.type.pointee
    return kind if size_of(kind) else None


def string(op: Operation | None) -> Attribute | None:
    """Bytes, where `op` is an abstraction that reads memory: each reads a string, the
    one value it is given."""
    return clike.IntType.of(8) if isinstance(op, cs.ApplyOp) and op.row.reads else None


def number_of(value: SSAValue) -> clike.ConstOp:
    owner = value.owner
    assert isinstance(owner, clike.ConstOp)
    return owner


def signed(value: SSAValue) -> int | None:
    """A number of an expression, as the signed whole number its bits are."""
    owner = value.owner
    kind = value.type
    if not isinstance(owner, clike.ConstOp) or not isinstance(kind, clike.IntType):
        return None
    number = owner.value.data
    bits = kind.bits.data
    return number - (1 << bits) if number >= 0 and number >> (bits - 1) else number


def scale(value: SSAValue) -> int | None:
    """The bytes each step of `i` adds in `i * k` or `i << k`."""
    op = value.owner
    if not isinstance(op, clike.BinaryOp):
        return None
    factor = signed(op.rhs)
    if op.op.data == "*" and factor is not None and factor > 0:
        return factor
    if op.op.data == "<<" and factor is not None and 0 <= factor < 8:
        return 1 << factor
    return None


def stride(op: Operation | None) -> int | None:
    """The bytes `p + k` or `p - k` adds to `p`, where `k` is a number, or the bytes
    each step of `i` adds in `p + i * k` or `p + (i << k)`."""
    if not isinstance(op, clike.BinaryOp) or op.op.data not in ("+", "-"):
        return None
    number = signed(op.rhs)
    if number is not None:
        return None if abs(number) >= FIELDS else number if op.op.data == "+" else -number
    return None if op.op.data == "-" else scale(op.rhs)


def step(op: Operation | None, value: SSAValue) -> int | None:
    """The bytes a sum moves an address `value` by: its `stride` where `value` is on the
    left, and else, for a whole number `i` that is no number on the other side of `+`,
    the bytes each step of `i` adds, one where it is not scaled."""
    if not isinstance(op, clike.BinaryOp):
        return None
    if op.lhs is value and (moved := stride(op)) is not None:
        return moved
    other = op.rhs if op.lhs is value else op.lhs
    if op.op.data != "+" or not isinstance(other.type, clike.IntType) or signed(other) is not None:
        return None
    return scale(other) or 1


def holders(value: SSAValue) -> set[SSAValue]:
    """The variables an address `value` may be worked out from: one that is read, added
    to another or has a number taken from it."""
    owner = value.owner
    if isinstance(owner, clike.ReadOp):
        return {owner.place} if variable(owner.place) else set()
    if not isinstance(owner, clike.BinaryOp) or owner.op.data not in ("+", "-"):
        return set()
    found = holders(owner.lhs)
    return found | holders(owner.rhs) if owner.op.data == "+" else found


def variable(value: SSAValue) -> bool:
    return isinstance(value.owner, clike.ParamOp | clike.LocalOp)


def base(value: SSAValue) -> SSAValue | None:
    """The variable an address is worked out from: `p`, or `p` in a `p + k` of `stride`."""
    owner = value.owner
    if isinstance(owner, clike.BinaryOp) and stride(owner) is not None:
        owner = owner.lhs.owner
    if isinstance(owner, clike.ReadOp) and variable(owner.place):
        return owner.place
    return None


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
        # A sum whose other side may hold an address too, kept until what that side is
        # is known: the variable, the variables of the other side, the sum and its steps.
        self.deferred: list[tuple[SSAValue, set[SSAValue], SSAValue, list[int]]] = []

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

    def read(self, place: SSAValue, read: clike.ReadOp) -> None:
        """What one read of a variable, or an address worked out from it, says of it."""
        self.walked(place, read.result, [0], None)

    def walked(
        self, place: SSAValue, value: SSAValue, moves: list[int], numbers: set[SSAValue] | None
    ) -> None:
        """What an address worked out from a variable says of it, from `value` on. A sum
        whose other side may hold an address waits while `numbers` is not known, and
        goes on where every variable of that side is one of them."""
        reader = user(value)
        while (moved := step(reader, value)) is not None:
            assert isinstance(reader, clike.BinaryOp)
            others = holders(reader.rhs if reader.lhs is value else reader.lhs)
            moves = [*moves, moved]
            value = reader.result
            if others and numbers is None:
                self.deferred.append((place, others, value, moves))
                return
            if others - (numbers or set()):
                self.refused.add(place)
                return
            reader = user(value)
        kind = pointee(reader) or string(reader)
        for moved in moves:
            self.note(place, kind, moved)
        if kind:
            return
        if isinstance(reader, clike.BinaryOp) and reader.op.data in COMPARISONS:
            self.compared(place, reader, value)
        elif isinstance(reader, clike.AssignOp) and reader.value is value:
            self.copied(place, reader)
        elif not isinstance(reader, clike.CallOp) or reader.callee is None:
            self.refused.add(place)

    def compared(self, place: SSAValue, comparison: clike.BinaryOp, value: SSAValue) -> None:
        other = comparison.rhs if comparison.lhs is value else comparison.lhs
        if (found := base(other)) is not None:
            self.join(place, found)
        elif number(other) != 0 or comparison.op.data not in ("==", "!="):
            self.refused.add(place)

    def copied(self, place: SSAValue, assign: clike.AssignOp) -> None:
        if variable(assign.place):
            self.join(place, assign.place)
        else:
            self.refused.add(place)

    def used(self, place: SSAValue, op: Operation, index: int) -> None:
        """What one use of a variable says of it: a read, an assignment, or neither."""
        if isinstance(op, clike.ReadOp):
            self.read(place, op)
        elif not isinstance(op, clike.AssignOp) or index or op.op.data or not stands_alone(op):
            self.refused.add(place)

    def classes(self) -> dict[SSAValue, list[SSAValue]]:
        found: dict[SSAValue, list[SSAValue]] = {}
        for place in self.parent:
            found.setdefault(self.find(place), []).append(place)
        return found

    def kind_of(self, places: list[SSAValue]) -> Attribute | None:
        """The one type a class of variables is reached through, if they hold addresses
        or are arrays of bytes; an array's size must be a whole number of that type."""
        if any(place in self.refused for place in places):
            return None
        widths = {clike.held(place) for place in places}
        kinds = {kind for place in places for kind in self.kinds.get(place, ())}
        if len(kinds) != 1 or len(widths) != 1:
            return None
        width = widths.pop()
        strides = {step for place in places for step in self.strides.get(place, ())}
        if isinstance(width, clike.ArrayType) and width.element == clike.IntType.of(8):
            strides.add(width.count.data)
        elif not isinstance(width, clike.IntType) or width.signed.data:
            return None
        kind = kinds.pop()
        size = size_of(kind) or 0
        return kind if all(step % size == 0 for step in strides) else None


def gathered(function: clike.FuncOp) -> Evidence:
    evidence = Evidence()
    declared = [
        op for op in function.body.block.ops if isinstance(op, clike.ParamOp | clike.LocalOp)
    ]
    evidence.parent = {op.results[0]: op.results[0] for op in declared}
    for op in declared:
        place = op.results[0]
        if isinstance(op, clike.LocalOp) and op.init.blocks:
            evidence.refused.add(place)
        for use in list(place.uses):
            evidence.used(place, use.operation, use.index)
    # Of two variables added one to the other, the address is the one whose other side
    # is a number by all else that is done with it, decided before what that adds.
    refused = {evidence.find(place) for place in evidence.refused}
    numbers = {place for place in evidence.parent if evidence.find(place) in refused}
    for place, others, value, moves in evidence.deferred:
        if others <= numbers:
            evidence.walked(place, value, moves, numbers)
        else:
            evidence.refused.add(place)
    return evidence


def rescaled(sum_: clike.BinaryOp, size: int) -> None:
    """`p + k`, `p - k`, `p + i * k` or `p + (i << k)` in bytes, written in elements of
    `size` bytes."""
    number = signed(sum_.rhs)
    if number is not None:
        moved = number if sum_.op.data == "+" else -number
        number_of(sum_.rhs).properties["value"] = IntAttr(abs(moved) // size)
        sum_.properties["op"] = StringAttr("-" if moved < 0 else "+")
        return
    if scale(sum_.rhs) is None:
        # An index not scaled counts bytes, and only a pointer to bytes is stepped by one.
        return
    scaled = sum_.rhs.owner
    assert isinstance(scaled, clike.BinaryOp)
    factor = signed(scaled.rhs) or 0
    multiplied = scaled.op.data == "*"
    left = factor // size if multiplied else factor - size.bit_length() + 1
    if left == int(multiplied):
        sum_.set_operands([sum_.lhs, scaled.lhs])
        drop(scaled.result)
    else:
        number_of(scaled.rhs).properties["value"] = IntAttr(left)


def reached(read: SSAValue, pointer: clike.PointerType) -> None:
    """What reads a read of a variable made a pointer, written for one: each sum that
    moves it, the pointer first (`i + p` as `p + i`), and a read through the first sum
    as a subscript."""
    first = read
    reader = user(read)
    while isinstance(reader, clike.BinaryOp) and step(reader, read) is not None:
        if reader.lhs is not read:
            reader.set_operands([read, reader.lhs])
        rescaled(reader, size_of(pointer.pointee) or 1)
        read = Rewriter.replace_value_with_new_type(reader.result, pointer)
        reader = user(read)
    if not pointee(reader):
        return
    assert reader is not None
    through = user(reader.results[0])
    sum_ = read.owner
    if (
        isinstance(through, clike.DerefOp)
        and isinstance(sum_, clike.BinaryOp)
        and sum_.lhs is first
    ):
        subscript(sum_, through)
        return
    reader.results[0].replace_all_uses_with(read)
    Rewriter.erase_op(reader)


def subscript(sum_: clike.BinaryOp, deref: clike.DerefOp) -> None:
    """`*(p + i)` as `p[i]`, and `*(p - k)` as `p[-k]`."""
    index = sum_.rhs
    if sum_.op.data == "-":
        number_of(index).properties["value"] = IntAttr(-number_of(index).value.data)
    cast = deref.pointer.owner
    made = clike.SubscriptOp(operands=[sum_.lhs, index], result_types=[deref.result.type])
    Rewriter.replace_op(deref, made)
    assert isinstance(cast, Operation)
    Rewriter.erase_op(cast)
    Rewriter.erase_op(sum_)


def holding(place: SSAValue, kind: Attribute) -> Attribute:
    """What a variable reached through at `kind` is made to hold: an array of `kind` in
    place of an array of bytes, and otherwise a pointer to `kind`."""
    held = clike.held(place)
    if isinstance(held, clike.ArrayType):
        return clike.ArrayType(kind, IntAttr(held.count.data // (size_of(kind) or 1)))
    return clike.PointerType(kind)


def at_start(read: clike.ReadOp) -> None:
    """`*a` as `a[0]`, for a read of an array `a`."""
    deref = user(read.result)
    if not isinstance(deref, clike.DerefOp) or not isinstance(
        clike.held(read.place), clike.ArrayType
    ):
        return
    zero = clike.ConstOp(properties={"value": IntAttr(0)}, result_types=[clike.IntType.of(32)])
    block = deref.parent_block()
    assert block is not None
    block.insert_op_before(zero, deref)
    made = clike.SubscriptOp(operands=[read.result, zero.result], result_types=[deref.result.type])
    Rewriter.replace_op(deref, made)


def retyped(places: list[SSAValue], kind: Attribute) -> None:
    """The variables of a class made pointers to `kind`, or arrays of it where they were
    arrays of bytes, with what reads and writes them."""
    pointer = clike.PointerType(kind)
    made = [
        Rewriter.replace_value_with_new_type(place, clike.LValueType(holding(place, kind)))
        for place in places
    ]
    for op in [use.operation for place in made for use in list(place.uses)]:
        if isinstance(op, clike.ReadOp):
            reached(Rewriter.replace_value_with_new_type(op.result, pointer), pointer)
            at_start(op)
        elif isinstance(op, clike.AssignOp):
            written(op, pointer)


@register_pass
class Pointers:
    """Makes a variable that only ever holds an address, read or written through at one
    type, a pointer to that type, so that `*(uint8_t *)(p + 1)` reads `p[1]`; what is
    copied into one, compared with one or stepped with one goes with it. An array of
    bytes reached through at one type becomes an array of that type in the same way."""

    name = "pointers"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        evidence = gathered(function)
        for places in evidence.classes().values():
            kind = evidence.kind_of(places)
            if kind is not None:
                retyped(places, kind)
