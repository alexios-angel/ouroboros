"""A local array that statements give its first values before anything else is done with it,
declared with them: as text, as zeros, or as a list of the values of its first elements.
"""

from __future__ import annotations

from typing import cast

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import steady
from ouroboros.passes.clike.expressions import handed_on, number, size_of
from ouroboros.passes.clike.statements import assignment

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
