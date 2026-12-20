"""Works out what each call passes and what the function itself takes and returns.

SSA construction hands every call all the argument registers of the calling
convention. Here each call is cut down to the arguments the callee takes:
from the callee's own recovered signature, from the table of library
functions, or, when neither knows it, from which registers the caller set.

What the program knows of a callee is asked through `Calls`. The compiled twin
of `heritage` asks the same questions in the same order, so both are told the
same.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import BlockArgument, Operation, Region, SSAValue

import ouroboros.abi.printf as printf
from ouroboros.abi import mangled, prototypes
from ouroboros.abi.libraries import interfaces
from ouroboros.abi.profiles import Prototype
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    CallIndOp,
    CallOp,
    ConstOp,
    InputOp,
    LoadOp,
    ReturnOp,
    UndefOp,
    compute,
    constant,
)
from ouroboros.passes.cfg_to_scf import predecessors
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.simplify import simplify
from ouroboros.passes.ssa import Key, register_key
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import INT_ADD

LONGEST_FORMAT = 512
# The ways the number of arguments a call passes is found. The compiled twin knows them
# by these numbers.
#
#   EXACTLY    the callee's own signature, or what is known of a library function, says
#              how many
#   FORMATTED  a library function that takes a format: so many always, and one more for
#              each conversion in the format's text
#   AT_LEAST   a library's header says how many, and that more may follow
#   MANGLED    a C++ name states its parameters, but not whether an object comes first
#   AS_SET     nothing is known: as many as the caller set
EXACTLY, FORMATTED, AT_LEAST, MANGLED, AS_SET = range(5)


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


class Called(NamedTuple):
    """What the program knows of where a call goes."""

    # The name the callee is written under. A call of one that has no name stays a call
    # of an address or of a value.
    name: str | None
    # How the number of its arguments is found: one of the ways above, the count that
    # way goes by and, for a function that takes a format, which argument the format is.
    way: int
    count: int
    format: int


def counted_by(
    program: ProgramDB, name: str | None, signature: dict[str, Any] | None
) -> tuple[int, int, int]:
    """How the arguments of a call of `name` are counted: the way, its count, its format."""
    if signature is not None:
        return EXACTLY, int(signature["params"]), 0
    known = prototypes.LIBRARY.get(name or "")
    if known is not None:
        if known.format is None:
            return EXACTLY, known.arguments, 0
        return FORMATTED, known.arguments, known.format
    described = interfaces().functions.get(name or "")
    if described is not None:
        # A library's header says how many arguments there are; more may
        # follow the fixed ones of a variadic function.
        return (AT_LEAST if described.variadic else EXACTLY), len(described.parameters), 0
    written = mangled.read(program.meta(f"mangled.{name}") or name or "")
    if written is not None and written.parameters is not None:
        # A C++ name states its parameters. It does not say whether an object
        # comes first, so one more is kept when the caller set one more.
        return MANGLED, len(written.parameters), 0
    return AS_SET, 0, 0


class Calls:
    """What `trim_calls` asks of the program: where each call goes, and a format's text."""

    __slots__ = ("program",)

    def __init__(self, program: ProgramDB) -> None:
        self.program = program

    def at(self, target: int) -> Called:
        """The function at `target`, for a call of a known address."""
        function = self.program.function_at(target)
        if function is None:
            return self._called(None, None)
        signature = json.loads(function.signature) if function.signature else None
        return self._called(function.name, signature)

    def through(self, slot: int) -> Called:
        """What is imported at `slot`, for a call through a pointer loaded from there."""
        return self._called(self.program.import_at(slot), None)

    def nobody(self) -> Called:
        """A callee nothing is known of, for any other computed call."""
        return self._called(None, None)

    def conversions(self, address: int) -> int | None:
        """How many values the format text at `address` asks for. None when no text is there."""
        text = c_string(self.program, address)
        return None if text is None else prototypes.conversions(text)

    def _called(self, name: str | None, signature: dict[str, Any] | None) -> Called:
        program = self.program
        # A mangled import is written under the identifier chosen for it.
        written = None if name is None else program.meta(f"cname.{name}", name)
        return Called(written, *counted_by(program, name, signature))


def callee_of(calls: Calls, op: Operation) -> Called:
    """What the program knows of the function a call goes to."""
    if isinstance(op, CallOp):
        return calls.at(op.target.data)
    if isinstance(op, CallIndOp) and isinstance(load := op.callee.owner, LoadOp):
        slot = constant(load.address)
        if slot is not None:
            return calls.through(slot)
    return calls.nobody()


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


def argument_count(calls: Calls, called: Called, values: list[SSAValue]) -> int:
    """How many of `values`, the argument registers in their order, a call passes."""
    way, count = called.way, called.count
    if way == FORMATTED:
        if called.format < len(values):
            where = constant(values[called.format])
            asked = None if where is None else calls.conversions(where)
            # Without the format text, fall back on what was set.
            count = count + asked if asked is not None else max(count, _set_count(values))
    elif way == AT_LEAST:
        count = max(count, _set_count(values))
    elif way == MANGLED:
        count += _set_count(values) > count
    elif way == AS_SET:
        count = _set_count(values)
    return min(count, len(values))


def _set_count(values: list[SSAValue]) -> int:
    return max((index + 1 for index, value in enumerate(values) if _is_set(value)), default=0)


class Stacked(NamedTuple):
    """Where a call is passed what its registers do not hold: the stack pointer it reads,
    how far past that the first such word is, how many bytes a word is, whether a long is
    read at 32 bits, as on Windows, and whether memory keeps the high byte first."""

    pointer: Key
    first: int
    word: int
    windows: bool
    bigendian: bool


def passed_on_stack(
    op: CallOp | CallIndOp, called: Called, values: list[SSAValue], calls: Calls, stack: Stacked
) -> list[SSAValue]:
    """What a call of the printf family is passed beyond its registers: a value read off
    the stack, where the convention puts it, for each value its format asks for that the
    registers do not hold. A format with a floating-point conversion passes values in
    other registers as well, and the scanf family's own conversions differ; neither is
    given any."""
    known = prototypes.LIBRARY.get(called.name or "")
    if called.way != FORMATTED or called.format >= len(values) or not known or known.scans:
        return []
    where = constant(values[called.format])
    text = None if where is None else c_string(calls.program, where)
    read = None if text is None else printf.widths(text, word=stack.word, windows=stack.windows)
    beyond = (read or [])[len(values) - called.format - 1 :]
    if not beyond:
        return []
    keys = [attr.key for attr in op.inputs.data] if op.inputs else []
    return stack_words(op, op.arguments[keys.index(stack.pointer)], beyond, stack)


def stack_words(
    op: Operation, pointer: SSAValue, widths: list[int], stack: Stacked
) -> list[SSAValue]:
    """Values of `widths` bits read, before `op`, off the stack `pointer` points at, a word
    each from where the convention puts the first value the registers do not hold. A
    value narrower than its word is in the word's low bytes."""
    block = op.parent
    assert block is not None
    loads = []
    for slot, bits in enumerate(widths):
        low = stack.word - bits // 8 if stack.bigendian else 0
        offset = ConstOp.of(stack.first + slot * stack.word + low, stack.pointer[2])
        address = compute(INT_ADD, [pointer, offset.result], stack.pointer[2])
        load = LoadOp.of(address.result, bits // 8)
        block.insert_ops_before([offset, address, load], op)
        loads.append(load.result)
    return loads


def trim_calls(
    region: Region, calls: Calls, integers: list[Key], stack: Stacked | None = None
) -> None:
    for op in tuple(region.walk()):
        if not isinstance(op, CallOp | CallIndOp) or op.inputs is None:
            continue
        keys = [attr.key for attr in op.inputs.data]
        values = [value for key, value in zip(keys, op.arguments, strict=True) if key in integers]
        called = callee_of(calls, op)
        kept = values[: argument_count(calls, called, values)]
        if stack is not None and len(kept) == len(values):
            kept += passed_on_stack(op, called, values, calls, stack)
        results = [result.type for result in op.results]
        made: Operation
        if called.name is not None:
            made = high.CallOp.build(
                operands=[kept],
                properties={"callee": StringAttr(called.name)},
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


def integer_registers(language: Language, prototype: Prototype) -> tuple[list[Key], Key | None]:
    """The registers whole numbers and addresses are passed in, in their order, and the
    one such a result comes back in."""
    integers = [
        key
        for name in prototype.integer_arguments
        if (key := register_key(language, name)) is not None
    ]
    result = register_key(language, prototype.integer_result) if prototype.integer_result else None
    return integers, result


def stacked_of(analysis: Analysis) -> Stacked | None:
    """Where the program's convention passes a call what its registers do not hold, when it
    says."""
    first = analysis.conventions.default.stack_arguments
    pointer = register_key(analysis.language, analysis.conventions.stack_pointer)
    if first is None or pointer is None:
        return None
    windows = analysis.program.meta("os") == "windows"
    bigendian = analysis.language.default_space.bigendian
    return Stacked(pointer, first, analysis.pointer_size, windows, bigendian)


def recover_prototypes(region: Region, context: FunctionContext, stack: bool = False) -> None:
    analysis = context.analysis
    integers, result = integer_registers(analysis.language, analysis.conventions.default)
    trim_calls(region, Calls(analysis.program), integers, stacked_of(analysis) if stack else None)
    # Registers only the untrimmed calls read are not parameters.
    simplify(region)
    context.notes["signature"] = own_signature(region, integers, result)
    context.notes["parameters"] = integers
