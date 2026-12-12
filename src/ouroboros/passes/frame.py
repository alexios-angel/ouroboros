"""Recovers the stack frame: which stack slots are plain variables and which are
objects in memory.

Every stack address is the stack pointer on entry plus a constant. A slot the
function only ever loads from and stores to directly becomes a variable in
SSA form, like a register. A slot whose address is used any other way, handed
to a call or indexed, stays in memory, and so does everything from it up to
the next such slot or the top of the frame, since whoever holds the address
may reach that far. What stays in memory is named by a `high.var`.
"""

from __future__ import annotations

from xdsl.dialects.builtin import IntAttr
from xdsl.ir import Operation, Region, SSAValue

from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    InputOp,
    LoadOp,
    ReadOp,
    StoreOp,
    VarnodeAttr,
    WriteOp,
    constant,
    size_of,
)
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.rules import match
from ouroboros.passes.ssa import REGISTER, Key, cover, promote, register_key

STACK = "stack"
# An object above the return address has no known end.
FAR = 1 << 31


def _signed(value: int, size: int) -> int:
    bits = 8 * size
    return value - (1 << bits) if value >> (bits - 1) else value


def stack_addresses(region: Region, pointer: Key) -> dict[SSAValue, int]:
    """Every value that is the entry stack pointer plus a constant, with the constant."""
    found: dict[SSAValue, int] = {}
    for op in region.walk():
        if isinstance(op, InputOp) and op.varnode.key == pointer:
            found[op.result] = 0
            for use in op.result.uses:
                added = (
                    match(use.operation.results[0], "INT_ADD") if use.operation.results else None
                )
                if added is not None and added[0] is op.result:
                    step = constant(added[1])
                    if step is not None:
                        found[use.operation.results[0]] = _signed(step, pointer[2])
    return found


def _is_kept(value: SSAValue, pointer: Key) -> bool:
    """Whether a stored value is a register as the caller left it, or the stack guard."""
    owner = value.owner
    if isinstance(owner, InputOp):
        return owner.varnode.key[0] == REGISTER and owner.varnode.key != pointer
    if isinstance(owner, LoadOp):
        # ponytail: the guard is read through the thread pointer, as on x86 Linux.
        # Other systems keep it in a global, which needs its own recognition.
        sides = match(owner.address, "INT_ADD")
        return sides is not None and isinstance(sides[0].owner, InputOp)
    return False


def recover_frame(region: Region, context: FunctionContext) -> None:
    analysis = context.analysis
    pointer = register_key(analysis.language, analysis.conventions.stack_pointer)
    assert pointer is not None
    addresses = stack_addresses(region, pointer)
    # Offsets loaded from or stored to directly, with the widest access of each.
    direct: dict[int, int] = {}
    escaped: set[int] = set()
    for value, offset in addresses.items():
        for use in value.uses:
            op = use.operation
            if isinstance(op, LoadOp) and use.index == 0:
                direct[offset] = max(direct.get(offset, 0), size_of(op.result))
            elif isinstance(op, StoreOp) and use.index == 0:
                direct[offset] = max(direct.get(offset, 0), size_of(op.value))
            elif not (op.results and op.results[0] in addresses):
                escaped.add(offset)

    # Where the caller's registers and the stack guard are kept, no object of
    # the function's own reaches: the compiler puts them above the locals.
    kept = {
        offset
        for value, offset in addresses.items()
        for use in value.uses
        if isinstance(use.operation, StoreOp)
        and use.index == 0
        and _is_kept(use.operation.value, pointer)
    }
    ordered = sorted(escaped | kept)

    def reach(offset: int) -> int:
        """Where the object whose address escaped at `offset` may extend to."""
        later = [other for other in ordered if other > offset]
        return later[0] if later else (0 if offset < 0 else FAR)

    def in_memory(offset: int, size: int) -> bool:
        return any(start < offset + size and offset < reach(start) for start in sorted(escaped))

    # Slots nothing else can reach become variables.
    for value, offset in addresses.items():
        for use in tuple(value.uses):
            op = use.operation
            block = op.parent
            assert block is not None
            if isinstance(op, LoadOp) and use.index == 0:
                size = size_of(op.result)
                if in_memory(offset, size):
                    continue
                where = VarnodeAttr.of(STACK, offset, size)
                made: Operation = ReadOp.build(
                    properties={"varnode": where}, result_types=[op.result.type]
                )
                block.insert_op_before(made, op)
                op.result.replace_all_uses_with(made.results[0])
            elif isinstance(op, StoreOp) and use.index == 0:
                size = size_of(op.value)
                if in_memory(offset, size):
                    continue
                where = VarnodeAttr.of(STACK, offset, size)
                made = WriteOp.build(operands=[op.value], properties={"varnode": where})
                block.insert_op_before(made, op)
            else:
                continue
            block.erase_op(op)
    places = cover(region, lambda space: space == STACK, analysis.language.default_space.bigendian)
    promote(region, places)

    # What is left in memory gets a name.
    starts = sorted(
        escaped | {offset for offset, size in direct.items() if in_memory(offset, size)}
    )
    entry = region.first_block
    assert entry is not None and entry.first_op is not None
    frame: list[tuple[int, int]] = []
    for index, start in enumerate(starts):
        stop = starts[index + 1] if index + 1 < len(starts) else reach(start)
        extent = max(1, stop - start) if start in escaped else direct[start]
        if start not in escaped:
            extent = min(extent, max(1, stop - start))
        frame.append((start, extent))
        made_var = high.VarOp.build(
            properties={"offset": IntAttr(start), "size": IntAttr(extent)},
            result_types=[next(iter(addresses)).type],
        )
        entry.insert_op_before(made_var, entry.first_op)
        for value, offset in addresses.items():
            if offset == start:
                value.replace_all_uses_with(made_var.result)
    context.notes["frame"] = frame
