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
from ouroboros.abi.libraries import Function, interfaces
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
    size_of,
)
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.graph.edges import predecessors
from ouroboros.passes.pcode.lanes import take_from_lanes
from ouroboros.passes.pcode.pairs import (
    KEPT,
    NOTHING,
    ONE,
    PAIR,
    UNKNOWN,
    arithmetic_of,
    before_call,
    do_arithmetic,
    find_pairs,
    is_leftover,
    join_returns,
    settle,
    without_leftovers,
)
from ouroboros.passes.pcode.reals import (
    NO_REALS,
    Reals,
    cut,
    find_real_results,
    holds_reals,
    marked,
    passed_width,
    real_parameters,
    reals_of,
    result_width,
    return_reals,
    with_real_result,
)
from ouroboros.passes.pcode.simplify import simplify
from ouroboros.passes.pcode.ssa import Key, register_key, second_register
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import INT_ADD

LONGEST_FORMAT = 1 << 14
# What the libraries' interfaces call a `long double` and a complex number of them.
WIDE_REALS = ("f12", "f16", "f32")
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
    """The NUL-terminated text at `address`, if that is what is there. An empty one that can
    be written over is a buffer, whose text the program has yet to write."""
    data = program.read(address, LONGEST_FORMAT)
    end = data.find(b"\0")
    if end < 0 or (end == 0 and (home := program.segment_at(address)) and home.writable):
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
    # Which arguments are floating-point numbers, each with how many bytes wide it is, and
    # how wide such a result is: 0 when the result is none.
    reals: tuple[tuple[int, int], ...] = ()
    real_result: int = 0
    # Which registers the callee gives something back in: one of the ways of `pairs.py`.
    gives: int = UNKNOWN


def by_header(name: str | None) -> Function | None:
    """The library function `name` as its header declares it. None for one of numbers wider
    than a `double`, which no register of the usual kind is passed or given in."""
    described = interfaces().functions.get(name or "")
    if described is None or any(kind in WIDE_REALS for kind in (*described.takes, described.gives)):
        return None
    return described


def counted_by(
    program: ProgramDB, name: str | None, signature: dict[str, Any] | None
) -> tuple[int, int, int]:
    """How the arguments of a call of `name` are counted: the way, its count, its format."""
    if signature is not None:
        return EXACTLY, int(signature["params"]), 0
    known = prototypes.known(name)
    if known is not None:
        if known.format is None:
            return EXACTLY, known.arguments, 0
        return FORMATTED, known.arguments, known.format
    described = by_header(name)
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


def reals_by(
    program: ProgramDB, name: str | None, signature: dict[str, Any] | None
) -> tuple[tuple[tuple[int, int], ...], int]:
    """Which arguments of `name` are floating-point numbers, with the width of each, and
    the width of such a result, where the program or a table says."""
    described = by_header(name) if signature is None else None
    if described is not None:
        signature = described.signature
    if signature is not None:
        sizes = signature.get("param_sizes", {})
        reals = tuple((index, sizes.get(str(index), 8)) for index in signature.get("reals", ()))
        return reals, signature.get("return_size", 8) if signature.get("returns_real") else 0
    written = mangled.read(program.meta(f"mangled.{name}") or name or "")
    stated = written.parameters if written is not None else None
    widths = {"float": 4, "double": 8}
    return tuple((i, widths[text]) for i, text in enumerate(stated or ()) if text in widths), 0


def registers_given(described: Function | None, signature: dict[str, Any]) -> int:
    """Which registers a callee gives something back in, by a library's header or by its
    own signature."""
    if described is None:
        return PAIR if signature.get("pair") else KEPT if signature.get("keeps") else UNKNOWN
    if described.returns == "void":
        return NOTHING
    # ponytail: a structure of any other size, and a header of the older tables, which hold
    # no sizes, count as one register.
    return PAIR if described.gives[1:] == "16" else ONE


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

    def overwrites(self, target: int) -> list[tuple[int, int]] | None:
        """Which registers a call of the function at `target` may leave changed. None where
        that is not known."""
        function = self.program.function_at(target)
        if function is None or not function.signature:
            return None
        runs = json.loads(function.signature).get("overwrites")
        return None if runs is None else [(start, stop) for start, stop in runs]

    def conversions(self, address: int) -> int | None:
        """How many values the format text at `address` asks for. None when no text is there."""
        text = c_string(self.program, address)
        return None if text is None else prototypes.conversions(text)

    def takes(self, name: str, address: int, word: int, windows: bool) -> list[int] | None:
        """How many bits each value is read at that the format text at `address` asks for in a
        call of `name`, with `printf.REAL` for a floating-point number; None when that takes
        no format, or the text does not say. The scanf family has conversions of its own,
        each a pointer."""
        known = prototypes.known(name)
        text = c_string(self.program, address)
        # A star says here that what is read goes nowhere, and not that a number is passed.
        if known is None or text is None or (known.scans and "*" in text):
            return None
        read = printf.takes(text, word=word, windows=windows)
        return [8 * word] * len(read) if read and known.scans else read

    def _called(self, name: str | None, signature: dict[str, Any] | None) -> Called:
        program = self.program
        # A mangled import is written under the identifier chosen for it.
        written = None if name is None else program.meta(f"cname.{name}", name)
        counted = counted_by(program, name, signature)
        gives = registers_given(by_header(name) if signature is None else None, signature or {})
        return Called(written, *counted, *reals_by(program, name, signature), gives)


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
    return not is_leftover(value) and not isinstance(value.owner, UndefOp | InputOp)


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


def asked(
    calls: Calls, called: Called, whole: list[SSAValue], word: int, windows: bool
) -> list[int] | None:
    """How many bits each value is read at that the format of a call asks for, with
    `printf.REAL` for a floating-point number; None when the call takes no format, or its
    text is not known."""
    if called.way != FORMATTED or called.format >= len(whole) or called.name is None:
        return None
    where = constant(whole[called.format])
    return None if where is None else calls.takes(called.name, where, word, windows)


def stack_words(op: CallOp | CallIndOp, widths: list[int], stack: Stacked) -> list[SSAValue]:
    """Values of `widths` bits read, before `op`, off the stack, a word each from where the
    convention puts the first value the registers do not hold. A value narrower than its
    word is in the word's low bytes."""
    keys = [attr.key for attr in op.inputs.data] if op.inputs else []
    pointer = op.arguments[keys.index(stack.pointer)]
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


def reals_passed(
    op: Operation, calls: Calls, called: Called, sides: tuple[list[SSAValue], list[SSAValue]],
    how: Reals,
) -> tuple[dict[int, int], int]:  # fmt: skip
    """Which arguments of a call are floating-point numbers, with how many bytes wide each
    is, and how many arguments there are in all. `sides` are the values in the registers
    of whole numbers and in those of floating-point ones."""
    whole, real = sides
    reals = dict(called.reals)
    if called.way == EXACTLY:
        return reals, called.count
    # Only a 64-bit convention passes such numbers in registers of their own.
    read = asked(calls, called, whole, 8, False)
    if read is not None:
        found = {called.count + i: 8 for i, bits in enumerate(read) if bits == printf.REAL}
        return found, called.count + len(read)
    widths = [passed_width(value, how.pointer, op) if _is_set(value) else 0 for value in real]
    if not (reals if called.way == MANGLED else any(widths)):
        return {}, 0
    stated = called.count - len(reals)
    count = argument_count(calls, called._replace(count=stated), whole)
    if called.way == MANGLED:
        # The object a member function is called on comes before what its name states.
        return {index + (count > stated): width for index, width in reals.items()}, (
            count + len(reals)
        )
    if how.by_place:
        reals = {i: width for i, width in enumerate(widths) if width and not _is_set(whole[i])}
        return reals, max([count, *(index + 1 for index in reals)])
    found = max((index + 1 for index, width in enumerate(widths) if width), default=0)
    # The numbers come first, as in a signature of the program's own functions, but for a
    # function known to take other arguments before any that vary.
    first = 0 if called.way == AS_SET else count
    return {first + index: widths[index] or 8 for index in range(found)}, count + found


def in_registers(
    how: Reals, reals: dict[int, int], count: int, sides: tuple[list[SSAValue], list[SSAValue]]
) -> dict[int, SSAValue | None]:
    """What the registers hold of the `count` arguments of a call: of the whole numbers and
    the floating-point ones of `sides`, the latter at the places `reals` names. None for
    one past the registers."""
    whole, real = sides
    if how.by_place:
        return {
            i: (real if i in reals else whole)[i] if i < len(whole) else None for i in range(count)
        }
    left, others = iter(real), iter(whole)
    return {i: next(left if i in reals else others, None) for i in range(count)}


def past_registers(
    op: CallOp | CallIndOp, calls: Calls, called: Called, whole: list[SSAValue],
    given: dict[int, SSAValue | None], stack: Stacked,
) -> dict[int, SSAValue]:  # fmt: skip
    """The arguments of a call no register holds, which are None in `given`, read off the
    stack, each as wide as a format says."""
    beyond = [i for i, value in given.items() if value is None]
    if not beyond:
        return {}
    read = asked(calls, called, whole, stack.word, stack.windows)
    widths = dict(enumerate(read or (), called.count))
    words = stack_words(op, [widths.get(i) or 8 * stack.word for i in beyond], stack)
    return dict(zip(beyond, words, strict=True))


def pass_reals(
    op: CallOp | CallIndOp, calls: Calls, called: Called, sides: tuple[list[Key], Reals],
    stack: Stacked | None,
) -> tuple[list[SSAValue], list[int]] | None:  # fmt: skip
    """The arguments a call passes, each floating-point one cut to its width, and which
    ones those are; None when it passes no such number."""
    integers, how = sides
    held = [(a.key, value) for a, value in zip(op.inputs or (), op.arguments, strict=True)]
    whole = [value for key, value in held if key in integers]
    real = [value for key, value in held if key in how.arguments]
    if not real:
        return None
    reals, count = reals_passed(op, calls, called, (whole, real), how)
    if not reals:
        return None
    given = in_registers(how, reals, count, (whole, real))
    if stack is not None:
        given |= past_registers(op, calls, called, whole, given, stack)
    kept = [(i, value) for i, value in given.items() if value is not None]
    values = [cut(value, reals[i], op) if i in reals else value for i, value in kept]
    return values, [place for place, (i, _) in enumerate(kept) if i in reals]


def pass_whole(
    op: CallOp | CallIndOp, calls: Calls, called: Called, integers: list[Key], stack: Stacked | None
) -> list[SSAValue]:
    """The arguments a call passes when all are whole numbers: those in registers, then
    those on the stack."""
    held = zip(op.inputs or (), op.arguments, strict=True)
    values = [value for attr, value in held if attr.key in integers]
    kept = values[: argument_count(calls, called, values)]
    if stack is not None and len(kept) == len(values):
        read = asked(calls, called, values, stack.word, stack.windows) or []
        if printf.REAL not in read:
            kept += stack_words(op, read[len(values) - called.count :], stack)
    return kept


def with_arguments(
    op: CallOp | CallIndOp, called: Called, kept: list[SSAValue], reals: list[int]
) -> Operation:
    """Put in the place of a call one that is passed only `kept`, those at the places
    `reals` as floating-point numbers, and that has its callee's name where one is known."""
    results = [result.type for result in op.results]
    made: Operation
    if called.name is not None:
        made = high.CallOp.build(
            operands=[kept],
            properties={"callee": StringAttr(called.name), **marked(reals)},
            attributes=dict(op.attributes),
            result_types=[results],
        )
    else:
        made = type(op).build(
            operands=[*([op.callee] if isinstance(op, CallIndOp) else []), kept],
            properties={k: v for k, v in op.properties.items() if k != "inputs"} | marked(reals),
            attributes=dict(op.attributes),
            result_types=[results],
        )
    block = op.parent
    assert block is not None
    block.insert_op_before(made, op)
    for old, new in zip(op.results, made.results, strict=True):
        old.replace_all_uses_with(new)
    block.erase_op(op)
    return made


def trim_calls(
    region: Region,
    calls: Calls,
    integers: list[Key],
    stack: Stacked | None = None,
    how: Reals = NO_REALS,
) -> dict[Operation, int]:
    """Cut each call down to what it passes and gives. Says where those of a known address
    go, by the call as it then is."""
    targets: dict[Operation, int] = {}
    for op in tuple(region.walk()):
        if not isinstance(op, CallOp | CallIndOp) or op.inputs is None:
            continue
        called = callee_of(calls, op)
        paired = len(op.results) > 2
        operation = arithmetic_of(called.name, size_of(op.results[0])) if paired else None
        if operation is not None:
            called = Called(called.name, EXACTLY, 4, 0)
        before = before_call(op)
        kept, reals = pass_reals(op, calls, called, (integers, how), stack) or (
            pass_whole(op, calls, called, integers, stack),
            [],
        )
        if operation is not None and len(kept) == 4:
            do_arithmetic(op, operation, kept)
            continue
        if called.way != EXACTLY:
            kept = without_leftovers(op, kept)
        made = with_arguments(op, called, kept, reals)
        if isinstance(op, CallOp):
            targets[made] = op.target.data
        if called.real_result and len(made.results) > 1:
            with_real_result(made, called.real_result)
        else:
            settle(made, called.gives, before)
    return targets


def registers_read(region: Region, registers: list[Key]) -> int:
    """How many of `registers`, in their order, there are up to the last one the function
    reads as its caller left it."""
    read = [op.varnode.key for op in region.walk() if isinstance(op, InputOp) and op.result.uses]
    held = (
        index + 1
        for index, (space, start, size) in enumerate(registers)
        for key in read
        if space == key[0] and start <= key[1] and key[1] + key[2] <= start + size
    )
    return max(held, default=0)


def own_signature(region: Region, integers: list[Key], result: Key | None) -> dict[str, Any]:
    """Count the parameters the function reads and see whether it hands a value back."""
    params = registers_read(region, integers)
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
            operands=[list(op.values[:1]) if returns else []],
            properties=dict(op.properties),
            attributes=dict(op.attributes),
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


def recover_prototypes(region: Region, context: FunctionContext) -> None:
    analysis = context.analysis
    integers, result = integer_registers(analysis.language, analysis.conventions.default)
    how = reals_of(analysis)
    targets = trim_calls(region, Calls(analysis.program), integers, stacked_of(analysis), how)
    second = second_register(analysis.language, analysis.conventions.default)
    told = join_returns(region, second, analysis.program.gives_pair(context.entry))
    # Registers only the untrimmed calls and returns read are not parameters.
    simplify(region)
    context.notes["pairs"] = find_pairs(region, targets)
    if context.notes["pairs"]:
        simplify(region)
    signature, context.notes["parameters"] = recover_signature(region, integers, result, how)
    context.notes["signature"] = signature | told
    if take_from_lanes(region, analysis.language.default_space.bigendian):
        simplify(region)


def recover_signature(
    region: Region, integers: list[Key], result: Key | None, how: Reals
) -> tuple[dict[str, Any], list[Key]]:
    """The function's own signature, and the register each parameter comes in. Its
    floating-point parameters come first, but where an argument's place decides its
    register."""
    width = result_width(region, result, how)
    if width:
        return_reals(region, width)
        simplify(region)
    signature = own_signature(region, integers, None if width else result)
    if width:
        signature |= {"returns_real": True, "return_size": width}
    found: dict[int, int] = {}
    if holds_reals(region, how):
        # What only the register a result is not in read is no parameter.
        simplify(region)
        found = real_parameters(region, how)
    find_real_results(region)
    if width or found:
        simplify(region)
    if not found:
        return signature, integers
    count = max(found) + 1
    if how.by_place:
        signature["params"] = max(count, signature["params"])
        keys = [(how.arguments if i in found else integers)[i] for i in range(len(integers))]
    else:
        # A register skipped among those read is a parameter nothing reads.
        found = {index: found.get(index, 8) for index in range(count)}
        signature["params"] += count
        keys = how.arguments[:count] + integers
    signature["reals"] = sorted(found)
    signature["param_sizes"] = {str(index): found[index] for index in sorted(found)}
    return signature, keys
