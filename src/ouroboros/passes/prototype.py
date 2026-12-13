"""Works out what each call passes and what the function itself takes and returns.

SSA construction hands every call all the argument registers of the calling
convention. Here each call is cut down to the arguments the callee takes:
from the callee's own recovered signature, from the table of library
functions, or, when neither knows it, from which registers the caller set.
"""

from __future__ import annotations

import json
from typing import Any

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import BlockArgument, Operation, Region, SSAValue

from ouroboros.abi import mangled
from ouroboros.abi.libraries import interfaces
from ouroboros.abi.prototypes import LIBRARY, conversions
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    CallIndOp,
    CallOp,
    InputOp,
    LoadOp,
    ReturnOp,
    UndefOp,
    constant,
)
from ouroboros.passes.cfg_to_scf import predecessors
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.simplify import simplify
from ouroboros.passes.ssa import Key, register_key

LONGEST_FORMAT = 512


def c_string(program: ProgramDB, address: int) -> str | None:
    """The NUL-terminated text at `address`, if that is what is there."""
    data = program.read(address, LONGEST_FORMAT)
    end = data.find(b"\0")
    if end < 0:
        return None
    try:
        return data[:end].decode("ascii")
    except UnicodeDecodeError:
        return None


def callee_of(program: ProgramDB, op: Operation) -> tuple[str | None, dict[str, Any] | None]:
    """The name of the function a call goes to and its stored signature, where known."""
    if isinstance(op, CallOp):
        function = program.function_at(op.target.data)
        if function is None:
            return None, None
        return function.name, json.loads(function.signature) if function.signature else None
    if isinstance(op, CallIndOp) and isinstance(load := op.callee.owner, LoadOp):
        slot = constant(load.address)
        if slot is not None:
            return program.import_at(slot), None
    return None, None


def _is_set(value: SSAValue, seen: set[SSAValue] | None = None) -> bool:
    """Whether the caller put this value in the register, as far as can be told.

    A value that arrives from several places was set only if all of them set it.
    """
    if isinstance(value, BlockArgument):
        seen = seen or set()
        if value in seen:
            return True
        seen.add(value)
        coming = [edge.operands[value.index] for edge in predecessors(value.block)]
        return bool(coming) and all(_is_set(other, seen) for other in coming)
    return not isinstance(value.owner, UndefOp | InputOp)


def argument_count(
    program: ProgramDB, name: str | None, signature: dict[str, Any] | None, values: list[SSAValue]
) -> int:
    if signature is not None:
        return min(int(signature["params"]), len(values))
    known = LIBRARY.get(name or "")
    if known is not None:
        count = known.arguments
        if known.format is not None and known.format < len(values):
            where = constant(values[known.format])
            text = None if where is None else c_string(program, where)
            # Without the format text, fall back on what was set.
            count += conversions(text) if text is not None else max(
                0, _set_count(values) - count
            )  # fmt: skip
        return min(count, len(values))
    described = interfaces().functions.get(name or "")
    if described is not None:
        # A library's header says how many arguments there are; more may
        # follow the fixed ones of a variadic function.
        count = len(described.parameters)
        if described.variadic:
            count = max(count, _set_count(values))
        return min(count, len(values))
    written = mangled.read(program.meta(f"mangled.{name}") or name or "")
    if written is not None and written.parameters is not None:
        # A C++ name states its parameters. It does not say whether an object
        # comes first, so one more is kept when the caller set one more.
        count = len(written.parameters)
        return min(count + (_set_count(values) > count), len(values))
    return _set_count(values)


def _set_count(values: list[SSAValue]) -> int:
    return max((index + 1 for index, value in enumerate(values) if _is_set(value)), default=0)


def trim_calls(region: Region, context: FunctionContext, integers: list[Key]) -> None:
    program = context.analysis.program
    for op in tuple(region.walk()):
        if not isinstance(op, CallOp | CallIndOp) or op.inputs is None:
            continue
        keys = [attr.key for attr in op.inputs.data]
        values = [value for key, value in zip(keys, op.arguments, strict=True) if key in integers]
        name, signature = callee_of(program, op)
        kept = values[: argument_count(program, name, signature, values)]
        results = [result.type for result in op.results]
        made: Operation
        if name is not None:
            made = high.CallOp.build(
                operands=[kept],
                # A mangled import is written under the identifier chosen for it.
                properties={"callee": StringAttr(program.meta(f"cname.{name}", name))},
                attributes=dict(op.attributes),
                result_types=[results],
            )
        else:
            made = type(op).build(
                operands=[*([op.callee] if isinstance(op, CallIndOp) else []), kept],
                properties={k: v for k, v in op.properties.items() if k != "inputs"},
                attributes=dict(op.attributes),
                result_types=[results],
            )
        block = op.parent
        assert block is not None
        block.insert_op_before(made, op)
        for old, new in zip(op.results, made.results, strict=True):
            old.replace_all_uses_with(new)
        block.erase_op(op)


def own_signature(region: Region, integers: list[Key], result: Key | None) -> dict[str, Any]:
    """Count the parameters the function reads and see whether it hands a value back."""
    params = 0
    for op in region.walk():
        if isinstance(op, InputOp) and op.result.uses:
            space, offset, size = op.varnode.key
            for index, key in enumerate(integers):
                if space == key[0] and key[1] <= offset and offset + size <= key[1] + key[2]:
                    params = max(params, index + 1)
    returns = False
    exits = [op for op in region.walk() if isinstance(op, ReturnOp)]
    for op in exits:
        value = op.values[0] if op.values else None
        if value is None or isinstance(value.owner, UndefOp):
            continue
        if isinstance(value.owner, InputOp) and value.owner.varnode.key == result:
            continue
        returns = True
    for op in exits:
        block = op.parent
        assert block is not None
        made = ReturnOp.build(
            operands=[list(op.values[:1]) if returns else []], attributes=dict(op.attributes)
        )
        block.insert_op_before(made, op)
        block.erase_op(op)
    return {"params": params, "returns": returns}


def recover_prototypes(region: Region, context: FunctionContext) -> None:
    analysis = context.analysis
    prototype = analysis.conventions.default
    integers = [
        key
        for name in prototype.integer_arguments
        if (key := register_key(analysis.language, name)) is not None
    ]
    result = (
        register_key(analysis.language, prototype.integer_result)
        if prototype.integer_result
        else None
    )
    trim_calls(region, context, integers)
    # Registers only the untrimmed calls read are not parameters.
    simplify(region)
    context.notes["signature"] = own_signature(region, integers, result)
    context.notes["parameters"] = integers
