"""Puts a function into SSA form.

Registers and temporaries stop being places that are read and written and
become values: each `pcode.write` names a new value, each `pcode.read` uses
the value that reaches it, and where two values meet the block takes an
argument. Reads and writes of part of a register are first rewritten in terms
of the whole of it, so that every place is one variable.

A call is given the registers the calling convention passes and returns, and
the registers it does not promise to keep are left holding nothing known.

The steps up to the first `simplify` have a compiled twin. It is given the
function written out as numbers and gives it back as it then is, and the
function is made anew from that, so no object is made for what those steps
only make to take away again. Where the twin can lift the function as well,
it does that first, and no object is made for the function as decoded at all.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final, NamedTuple

from xdsl.dialects import cf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region
from xdsl.rewriter import Rewriter

from ouroboros.abi.profiles import Conventions
from ouroboros.analysis.session import WINDOW, Analysis
from ouroboros.core import native
from ouroboros.core.registry import register_pass, registry
from ouroboros.dialects import high
from ouroboros.dialects.pcode import COMPUTE
from ouroboros.emulation.vm import evaluate
from ouroboros.passes import flat
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.frame import recover_frame
from ouroboros.passes.frontends import Machine
from ouroboros.passes.lift import Facts, module_of, spans_of
from ouroboros.passes.prototype import recover_prototypes
from ouroboros.passes.simplify import GROUP as SIMPLIFY
from ouroboros.passes.simplify import simplify, twin_repeats
from ouroboros.passes.simplify_regions import erase_unreachable_blocks
from ouroboros.passes.ssa import (
    REGISTER,
    UNIQUE,
    call_effects,
    clobber,
    cover,
    promote,
    register_key,
    to_cf,
)
from ouroboros.sleigh.decoder import image_of
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import Varnode

# A place as the twin is told it: its space, by the space's place among the language's,
# its offset and its size.
Place = tuple[int, int, int]
# The twin's number for all its steps. The numbers below it stop after one of them, so
# that a test can hold each against the Python's.
EVERY_STEP = 6
# The p-code numbers the dialect has a computation for, as the twin is told them.
_COMPUTATIONS: Final = tuple(sorted(COMPUTE))
# One more than the largest address the twin holds.
_WORDS: Final = 1 << 64
# Functions the compiler calls when its stack guard was overwritten.
GUARD_FAILURES = frozenset(
    {"__stack_chk_fail", "__stack_chk_fail_local", "__security_check_cookie"}
)


def drop_stack_checks(region: Region) -> None:
    """Take out the compiler's check of its stack guard: it is not the program's logic."""
    changed = False
    for block in tuple(region.blocks):
        last = block.last_op
        if not isinstance(last, cf.ConditionalBranchOp):
            continue
        ways = (
            (last.then_block, last.else_block, last.else_arguments),
            (last.else_block, last.then_block, last.then_arguments),
        )
        for failing, other, handed in ways:
            first = failing.first_op
            if isinstance(first, high.CallOp) and first.callee.data in GUARD_FAILURES:
                Rewriter.replace_op(last, cf.BranchOp(other, *handed))
                changed = True
                break
    if changed:
        erase_unreachable_blocks([region])


def into_ssa(region: Region, language: Language, conventions: Conventions) -> None:
    """Make values of the registers and temporaries, and simplify what that leaves."""
    to_cf(region)
    pointer = register_key(language, conventions.stack_pointer)
    assert pointer is not None
    call_effects(region, language, conventions.default, pointer)
    places = cover(
        region, lambda space: space in (REGISTER, UNIQUE), language.register_space.bigendian
    )
    clobber(region, language, conventions.default, places)
    promote(region, places)
    simplify(region)


class Told(NamedTuple):
    """What the compiled twin of `into_ssa` is told of the language and the convention."""

    # The names of the language's address spaces, in their order.
    spaces: tuple[str, ...]
    bigendian: bool
    # The spaces whose places are variables, where the language has them.
    register: int | None
    unique: int | None
    # Where each space's name stands among all of them put in order. Places are sorted
    # by the name of their space.
    ranks: tuple[int, ...]
    # The registers a call reads, those it sets and those it keeps.
    arguments: list[Place]
    results: list[Place]
    unaffected: list[Place]
    # The stack pointer, and how far a callee moves it as it returns.
    pointer: Place
    extra_pop: int


def told_of(language: Language, conventions: Conventions) -> Told | None:
    """What the twin is told for a language and its convention. None when it cannot hold it."""
    names = tuple(space.name for space in language.spaces)
    prototype = conventions.default

    def places(registers: Iterable[str | None]) -> list[Place]:
        found = [language.register(name) for name in registers if name]
        return [place for place in found if place is not None]

    pointer = places([conventions.stack_pointer])
    extra_pop = prototype.extra_pop or 0
    told = Told(
        names,
        language.register_space.bigendian,
        names.index(REGISTER) if REGISTER in names else None,
        names.index(UNIQUE) if UNIQUE in names else None,
        tuple(sorted(names).index(name) for name in names),
        places((*prototype.integer_arguments, *prototype.float_arguments)),
        places((prototype.integer_result, prototype.float_result)),
        places(prototype.unaffected),
        pointer[0] if pointer else (0, 0, 0),
        extra_pop,
    )
    held = all(
        0 <= offset < 1 << 64 and 0 <= size < 1 << 32
        for _, offset, size in (*told.arguments, *told.results, *told.unaffected, told.pointer)
    )
    # The Python knows a space by its name and the twin by its place, so two spaces of
    # one name are not for the twin. With no stack pointer the Python has its say.
    if len(set(names)) != len(names) or not pointer or not held or abs(extra_pop) >= 1 << 63:
        return None
    return told


def _by_twin(region: Region, language: Language, conventions: Conventions) -> bool:
    """Have the compiled twin do what `into_ssa` does. False when it does not.

    The twin works on the function written out as numbers, so the function is untouched
    until the answer is made in its place.
    """
    twin = native.twin("heritage")
    if twin is None or not twin_repeats((SIMPLIFY,)):
        return False
    told = told_of(language, conventions)
    if told is None:
        return False
    try:
        written = flat.write(region, told.spaces)
    except flat.NotWritten:
        return False
    answer = twin.heritage(written.numbers, told, EVERY_STEP, evaluate)
    # A reason in words says the twin left the function to the Python.
    if isinstance(answer, str):
        return False
    flat.build(region, answer[1], told.spaces)
    return True


class Decoding(NamedTuple):
    """What the compiled twin of lifting is told of the language and of how it is decoded."""

    # The language, as the compiled decoder reads it.
    image: Any
    # The context every instruction of the program is decoded in.
    context: int
    # How many bytes a decoder is shown.
    window: int
    # The space memory is in, and how many spaces the language has.
    ram: int
    spaces: int
    pointer_size: int
    # The p-code numbers the dialect has a computation for.
    computations: tuple[int, ...]
    # The number the name of an instruction with no p-code is written as.
    unimplemented: int


class _Numbered:
    """`Facts` as the twin asks them: a name is the number `flat.py` writes it as."""

    __slots__ = ("_userop", "callee", "jumps", "no_return")

    def __init__(self, facts: Facts) -> None:
        self.callee = facts.callee
        self.no_return = facts.no_return
        self.jumps = facts.jumps
        self._userop = facts.userop

    def userop(
        self, address: int, index: int, has_output: bool
    ) -> int | tuple[int, list[Varnode], Varnode]:
        told = self._userop(address, index, has_output)
        if isinstance(told, str):
            return flat.text_number(told)
        label, taken, result = told
        return flat.text_number(label), taken, result


def lift_by_twin(
    analysis: Analysis, entry: int, upto: int = EVERY_STEP
) -> tuple[bool, list[int]] | None:
    """Have the compiled twin lift the function at `entry` and do what `into_ssa` does.

    Gives whether `simplify` left the function at rest, and the function as the numbers
    `flat.build` takes. None when the twin does not make it: the Python then lifts the
    function itself, and meets there whatever the twin stopped at.
    """
    twin = native.twin("lift")
    if twin is None or not twin_repeats((SIMPLIFY,)):
        return None
    # Only what the stock front end lifts is the twin's to lift.
    if type(registry.get("frontends", analysis.frontend)) is not Machine:
        return None
    language, program = analysis.language, analysis.program
    told = told_of(language, analysis.conventions)
    image = image_of(language)
    context = analysis.contexts.everywhere()
    if told is None or image is None or context is None:
        return None
    blocks = [
        (start, stop, program.read_run(start, stop, WINDOW))
        for start, stop in spans_of(program, entry)
    ]
    held = (
        0 <= entry < _WORDS
        and 0 <= context < _WORDS
        and 0 <= analysis.pointer_size < 1 << 32
        and all(data is not None for _, _, data in blocks)
    )
    if not held:
        return None
    decoding = Decoding(
        image,
        context,
        WINDOW,
        language.default_space.index,
        len(told.spaces),
        analysis.pointer_size,
        _COMPUTATIONS,
        flat.text_number("unimplemented"),
    )
    asked = _Numbered(Facts(analysis))
    answer = twin.lift(decoding, told, asked, entry, blocks, upto, evaluate)
    # A reason in words says the twin left the function to the Python.
    return None if isinstance(answer, str) else answer


@register_pass
class Heritage:
    name = "heritage"

    def begin(self, context: FunctionContext) -> ModuleOp | None:
        """The function in SSA form, where the compiled twin lifts it and makes it so.

        The pipeline asks this in place of lifting, of the pass it runs first. No object
        is then made for the function as decoded, and `apply` goes on from here.
        """
        analysis = context.analysis
        made = lift_by_twin(analysis, context.entry)
        if made is None:
            return None
        module = module_of(analysis.program, context.entry, Region())
        flat.build(body_of(module), made[1], [space.name for space in analysis.language.spaces])
        context.begun = True
        return module

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        analysis = context.analysis
        region = body_of(module)
        # A function `begin` made is in SSA form already.
        begun, context.begun = context.begun, False
        if not begun and not _by_twin(region, analysis.language, analysis.conventions):
            into_ssa(region, analysis.language, analysis.conventions)
        # With constants folded, the calls and the stack frame can be read off.
        recover_prototypes(region, context)
        drop_stack_checks(region)
        simplify(region)
        recover_frame(region, context)
        if simplify(region):
            context.left_at_rest = frozenset((SIMPLIFY,))
