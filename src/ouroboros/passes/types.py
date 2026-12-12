"""Says what the addresses in a function are addresses of.

A constant that is the address of something the program names becomes a
`high.symbol`, and a string constant handed to a call carries its text. An
address worked out as a base plus a scaled index becomes a `high.array_index`,
and a base plus a constant a `high.field_access`, so that the printer can
write `p[i]` and a field where the machine did sums.
"""

from __future__ import annotations

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Operation, Region, SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    CallIndOp,
    CallOp,
    ConstOp,
    LoadOp,
    StoreOp,
    constant,
    size_of,
)
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.prototype import c_string
from ouroboros.passes.rules import match
from ouroboros.passes.simplify import simplify

# A constant offset past this is not taken for a field of anything.
FARTHEST_FIELD = 1 << 16


def _symbol(program: ProgramDB, value: SSAValue, with_text: bool) -> Operation | None:
    """A `high.symbol` for a constant that is an address in the program."""
    address = constant(value)
    if address is None or program.segment_at(address) is None:
        return None
    name = program.name_at(address)
    text = program.string_at(address) if with_text else None
    if text is None and with_text and name is None:
        segment = program.segment_at(address)
        assert segment is not None
        found = c_string(program, address)
        # Unnamed read-only bytes that read as text are taken for a string.
        if found and found.isprintable() and not segment.writable and not segment.executable:
            text = found
    if name is None and text is None and not with_text:
        name = f"DAT_{address:08x}"
    if name is None and text is None:
        return None
    properties = {"address": IntAttr(address), "symbol": StringAttr(name or f"s_{address:08x}")}
    if text is not None:
        properties["text"] = StringAttr(text)
    return high.SymbolOp.build(properties=properties, result_types=[value.type])


def _scaled(value: SSAValue) -> tuple[SSAValue, int] | None:
    """The index and element size of `index * size` or `index << log2(size)`."""
    times = match(value, "INT_MULT")
    if times is not None and (size := constant(times[1])) in (2, 4, 8, 16):
        return times[0], size
    shifted = match(value, "INT_LEFT")
    if shifted is not None and (by := constant(shifted[1])) in (1, 2, 3, 4):
        return shifted[0], 1 << by
    return None


def _address(program: ProgramDB, value: SSAValue, width: int) -> Operation | None:
    """What an address that is about to be read or written through stands for."""
    if isinstance(value.owner, ConstOp):
        return _symbol(program, value, False)
    sides = match(value, "INT_ADD")
    if sides is None:
        return None
    for base, other in (sides, reversed(sides)):
        scaled = _scaled(other)
        if scaled is not None and scaled[1] == width:
            return high.ArrayIndexOp.build(
                operands=[base, scaled[0]],
                properties={"scale": IntAttr(width)},
                result_types=[value.type],
            )
    offset = constant(sides[1])
    if offset is None or not 0 < offset < FARTHEST_FIELD or isinstance(sides[0].owner, high.VarOp):
        return None
    return high.FieldAccessOp.build(
        operands=[sides[0]], properties={"offset": IntAttr(offset)}, result_types=[value.type]
    )


def _replace(op: Operation, index: int, made: Operation | None) -> bool:
    if made is None:
        return False
    block = op.parent_block()
    assert block is not None
    block.insert_op_before(made, op)
    op.operands[index] = made.results[0]
    return True


def recover_types(region: Region, program: ProgramDB) -> bool:
    changed = False
    for op in tuple(region.walk()):
        if isinstance(op, LoadOp):
            changed |= _replace(op, 0, _address(program, op.address, size_of(op.result)))
        elif isinstance(op, StoreOp):
            changed |= _replace(op, 0, _address(program, op.address, size_of(op.value)))
            changed |= _replace(op, 1, _symbol(program, op.value, True))
        elif isinstance(op, CallOp | CallIndOp | high.CallOp):
            for index, value in enumerate(op.operands):
                changed |= _replace(op, index, _symbol(program, value, True))
    return changed


@register_pass
class Types:
    name = "types"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        region = body_of(module)
        if recover_types(region, context.analysis.program):
            # The sums the addresses were made of have nothing left to do.
            simplify(region)
