"""Says what the addresses in a function are addresses of.

A constant that is the address of something the program names becomes a
`high.symbol`, and a string constant handed to a call carries its text. An
address worked out as a base plus a scaled index becomes a `high.array_index`,
and a base plus a constant a `high.field_access`, so that the printer can
write `p[i]` and a field where the machine did sums.
"""

from __future__ import annotations

import json
from typing import Any

from xdsl.dialects import func
from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    CallIndOp,
    CallOp,
    ConstOp,
    InputOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    VarnodeAttr,
    compute,
    constant,
    fits,
    int_type,
    size_of,
)
from ouroboros.passes.context import FunctionContext, body_of, ops_of
from ouroboros.passes.prototype import by_header, c_string
from ouroboros.passes.rules import match, name_of
from ouroboros.passes.simplify import simplify
from ouroboros.passes.structures import recover_structures, scaled
from ouroboros.sleigh.types import OPCODE_NUMBERS

# A constant offset past this is not taken for a field of anything.
FARTHEST_FIELD = 1 << 16


def readable(text: str, lines: bool) -> bool:
    """Whether `text` reads as text: all of it printable, but for line breaks and tabs
    where `lines` allows them."""
    return all(char.isprintable() or (lines and char in "\n\t") for char in text)


def _symbol(
    program: ProgramDB, value: SSAValue, with_text: bool, lines: bool = False
) -> Operation | None:
    """A `high.symbol` for a constant that is an address in the program. With `lines`,
    unnamed text that breaks lines or holds tabs is taken for a string as well."""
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
        if found and readable(found, lines) and not segment.writable and not segment.executable:
            text = found
    if name is None and text is None and not with_text:
        name = f"DAT_{address:08x}"
    if name is None and text is None:
        return None
    properties = {"address": IntAttr(address), "symbol": StringAttr(name or f"s_{address:08x}")}
    if text is not None:
        properties["text"] = StringAttr(text)
    return high.SymbolOp.build(properties=properties, result_types=[value.type])


def _address(program: ProgramDB, value: SSAValue, width: int) -> Operation | None:
    """What an address that is about to be read or written through stands for."""
    if isinstance(value.owner, ConstOp):
        return _symbol(program, value, False)
    sides = match(value, "INT_ADD")
    if sides is None:
        return None
    for base, other in (sides, reversed(sides)):
        found = scaled(other)
        if found is not None and found[1] == width:
            return high.ArrayIndexOp.build(
                operands=[base, found[0]],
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


# The operations that read an address or are handed one.
_TAKES_AN_ADDRESS = fits(LoadOp, StoreOp, CallOp, CallIndOp, high.CallOp)


def through_pointers(region: Region, pointer: int) -> None:
    """Call an address no function was found at as the memory that is there: a program may
    write code to it before it calls it."""
    for op in ops_of(region):
        if isinstance(op, CallOp):
            target = ConstOp.of(op.target.data, pointer)
            made = CallIndOp.build(
                operands=[target.result, list(op.arguments)],
                properties={name: held for name, held in op.properties.items() if name != "target"},
                attributes=dict(op.attributes),
                result_types=[[result.type for result in op.results]],
            )
            Rewriter.replace_op(op, [target, made], list(made.results))


def recover_types(region: Region, program: ProgramDB, lines: bool = False) -> bool:
    changed = False
    for op in ops_of(region):
        if not _TAKES_AN_ADDRESS(type(op)):
            continue
        if isinstance(op, LoadOp):
            changed |= _replace(op, 0, _address(program, op.address, size_of(op.result)))
        elif isinstance(op, StoreOp):
            changed |= _replace(op, 0, _address(program, op.address, size_of(op.value)))
            changed |= _replace(op, 1, _symbol(program, op.value, True, lines))
        elif isinstance(op, CallOp | CallIndOp | high.CallOp):
            for index, value in enumerate(op.operands):
                changed |= _replace(op, index, _symbol(program, value, True, lines))
    return changed


def narrow_returns(region: Region, context: FunctionContext) -> bool:
    """Hand back the narrow value when every way out widens one of the same width.

    A function that returns `int` leaves it in the low half of a register,
    and what the caller is given is that half.
    """
    exits = [op for op in ops_of(region) if isinstance(op, ReturnOp) and op.values]
    widths: set[int] = set()
    signs: set[str] = set()
    for op in exits:
        value = op.values[0]
        widened = match(value, "INT_ZEXT") or match(value, "INT_SEXT")
        if widened is not None:
            widths.add(size_of(widened[0]))
            signs.add(name_of(value) or "")
        elif constant(value) is None:
            return False
    numbers = [k for op in exits if (k := constant(op.values[0])) is not None]
    if not widths and numbers and max(numbers) >> 32 == 0 and max(numbers) >> 31:
        # Only constants, one of them a negative `int`: 32 bits, signed.
        widths, signs = {4}, {"INT_SEXT"}
    if len(widths) != 1:
        return False
    (width,) = widths
    for op in exits:
        value = op.values[0]
        known = constant(value)
        if known is not None and known >> (8 * width) not in (
            0,
            (1 << 8 * (size_of(value) - width)) - 1,
        ):
            return False
    for op in exits:
        value = op.values[0]
        known = constant(value)
        if known is None:
            narrow = (match(value, "INT_ZEXT") or match(value, "INT_SEXT") or [value])[0]
        else:
            made = ConstOp.of(known, width)
            block = op.parent_block()
            assert block is not None
            block.insert_op_before(made, op)
            narrow = made.result
        op.operands[0] = narrow
    signature = context.notes.setdefault("signature", {"params": 0, "returns": True})
    signature["return_size"] = width
    signature["return_signed"] = signs == {"INT_SEXT"}
    return True


def narrow_parameters(region: Region, context: FunctionContext) -> bool:
    """Give a parameter the width of the part of its register the function reads."""
    registers = context.notes.get("parameters", [])
    signature = context.notes.setdefault("signature", {"params": 0, "returns": False})
    sizes: dict[str, int] = signature.setdefault("param_sizes", {})
    bigendian = context.analysis.language.register_space.bigendian
    changed = False
    for op in ops_of(region):
        if not isinstance(op, InputOp):
            continue
        space, offset, size = op.varnode.key
        if op.varnode.key not in registers:
            # Already read as part of its register: note how wide a part.
            for index, (home, start, length) in enumerate(registers):
                if space == home and start <= offset and offset + size <= start + length:
                    sizes[str(index)] = max(size, sizes.get(str(index), 0))
            continue
        uses = list(op.result.uses)
        cuts = [
            use.operation.results[0]
            for use in uses
            if use.index == 0
            and use.operation.results
            and match(use.operation.results[0], "SUBPIECE") is not None
            and constant(use.operation.operands[1]) == 0
        ]
        if not cuts or len(cuts) != len(uses):
            continue
        width = max(size_of(cut) for cut in cuts)
        if width >= size:
            continue
        where = offset + size - width if bigendian else offset
        narrow = InputOp.build(
            properties={"varnode": VarnodeAttr.of(space, where, width)},
            result_types=[int_type(width)],
        )
        block = op.parent_block()
        assert block is not None
        block.insert_op_before(narrow, op)
        for cut in cuts:
            if size_of(cut) == width:
                cut.replace_all_uses_with(narrow.result)
            else:
                cut.owner.operands[0] = narrow.result
        sizes[str(registers.index(op.varnode.key))] = width
        changed = True
    return changed


def called_as(program: ProgramDB, name: str) -> dict[str, Any]:
    """What is known of how the function `name` is called: what was found of one of the
    program's own, or what its header says of a library's."""
    function = program.function_named(name)
    if function is not None and not function.thunk:
        return json.loads(function.signature) if function.signature else {}
    described = by_header(name)
    return {} if described is None else described.signature


def narrow_calls(region: Region, program: ProgramDB) -> bool:
    """Give each call's arguments and result the widths its callee was found to use."""
    changed = False
    for op in ops_of(region):
        if not isinstance(op, high.CallOp):
            continue
        signature = called_as(program, op.callee.data)
        block = op.parent_block()
        assert block is not None
        for index, wanted in signature.get("param_sizes", {}).items():
            if int(index) >= len(op.arguments):
                continue
            value = op.arguments[int(index)]
            if size_of(value) <= wanted:
                continue
            zero = ConstOp.of(0, 4)
            cut = compute(OPCODE_NUMBERS["SUBPIECE"], [value, zero.result], wanted)
            block.insert_ops_before([zero, cut], op)
            op.operands[int(index)] = cut.result
            changed = True
        width = signature.get("return_size")
        if not op.res or not op.res[0].uses or not width or width >= size_of(op.res[0]):
            continue
        made = high.CallOp.build(
            operands=[list(op.arguments)],
            properties=dict(op.properties),
            attributes=dict(op.attributes),
            result_types=[[int_type(width), *(r.type for r in op.res[1:])]],
        )
        name = "INT_SEXT" if signature.get("return_signed") else "INT_ZEXT"
        wide = compute(OPCODE_NUMBERS[name], [made.res[0]], size_of(op.res[0]))
        block.insert_ops_before([made, wide], op)
        op.res[0].replace_all_uses_with(wide.result)
        for old, new in zip(op.res[1:], made.res[1:], strict=True):
            old.replace_all_uses_with(new)
        block.erase_op(op)
        changed = True
    return changed


@register_pass
class Types:
    name = "types"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        region = body_of(module)
        program = context.analysis.program
        told = context.options.get("types", {})
        through_pointers(region, context.analysis.pointer_size)
        changed = recover_types(region, program, bool(told.get("text_lines")))
        changed |= narrow_calls(region, program)
        if changed:
            # The sums the addresses were made of have nothing left to do.
            simplify(region)
        narrowed = narrow_parameters(region, context)
        # The width of a floating-point result was settled when its register was.
        if not context.notes["signature"].get("returns_real"):
            narrowed |= narrow_returns(region, context)
        if narrowed:
            simplify(region)
        function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        # C's standard says what `main` is passed, and that is no structure.
        if told.get("structures") and function.sym_name.data != "main":
            recover_structures(region, context, bool(told.get("structure_arrays")))
