"""Types for a raised function's variables from what is done with them: a variable whose
value is only ever an address read or written at one type is a pointer to that type.
After rev.ng's data layout analysis, read for its ideas; none of its code is here.
"""

from __future__ import annotations

import typing

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue, Use
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.idioms import drop, number
from ouroboros.passes.clike.variables import emptied, never_itself
from ouroboros.passes.context import FunctionContext

COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">="})
# A number added to an address that is this large or larger is taken for the address of
# a table the variable indexes, not for the offset of a field in what it points at.
# ponytail: a structure of 4096 bytes or more is not seen through; the program's map of
# its memory would tell an address from an offset.
FIELDS = 4096


def size_of(kind: Attribute) -> int | None:
    """The bytes a number of type `kind` takes, where it takes whole bytes."""
    if isinstance(kind, clike.FloatType):
        return kind.width.data // 8
    if isinstance(kind, clike.IntType) and kind.bits.data % 8 == 0:
        return kind.bits.data // 8
    return None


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


def user(value: SSAValue) -> Operation | None:
    """The one operation that reads a value of an expression."""
    uses = list(value.uses)
    return uses[0].operation if len(uses) == 1 else None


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


def zero(value: SSAValue) -> bool:
    owner = value.owner
    return isinstance(owner, clike.ConstOp) and owner.value.data == 0


def statement(assign: clike.AssignOp) -> bool:
    """Whether an assignment is a statement of its own, which nothing else reads."""
    yielded = user(assign.result)
    return isinstance(yielded, clike.YieldOp) and isinstance(yielded.parent_op(), clike.ExprOp)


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
        elif not zero(other) or comparison.op.data not in ("==", "!="):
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
        elif not isinstance(op, clike.AssignOp) or index or op.op.data or not statement(op):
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


def written(assign: clike.AssignOp, kind: Attribute) -> None:
    """An assignment to a variable given the type `kind`: of a value of that type, or
    of 0, as it is; of one cast from that type, as it was before the cast; and of
    anything else, by a cast to it."""
    Rewriter.replace_value_with_new_type(assign.result, kind)
    value = assign.value
    if value.type == kind or zero(value):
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

    name = "c_pointers"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        evidence = gathered(function)
        for places in evidence.classes().values():
            kind = evidence.kind_of(places)
            if kind is not None:
                retyped(places, kind)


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
        elif not isinstance(op, clike.AssignOp) or op.op.data or not statement(op):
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


def truth(value: SSAValue) -> bool:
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
    if any(op.op.data or not statement(op) or not truth(op.value) for op in sets):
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

    name = "c_narrow"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for op in list(module.walk()):
            if not isinstance(op, clike.ParamOp | clike.LocalOp):
                continue
            if kind := narrowed(op.result):
                narrow(op.result, kind)
            elif flag(op.result):
                flagged(op.result)


# What C's standard gives `main`: `int main(int argc, char **argv)`, and `envp` after
# them where a system passes the environment too.
INT = clike.NamedType(StringAttr("int"), clike.IntType.of(32, True))
# ponytail: `char` is taken as signed, as x86 has it; `handed_on` lets no character be
# read in `main`, so its sign is never asked.
STRINGS = clike.PointerType(
    clike.PointerType(clike.NamedType(StringAttr("char"), clike.IntType.of(8, True)))
)
MAIN = ("argc", "argv", "envp")


def handed_on(value: SSAValue) -> bool:
    """Whether a value is only passed to a call, cast, or compared with 0."""
    for use in value.uses:
        op = use.operation
        compared = isinstance(op, clike.BinaryOp) and op.op.data in ("==", "!=")
        if not isinstance(op, clike.CallOp | clike.CastOp) and not (
            compared and zero(op.operands[1 - use.index])
        ):
            return False
    return True


def indexed(use: Use) -> bool:
    """Whether a read of `argv` is handed on, or indexes it only for a string handed on."""
    op = use.operation
    if isinstance(op, clike.CallOp | clike.CastOp):
        return True
    if not isinstance(op, clike.DerefOp) and not (
        isinstance(op, clike.SubscriptOp) and use.index == 0
    ):
        return False
    reads = [element.operation for element in op.results[0].uses]
    return all(isinstance(read, clike.ReadOp) and handed_on(read.result) for read in reads)


def strings(place: SSAValue, word: int) -> bool:
    """Whether a parameter can be `argv` as written: unused, or a number of a pointer's
    width or a pointer to one, only read, and each read handed on or indexed."""
    if not place.uses:
        return True
    kind = clike.held(place)
    element = kind.pointee if isinstance(kind, clike.PointerType) else kind
    if not isinstance(element, clike.IntType) or element.bits.data != word * 8:
        return False
    reads = [use.operation for use in place.uses]
    if not all(isinstance(read, clike.ReadOp) for read in reads):
        return False
    return all(indexed(use) for read in reads for use in read.results[0].uses)


def reads_retyped(place: SSAValue, kind: Attribute) -> list[SSAValue]:
    """A place that only reads read made to hold `kind`, and its reads, of that type."""
    made = Rewriter.replace_value_with_new_type(place, clike.LValueType(kind))
    reads = [use.operation for use in list(made.uses)]
    return [Rewriter.replace_value_with_new_type(read.results[0], kind) for read in reads]


def counts(place: SSAValue) -> bool:
    """Whether a parameter can be `argc` as written: unused, a signed number of 32 bits, or
    an unsigned one that is only read, as it is never negative."""
    held = clike.held(place)
    if not place.uses or held == INT.canonical:
        return True
    return held == clike.IntType.of(32) and all(
        isinstance(use.operation, clike.ReadOp) for use in place.uses
    )


def retyped_count(place: SSAValue) -> None:
    """`argc` made an `int`, with its reads."""
    param = place.owner
    assert isinstance(param, clike.ParamOp)
    if clike.held(place) != INT.canonical:
        reads_retyped(place, INT.canonical)
    # Each new type is a new value, which the reads follow.
    Rewriter.replace_value_with_new_type(param.result, clike.LValueType(INT))


def retyped_strings(place: SSAValue) -> None:
    """`argv` made a `char **`, with its reads and the strings read through them."""
    for use in [use for read in reads_retyped(place, STRINGS) for use in read.uses]:
        if isinstance(use.operation, clike.DerefOp | clike.SubscriptOp):
            reads_retyped(use.operation.results[0], STRINGS.pointee)


def passes_on(reader: Operation | None, value: SSAValue, called: tuple[str, int]) -> bool:
    """Whether what reads `value` copies it to a variable, or is a call of the function
    `called` names that takes it as its last argument, of that number."""
    if isinstance(reader, clike.CallOp):
        name, index = called
        own = reader.callee is not None and reader.callee.data == name
        return own and reader.arguments[index:] == (value,)
    if not isinstance(reader, clike.AssignOp) or reader.op.data or not statement(reader):
        return False
    return isinstance(reader.place.owner, clike.LocalOp)


def reading(op: Operation, called: tuple[str, int]) -> Operation | None:
    """What a use of a variable comes to: what sets it, or what only passes on what it
    holds. None for anything else."""
    if isinstance(op, clike.AssignOp) and not op.op.data and statement(op):
        return op
    reader = user(op.result) if isinstance(op, clike.ReadOp) else None
    return reader if reader and passes_on(reader, op.results[0], called) else None


def only_passed_on(param: clike.ParamOp, called: tuple[str, int]) -> list[Operation]:
    """The calls and copies that read a parameter and the variables that hold nothing else,
    where nothing else reads them."""
    places: dict[SSAValue, None] = {param.result: None}
    found: dict[Operation, None] = {}
    work = [param.result.uses]
    for uses in work:
        readers = [reading(use.operation, called) for use in uses]
        kept = [reader for reader in readers if reader is not None]
        if len(kept) < len(readers):
            return []
        found.update(dict.fromkeys(kept))
        new = {op.place: None for op in kept if isinstance(op, clike.AssignOp)}
        work += [place.uses for place in new if place not in places]
        places.update(new)
    sets = [op.value.owner for op in found if isinstance(op, clike.AssignOp)]
    alone = all(isinstance(op, clike.ReadOp) and op.place in places for op in sets)
    return list(found) if alone else []


def without(op: Operation, index: int) -> None:
    """Take the last argument, `index`, from a call, or take a copy out."""
    if isinstance(op, clike.CallOp):
        given = op.arguments[index]
        op.set_operands(op.arguments[:index])
        drop(given)
        return
    setting = op.parent_op()
    assert setting is not None
    block = setting.parent_block()
    Rewriter.erase_op(setting)
    emptied(block)


def taken_away(function: clike.FuncOp) -> None:
    """Take what a function only hands on to itself, and so nothing ever reads, from the end
    of what it takes."""
    params = [op for op in function.body.block.ops if isinstance(op, clike.ParamOp)]
    for index, param in reversed(list(enumerate(params))):
        readers = only_passed_on(param, (function.sym_name.data, index))
        if not readers:
            return
        copies = {op.place.owner: None for op in readers if isinstance(op, clike.AssignOp)}
        for op in readers:
            without(op, index)
        for held in (*copies, param):
            Rewriter.erase_op(typing.cast(Operation, held))


@register_pass
class Main:
    """Gives `main` the parameters C's standard gives it, named as C programs name them:
    `int main(int argc, char **argv)`. `argc` is an `int`, and `argv` and `envp` are
    `char **`, where nothing tells otherwise; a name the function already reads is not
    taken."""

    name = "c_main"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        if function.sym_name.data != "main":
            return
        taken_away(function)
        if isinstance(function.returns, clike.IntType):
            function.properties["returns"] = INT
        taken = {op.text.data for op in function.walk() if isinstance(op, clike.NameOp)}
        params = [op for op in function.body.block.ops if isinstance(op, clike.ParamOp)]
        for param, name in zip(params, MAIN, strict=False):
            if name in taken:
                continue
            param.properties["sym_name"] = StringAttr(name)
            place = param.result
            if name == "argc" and counts(place):
                retyped_count(place)
            elif name != "argc" and strings(place, context.analysis.pointer_size):
                retyped_strings(place)
