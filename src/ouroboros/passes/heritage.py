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
only make to take away again.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from xdsl.dialects import cf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region
from xdsl.rewriter import Rewriter

from ouroboros.abi.profiles import Conventions
from ouroboros.core import native
from ouroboros.core.registry import register_pass
from ouroboros.dialects import high
from ouroboros.emulation.vm import evaluate
from ouroboros.passes import flat
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.frame import recover_frame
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
from ouroboros.sleigh.language import Language

# A place as the twin is told it: its space, by the space's place among the language's,
# its offset and its size.
Place = tuple[int, int, int]
# The twin's number for all its steps. The numbers below it stop after one of them, so
# that a test can hold each against the Python's.
EVERY_STEP = 6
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


@register_pass
class Heritage:
    name = "heritage"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        analysis = context.analysis
        region = body_of(module)
        if not _by_twin(region, analysis.language, analysis.conventions):
            into_ssa(region, analysis.language, analysis.conventions)
        # With constants folded, the calls and the stack frame can be read off.
        recover_prototypes(region, context)
        drop_stack_checks(region)
        simplify(region)
        recover_frame(region, context)
        if simplify(region):
            context.left_at_rest = frozenset((SIMPLIFY,))
