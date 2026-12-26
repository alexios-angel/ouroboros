"""Names what a function reaches in the operating system without calling it, and where it
stops on purpose.

A read through the thread register at a known offset is a field of the
thread's block, and what such a field points at has fields of its own; memory
the kernel maps at a fixed address is named with its fields too. The layouts
come from the target's profile. What is found is printed by name and noted as
a finding; an offset nobody knows is left exactly as it was and noted as well.
"""

from __future__ import annotations

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Operation, Region, SSAValue

from ouroboros.abi.profiles import Field, Profile
from ouroboros.core.registry import register_pass
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    AT,
    CallIndOp,
    CallOp,
    CallOtherOp,
    ConstOp,
    InputOp,
    LoadOp,
    StoreOp,
    constant,
    fits,
    size_of,
)
from ouroboros.passes.context import FunctionContext, body_of, ops_of
from ouroboros.passes.pcode.rules import match
from ouroboros.passes.pcode.ssa import register_key

BLOCK = "direct access to a process or thread block"
WRITTEN = "process or thread block written"
ENVIRONMENT = "environment check"
FIXED = "fixed kernel-shared address"
# How far a fixed mapping is taken to reach.
PAGE = 0x1000


def _named(text: str, structure: str, like: SSAValue) -> high.NamedOp:
    return high.NamedOp.build(
        properties={"text": StringAttr(text), "structure": StringAttr(structure)},
        result_types=[like.type],
    )


def _structure(value: SSAValue, abi: Profile, context: FunctionContext) -> str:
    """The structure `value` points at, or nothing."""
    owner = value.owner
    if isinstance(owner, high.CallOp):
        # The pointer a library function hands back: by now a call has the
        # one result its callee gives.
        return abi.structure_functions.get(owner.callee.data, "")
    if isinstance(owner, high.NamedOp):
        return owner.structure.data
    if isinstance(owner, LoadOp) and isinstance(owner.address.owner, high.MemberOp):
        return owner.address.owner.target.data
    return ""


# What the language calls an instruction that is made to be none, such as `ud2`. Compilers
# put one where control must not get to.
TRAP = "invalidInstructionException"


def name_traps(region: Region) -> None:
    """Write an instruction that is made to be none as `__builtin_trap()`. The language has it
    look up a handler and jump to that, which here is a call nothing comes back from."""
    for op in ops_of(region):
        if not isinstance(op, CallOtherOp) or op.userop.data != TRAP:
            continue
        handled = [use.operation for result in op.results for use in result.uses]
        if not all(isinstance(call, CallIndOp) for call in handled):
            continue
        for call in handled:
            _forget(call)
        trap = CallOtherOp.build(
            operands=[[]],
            properties={"userop": StringAttr("__builtin_trap")},
            attributes=dict(op.attributes),
            result_types=[[]],
        )
        _before(op, trap)
        op.detach()
        op.erase()


def _forget(op: Operation) -> None:
    """Take out an operation that is never come to the end of."""
    for result in op.results:
        zero = ConstOp.of(0, size_of(result))
        _before(op, zero)
        result.replace_all_uses_with(zero.result)
    op.detach()
    op.erase()


def _before(op: Operation, made: Operation) -> None:
    block = op.parent_block()
    assert block is not None
    block.insert_op_before(made, op)


def _where(op: Operation, entry: int) -> int:
    """The address of the instruction `op` came from."""
    at: Operation | None = op
    while at is not None:
        if AT in at.attributes:
            noted = at.attributes[AT]
            assert isinstance(noted, IntAttr)
            return noted.data
        at = at.next_op
    return entry


# The operations that may reach the system: a register read, a call, memory read or written.
_MAY_REACH_THE_SYSTEM = fits(InputOp, CallOp, LoadOp, StoreOp)


def name_system(region: Region, abi: Profile, context: FunctionContext) -> None:
    language = context.analysis.language
    found: list[tuple[int, str, str]] = context.notes.setdefault("findings", [])
    thread = register_key(language, abi.thread_register) if abi.thread_register else None
    for op in ops_of(region):
        if not _MAY_REACH_THE_SYSTEM(type(op)):
            continue
        if isinstance(op, InputOp) and op.varnode.key == thread:
            made = _named(abi.thread_block, abi.thread_structure, op.result)
            _before(op, made)
            op.result.replace_all_uses_with(made.result)
            op.detach()
            op.erase()
            if not abi.thread_structure:
                found.append((_where(made, context.entry), BLOCK, "the thread pointer"))
        elif isinstance(op, CallOp) and op.target.data in abi.fixed_functions:
            name = abi.fixed_functions[op.target.data]
            call = high.CallOp.build(
                operands=[list(op.arguments)],
                properties={"callee": StringAttr(name)},
                attributes=dict(op.attributes),
                result_types=[[r.type for r in op.results]],
            )
            _before(op, call)
            for old, new in zip(op.results, call.results, strict=True):
                old.replace_all_uses_with(new)
            op.detach()
            op.erase()
            found.append((_where(call, context.entry), FIXED, name))
        elif isinstance(op, LoadOp | StoreOp):
            _member(op, abi, context, found)


def _signed(value: SSAValue) -> int:
    number = constant(value) or 0
    bits = 8 * size_of(value)
    return number - (1 << bits) if number >> (bits - 1) else number


def _thread_local(
    abi: Profile, context: FunctionContext, offset: int, size: int, like: SSAValue
) -> high.SymbolOp | None:
    """The thread-local variable `offset` bytes from the thread pointer, when there is one."""
    program = context.analysis.program
    total = program.meta("tls_size")
    if total is None or not abi.tls_variant:
        return None
    align = program.meta("tls_align", 1)
    if abi.tls_variant == 2:
        within = offset + -(-total // align) * align
    else:
        within = offset - -(-abi.tls_head // align) * align
    if not within >= 0 or within + size > total:
        return None
    known = program.thread_local_at(within)
    name = known[0] if known is not None else f"tls_{within:x}"
    return high.SymbolOp.build(
        properties={"address": IntAttr(within), "symbol": StringAttr(name)},
        result_types=[like.type],
    )


def _member(
    op: LoadOp | StoreOp, abi: Profile, context: FunctionContext, found: list[tuple[int, str, str]]
) -> None:
    """Write the address `op` uses as a field of a structure, when it is one."""
    address = op.address
    size = size_of(op.result if isinstance(op, LoadOp) else op.value)
    base: SSAValue | None = None
    offset = 0
    kind = BLOCK
    fixed = constant(address)
    if fixed is not None:
        for start, (text, structure) in abi.fixed.items():
            if start <= fixed < start + PAGE:
                made = _named(text, structure, address)
                _before(op, made)
                base, offset, kind = made.result, fixed - start, FIXED
    elif (sum_ := match(address, "INT_ADD")) is not None and constant(sum_[1]) is not None:
        base, offset = sum_[0], _signed(sum_[1])
    elif (less := match(address, "INT_SUB")) is not None and constant(less[1]) is not None:
        base, offset = less[0], -_signed(less[1])
    else:
        base = address
    if base is None:
        return
    where = _where(op, context.entry)
    owner = base.owner
    if isinstance(owner, high.NamedOp) and owner.text.data == abi.thread_block:
        variable = _thread_local(abi, context, offset, size, address)
        if variable is not None:
            _before(op, variable)
            op.operands[0] = variable.result
            context.notes.setdefault("thread_locals", set()).add(
                (variable.symbol.data, variable.address.data, size)
            )
            return
    structure = _structure(base, abi, context)
    if not structure:
        return
    field: Field | None = abi.structures.get(structure, {}).get(offset)
    if field is None or field.size != size:
        found.append((where, kind, f"{structure}+{offset:#x}, {size} bytes: not a known field"))
        return
    member = high.MemberOp.build(
        operands=[base],
        properties={
            "field": StringAttr(field.name),
            "size": IntAttr(field.size),
            "alias": StringAttr(field.alias),
            "target": StringAttr(field.target),
        },
        result_types=[address.type],
    )
    _before(op, member)
    op.operands[0] = member.result
    found.append((where, *describe(op, structure, field, kind)))
    asked = abi.environment_fields.get(f"{structure}.{field.name}")
    if asked is not None and isinstance(op, LoadOp):
        what = f"reads {structure}.{field.name}"
        found.append((where, ENVIRONMENT, f"{asked.category}: {what} ({asked.tells})"))


def describe(op: LoadOp | StoreOp, structure: str, field: Field, kind: str) -> tuple[str, str]:
    """The kind and the detail of the finding for an access of `field`."""
    detail = f"{structure}.{field.name}" + ("" if field.documented else " (undocumented)")
    if isinstance(op, LoadOp):
        return kind, detail
    stored = constant(op.value)
    if stored is not None:
        detail += f" = {stored:#x}"
    if field.written:
        detail += f": {field.written}"
    return WRITTEN, detail


@register_pass
class System:
    name = "system"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        name_traps(body_of(module))
        abi = context.analysis.abi
        if isinstance(abi, Profile):
            name_system(body_of(module), abi, context)
