"""Works out the layout of what a pointer parameter points at.

Each read or write through a parameter, at the parameter itself or a constant
number of bytes past it, is evidence of a field: where it is and how wide.
When the evidence fits together (two fields or more, none overlapping, every
use of one place the same width), the parameter becomes a pointer to a
structure with those fields and the accesses become `p->field_8`.

This is constraint-based type recovery in its simplest case: one function, its
own parameters. It is asked for with
`[options.types] structures = true`.
"""

from __future__ import annotations

import zlib

from xdsl.dialects.builtin import IntAttr, StringAttr, UnitAttr
from xdsl.ir import Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.dialects import high
from ouroboros.dialects.pcode import InputOp, LoadOp, StoreOp, constant, size_of
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.passes.pcode.statements import reals_of

# A parameter that is added to or scaled is walked like an array, not one structure.
WALKED = {"INT_ADD", "INT_SUB", "INT_MULT", "PTRADD", "PTRSUB"}
# What uses a place: the operation, and which of its operands is the address.
Access = tuple[Operation, int]
# Per offset from a base: the widths it is read and written with, the direct accesses,
# and the sums of the base and that offset; then the same with one width per field.
Places = dict[int, tuple[set[int], list[Access], list[Operation]]]
Fields = dict[int, tuple[int, list[Access], list[Operation]]]


def scaled(value: SSAValue) -> tuple[SSAValue, int] | None:
    """The index and element size of `index * size` or `index << log2(size)`."""
    times = match(value, "INT_MULT")
    if times is not None and (size := constant(times[1])) in (2, 4, 8, 16):
        return times[0], size
    shifted = match(value, "INT_LEFT")
    if shifted is not None and (by := constant(shifted[1])) in (1, 2, 3, 4):
        return shifted[0], 1 << by
    return None


def _accesses(address: SSAValue) -> tuple[set[int], list[Access]]:
    """The widths `address` is read and written with, and the operations that do it."""
    widths: set[int] = set()
    found: list[Access] = []
    for use in address.uses:
        op = use.operation
        if isinstance(op, LoadOp) and op.address is address:
            widths.add(size_of(op.result))
        elif isinstance(op, StoreOp) and op.address is address and op.value is not address:
            widths.add(size_of(op.value))
        else:
            continue
        found.append((op, use.index))
    return widths, found


def _gathered(address: SSAValue, places: Places) -> bool:
    """Add to `places` what is read or written at `address`, or a constant number of
    bytes past it; whether `address` is used as one structure's, not walked."""
    widths, direct = _accesses(address)
    if direct:
        known = places.setdefault(0, (set(), [], []))
        known[0].update(widths)
        known[1].extend(direct)
    for use in address.uses:
        op = use.operation
        if isinstance(op, high.ArrayIndexOp) or any(name_of(r) in WALKED for r in op.results):
            return False
        if isinstance(op, high.FieldAccessOp):
            known = places.setdefault(op.offset.data, (set(), [], []))
            known[0].update(_accesses(op.result)[0])
            known[2].append(op)
    return True


def _fields(places: Places) -> Fields | None:
    """The fields of `places`: one width per place, and none running into the next."""
    fields: Fields = {}
    end = 0
    for offset in sorted(places):
        widths, accesses, sums = places[offset]
        if len(widths) != 1 or offset < end:
            return None
        (width,) = widths
        fields[offset] = (width, accesses, sums)
        end = offset + width
    return fields


def layout_of(base: SSAValue) -> Fields | None:
    """Per offset from `base`: the field's width, the direct accesses, and the address sums."""
    places: Places = {}
    fields = _fields(places) if _gathered(base, places) else None
    return fields if fields is not None and len(fields) >= 2 else None


def _only_reached(address: SSAValue) -> bool:
    """Whether `address` is only read and written through, at itself or past it."""
    direct = len(_accesses(address)[1])
    past = sum(isinstance(use.operation, high.FieldAccessOp) for use in address.uses)
    return direct + past == sum(1 for _ in address.uses)


def elements_of(base: SSAValue) -> tuple[int, Fields, list[tuple[Operation, SSAValue]]] | None:
    """For `base` walked as an array of structures: the size of an element, its fields,
    and each sum of `base` and an index times that size, with the index. Every use of
    `base` must be such a sum, and every sum only read and written through."""
    places: Places = {}
    sums: list[tuple[Operation, SSAValue]] = []
    sizes: set[int] = set()
    for use in base.uses:
        op = use.operation
        sides = match(op.results[0], "INT_ADD") if op.results else None
        found = scaled(sides[1 - use.index]) if sides is not None else None
        if found is None or not _only_reached(op.results[0]):
            return None
        # Only read and written through, so not walked further.
        _gathered(op.results[0], places)
        sums.append((op, found[0]))
        sizes.add(found[1])
    fields = _fields(places)
    if len(sizes) != 1 or not fields:
        return None
    (size,) = sizes
    # The fields of an element lie within it.
    end = max(offset + width for offset, (width, _, _) in fields.items())
    return (size, fields, sums) if end <= size else None


def _member(base: SSAValue, offset: int, width: int, real: bool) -> high.MemberOp:
    return high.MemberOp.build(
        operands=[base],
        properties={
            "field": StringAttr(f"field_{offset:x}"),
            "size": IntAttr(width),
            "alias": StringAttr(""),
            "target": StringAttr(""),
            **({"real": UnitAttr()} if real else {}),
        },
        result_types=[base.type],
    )


def _found(base: SSAValue, arrays: bool) -> tuple[Fields, list[tuple[int, int]]] | None:
    """The fields `base` is read and written through, and the layout they make. Where
    `arrays` allows it and `base` is walked as an array of structures, each sum of it
    and an index first becomes the address of an element, and the layout ends where an
    element does, with a field of no width."""
    fields = layout_of(base)
    if fields is not None:
        return fields, [(offset, width) for offset, (width, _, _) in fields.items()]
    found = elements_of(base) if arrays else None
    if found is None:
        return None
    size, fields, sums = found
    for old, index in sums:
        scale = {"scale": IntAttr(size)}
        element = high.ArrayIndexOp.build(
            operands=[base, index], properties=scale, result_types=[base.type]
        )
        Rewriter.replace_op(old, element)
    layout = [(offset, width) for offset, (width, _, _) in fields.items()]
    return fields, [*layout, (size, 0)]


def _reals(fields: Fields) -> list[int]:
    """The offsets of the fields some access shows to hold a floating-point number."""
    return [
        offset
        for offset, (_, direct, sums) in fields.items()
        if any(
            _moves_real(op)
            for op, _ in (*direct, *(found for old in sums for found in _reached(old)))
        )
    ]


def _reached(old: Operation) -> list[Access]:
    return _accesses(old.results[0])[1]


def _moves_real(op: Operation) -> bool:
    """Whether what a load reads is used as a floating-point number, or what a store
    writes was worked out as one."""
    if isinstance(op, LoadOp):
        return any(op.result in reals_of(use.operation, ()) for use in op.result.uses)
    assert isinstance(op, StoreOp)
    maker = op.value.owner
    return isinstance(maker, Operation) and op.value in reals_of(maker, ())


def _made_members(fields: Fields, reals: list[int]) -> None:
    """Each field read, written or added to its base made a `high.member` of that base."""
    for offset, (width, accesses, sums) in fields.items():
        for user, index in accesses:
            made = _member(user.operands[index], offset, width, offset in reals)
            Rewriter.insert_op(made, InsertPoint.before(user))
            user.operands[index] = made.result
        for old in sums:
            Rewriter.replace_op(old, _member(old.operands[0], offset, width, offset in reals))


def recover_structures(region: Region, context: FunctionContext, arrays: bool = False) -> bool:
    """Give each parameter used as a pointer to a structure that structure, and where
    `arrays` allows it, each used as one to an array of structures."""
    registers = context.notes.get("parameters", [])
    structures: dict[str, list[tuple[int, int]]] = context.notes.setdefault("structures", {})
    pointers: dict[int, str] = context.notes.setdefault("parameter_structures", {})
    for op in tuple(region.walk()):
        if not isinstance(op, InputOp) or op.varnode.key not in registers:
            continue
        found = _found(op.result, arrays)
        if found is None:
            continue
        fields, layout = found
        reals = _reals(fields)
        # The same layout is the same structure, in this function and in any other.
        shape = repr((layout, reals) if reals else layout)
        name = f"s_{zlib.crc32(shape.encode()) & 0xFFFFFF:06x}"
        structures[name] = layout
        if reals:
            context.notes.setdefault("real_fields", {})[name] = reals
        pointers[registers.index(op.varnode.key)] = name
        _made_members(fields, reals)
    if pointers:
        context.notes.setdefault("signature", {"params": 0, "returns": False})["structures"] = {
            str(index): name for index, name in pointers.items()
        }
    return bool(pointers)
