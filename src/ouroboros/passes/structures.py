"""Works out the layout of what a pointer parameter points at.

Each read or write through a parameter, at the parameter itself or a constant
number of bytes past it, is evidence of a field: where it is and how wide.
When the evidence fits together (two fields or more, none overlapping, every
use of one place the same width), the parameter becomes a pointer to a
structure with those fields and the accesses become `p->field_8`.

This is the constraint-based recovery of CLAUDE.md section 12 item 12 for the
simplest case: one function, its own parameters. It is asked for with
`[options.types] structures = true`.
"""

from __future__ import annotations

import zlib

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Operation, Region, SSAValue

from ouroboros.dialects import high
from ouroboros.dialects.pcode import InputOp, LoadOp, StoreOp, size_of
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.rules import name_of

# A parameter that is added to or scaled is walked like an array, not one structure.
WALKED = {"INT_ADD", "INT_SUB", "INT_MULT", "PTRADD", "PTRSUB"}
# What uses a place: the operation, and which of its operands is the address.
Access = tuple[Operation, int]


def _accesses(address: SSAValue) -> tuple[set[int], list[Access]] | None:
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


def layout_of(base: SSAValue) -> dict[int, tuple[int, list[Access], list[Operation]]] | None:
    """Per offset from `base`: the field's width, the direct accesses, and the address sums."""
    fields: dict[int, tuple[int, list[Access], list[Operation]]] = {}
    widths, direct = _accesses(base) or (set(), [])
    places: dict[int, tuple[set[int], list[Access], list[Operation]]] = {}
    if direct:
        places[0] = (widths, direct, [])
    for use in base.uses:
        op = use.operation
        if isinstance(op, high.ArrayIndexOp) or any(name_of(r) in WALKED for r in op.results):
            return None
        if isinstance(op, high.FieldAccessOp):
            widths, _ = _accesses(op.result) or (set(), [])
            known = places.setdefault(op.offset.data, (set(), [], []))
            known[0].update(widths)
            known[2].append(op)
    end = 0
    for offset in sorted(places):
        widths, accesses, sums = places[offset]
        # One width per place, and no field running into the next.
        if len(widths) != 1 or offset < end:
            return None
        (width,) = widths
        fields[offset] = (width, accesses, sums)
        end = offset + width
    return fields if len(fields) >= 2 else None


def _member(base: SSAValue, offset: int, width: int) -> high.MemberOp:
    return high.MemberOp.build(
        operands=[base],
        properties={
            "field": StringAttr(f"field_{offset:x}"),
            "size": IntAttr(width),
            "alias": StringAttr(""),
            "target": StringAttr(""),
        },
        result_types=[base.type],
    )


def recover_structures(region: Region, context: FunctionContext) -> bool:
    """Give each parameter used as a pointer to a structure that structure."""
    registers = context.notes.get("parameters", [])
    structures: dict[str, list[tuple[int, int]]] = context.notes.setdefault("structures", {})
    pointers: dict[int, str] = context.notes.setdefault("parameter_structures", {})
    for op in tuple(region.walk()):
        if not isinstance(op, InputOp) or op.varnode.key not in registers:
            continue
        fields = layout_of(op.result)
        if fields is None:
            continue
        layout = [(offset, width) for offset, (width, _, _) in fields.items()]
        # The same layout is the same structure, in this function and in any other.
        name = f"s_{zlib.crc32(repr(layout).encode()) & 0xFFFFFF:06x}"
        structures[name] = layout
        pointers[registers.index(op.varnode.key)] = name
        for offset, (width, accesses, sums) in fields.items():
            for user, index in accesses:
                made = _member(op.result, offset, width)
                block = user.parent_block()
                assert block is not None
                block.insert_op_before(made, user)
                user.operands[index] = made.result
            for old in sums:
                made = _member(op.result, offset, width)
                block = old.parent_block()
                assert block is not None
                block.insert_op_before(made, old)
                old.results[0].replace_all_uses_with(made.result)
                block.erase_op(old)
    return bool(pointers)
