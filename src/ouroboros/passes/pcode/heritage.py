"""Puts a function into SSA form.

Registers and temporaries stop being places that are read and written and
become values: each `pcode.write` names a new value, each `pcode.read` uses
the value that reaches it, and where two values meet the block takes an
argument. Reads and writes of part of a register are first rewritten in terms
of the whole of it, so that every place is one variable.

A call is given the registers the calling convention passes and returns, and
the registers it does not promise to keep are left holding nothing known.

With constants folded, each call is cut down to the arguments its callee
takes, the compiler's check of its stack guard is taken out, and the stack
frame is read off.

All of it has a compiled twin. It is given the function written out as numbers
and gives it back as it then is, and the function is made anew from that, so
no object is made for what the steps only make to take away again. Where the
twin can lift the function as well, it does that first, and no object is made
for the function as decoded at all.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import partial
from types import MappingProxyType
from typing import Any, Final, NamedTuple, TypedDict

from xdsl.dialects import cf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region
from xdsl.rewriter import Rewriter

from ouroboros.abi import prototypes
from ouroboros.abi.profiles import Conventions
from ouroboros.analysis.session import WINDOW, Analysis
from ouroboros.core import native
from ouroboros.core.registry import register_pass, registry
from ouroboros.dialects import high
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.frontends import Machine
from ouroboros.passes.graph.simplify_regions import erase_unreachable_blocks
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.passes.pcode.frame import depth, recover_frame
from ouroboros.passes.pcode.lift import Facts, module_of
from ouroboros.passes.pcode.prototype import Calls, recover_prototypes, stacked_of
from ouroboros.passes.pcode.reals import reals_of
from ouroboros.passes.pcode.rebuild import laid_out
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY
from ouroboros.passes.pcode.simplify import simplify, twin_repeats
from ouroboros.passes.pcode.ssa import (
    REGISTER,
    STACK,
    UNIQUE,
    Changes,
    Runs,
    call_effects,
    clobber,
    cover,
    entered,
    overwritten,
    promote,
    register_key,
    second_register,
    to_cf,
)
from ouroboros.sleigh.decoder import image_of
from ouroboros.sleigh.language import Language

# A place as the twin is told it: its space, by the space's place among the language's,
# its offset and its size.
Place = tuple[int, int, int]
# The twin's number for all its steps. The numbers below it stop after one of them, so
# that a test can hold each against the Python's.
EVERY_STEP = 13
# One more than the largest address the twin holds.
_WORDS: Final = 1 << 64
# Functions the compiler calls when its stack guard was overwritten.
GUARD_FAILURES = frozenset(
    {"__stack_chk_fail", "__stack_chk_fail_local", "__security_check_cookie"}
)


class Signature(TypedDict):
    """What the twin finds a function to take and give."""

    params: int
    returns: bool
    # How many bytes wide the floating-point number is that it gives, when it does.
    real_result: int | None
    # Which parameters are floating-point numbers, each with how many bytes wide it is.
    reals: list[tuple[int, int]]
    # What a signature is stored with for the second register of a result: `pair`, `keeps`.
    second: str | None
    # The register each parameter comes in.
    registers: list[Place]
    # Which registers a call of the function may leave changed, where that is known.
    overwrites: Runs | None


class Answer(TypedDict):
    """A function as the twin gives it back, and what it found on the way, each once its
    step ran."""

    # Whether its last `simplify` left the function at rest.
    rested: bool
    # The function as the numbers `rebuild.build` takes, or held by the twin.
    function: Any
    signature: Signature | None
    # The functions it takes a result of two registers from.
    pairs: list[int]
    # Where each object in the stack frame starts and how many bytes it is.
    frame: list[tuple[int, int]] | None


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


def into_ssa(
    region: Region,
    language: Language,
    conventions: Conventions,
    changes: Changes = MappingProxyType({}),
) -> None:
    """Make values of the registers and temporaries, and simplify what that leaves."""
    to_cf(region)
    pointer = register_key(language, conventions.stack_pointer)
    assert pointer is not None
    call_effects(region, language, conventions.default, pointer, changes)
    places = cover(
        region, lambda space: space in (REGISTER, UNIQUE), language.register_space.bigendian
    )
    clobber(region, language, conventions, places, changes)
    promote(region, places, entered(language, conventions))
    simplify(region)


class Told(NamedTuple):
    """What the compiled twin of `heritage` is told of the language and the convention."""

    # The names of the language's address spaces, in their order.
    spaces: tuple[str, ...]
    bigendian: bool
    # The spaces whose places are variables, where the language has them.
    register: int | None
    unique: int | None
    # Where each space's name stands among all of them put in order. Places are sorted
    # by the name of their space.
    ranks: tuple[int, ...]
    # The registers a call reads, those it sets, the second of a wide result last, and
    # those it keeps.
    arguments: list[Place]
    results: list[Place]
    unaffected: list[Place]
    # The stack pointer, and how far a callee moves it as it returns.
    pointer: Place
    extra_pop: int
    # The registers whole numbers and addresses are passed in, in their order, and the
    # one such a result comes back in.
    integers: list[Place]
    integer_result: Place | None
    # The registers floating-point numbers are passed in, and whether an argument's place
    # decides its register.
    reals: list[Place]
    by_place: bool
    # Where a call is passed what its registers do not hold: how far past the stack pointer
    # the first word is, how many bytes one has, and whether a `long` has 32 bits.
    stack: tuple[int, int, bool] | None
    # `GUARD_FAILURES`.
    guards: list[str]
    # `WRITES` of `abi/prototypes.py`: the name of each function and its two numbers.
    writes: list[tuple[str, int, int]]
    # Whether memory holds the highest byte of a number first.
    memory_bigendian: bool
    # The registers known to hold a number when a function starts, each with the number.
    entered: list[tuple[Place, int]]


def places_of(language: Language, registers: Iterable[str | None]) -> list[Place]:
    """The places of the registers of these names, but for those the language has none of."""
    found = [language.register(name) for name in registers if name]
    return [place for place in found if place is not None]


def told_of(analysis: Analysis) -> Told | None:
    """What the twin is told of a program's language and convention. None when it cannot hold
    it."""
    language, conventions = analysis.language, analysis.conventions
    places = partial(places_of, language)
    names = tuple(space.name for space in language.spaces)
    prototype, stacked = conventions.default, stacked_of(analysis)
    pointer = places([conventions.stack_pointer])
    second = places([prototype.second_result] if second_register(language, prototype) else [])
    arguments = places((*prototype.integer_arguments, *prototype.float_arguments))
    arguments += pointer if prototype.stack_arguments is not None else []
    arguments += [place for place in second if place not in arguments]
    told = Told(
        names,
        language.register_space.bigendian,
        names.index(REGISTER) if REGISTER in names else None,
        names.index(UNIQUE) if UNIQUE in names else None,
        tuple(sorted(names).index(name) for name in names),
        arguments,
        places((prototype.integer_result, prototype.float_result)) + second,
        places(conventions.kept),
        pointer[0] if pointer else (0, 0, 0),
        prototype.extra_pop or 0,
        # What `integer_registers` of `passes/pcode/prototype.py` finds, as places.
        places(prototype.integer_arguments),
        next(iter(places([prototype.integer_result])), None),
        places(prototype.float_arguments),
        reals_of(analysis).by_place,
        stacked and (stacked.first, stacked.word, stacked.windows),
        sorted(GUARD_FAILURES),
        [(name, *arguments) for name, arguments in prototypes.WRITES.items()],
        language.default_space.bigendian,
        [(places([name])[0], held) for name, held in conventions.entered.items()],
    )
    # With no stack pointer the Python has its say.
    return told if pointer and is_held(told) else None


def is_held(told: Told) -> bool:
    """Whether the twin has room for all that a language and its convention say."""
    # The registers of whole numbers are among the arguments and the results.
    places = (*told.arguments, *told.results, *told.unaffected, told.pointer)
    held = all(0 <= offset < 1 << 64 and 0 <= size < 1 << 32 for _, offset, size in places)
    # The Python knows a space by its name and the twin by its place, so two spaces of
    # one name are not for the twin.
    # ponytail: a language with a space named `stack`, as the Python calls the slots of a
    # frame, is left to the Python; none of Ghidra's has one.
    named = len(set(told.spaces)) == len(told.spaces) and STACK not in told.spaces
    return held and named and abs(told.extra_pop) < 1 << 63


class Questions:
    """What the twin asks of the program: all that `Calls` answers, how deep the stack frame
    of the function goes, and whether its callers take a result of two registers from it."""

    def __init__(self, calls: Calls, deep: Callable[[], int], paired: Callable[[], bool]) -> None:
        self._calls = calls
        self.depth = deep
        self.gives_pair = paired

    def __getattr__(self, name: str) -> Any:
        return getattr(self._calls, name)


def questions_of(analysis: Analysis, entry: int) -> Questions:
    """What the twin may ask for the function at `entry`."""
    program = analysis.program
    return Questions(
        Calls(program), partial(depth, analysis, entry), partial(program.gives_pair, entry)
    )


def signature_of(found: Signature) -> dict[str, Any]:
    """A signature as it is stored, which says nothing of what the function has not."""
    signature: dict[str, Any] = {"params": found["params"], "returns": found["returns"]}
    if found["real_result"]:
        signature |= {"returns_real": True, "return_size": found["real_result"]}
    if found["reals"]:
        signature["reals"] = [index for index, _ in found["reals"]]
        signature["param_sizes"] = {str(index): width for index, width in found["reals"]}
    if found["second"]:
        signature[found["second"]] = True
    if found["overwrites"] is not None:
        signature["overwrites"] = found["overwrites"]
    return signature


def _made(context: FunctionContext, region: Region, answer: Answer) -> None:
    """Make the function the twin answered with, and note what the twin found of it.

    It is what `Heritage.apply` leaves of a function and of its context.
    """
    spaces = [space.name for space in context.analysis.language.spaces]
    rebuild.build(region, answer["function"], spaces)
    _noted(context, answer)


def _noted(context: FunctionContext, answer: Answer) -> None:
    """Note what the twin found of the function it answered with, as `Heritage.apply` does."""
    spaces = context.analysis.language.spaces
    found = answer["signature"]
    assert found is not None and answer["frame"] is not None
    context.notes["pairs"] = answer["pairs"]
    context.notes["signature"] = signature_of(found)
    context.notes["parameters"] = [
        (spaces[space].name, offset, size) for space, offset, size in found["registers"]
    ]
    context.notes["frame"] = answer["frame"]
    if answer["rested"]:
        context.left_at_rest = frozenset((SIMPLIFY,))


def _by_twin(region: Region, context: FunctionContext) -> bool:
    """Have the compiled twin do what `Heritage.apply` does. False when it does not.

    The twin works on the function written out as numbers, so the function is untouched
    until the answer is made in its place.
    """
    twin = native.twin("heritage")
    if twin is None or not twin_repeats((SIMPLIFY,)):
        return False
    analysis = context.analysis
    told = told_of(analysis)
    if told is None:
        return False
    try:
        written = flat.write(region, told.spaces)
    except flat.NotWritten:
        return False
    calls = questions_of(analysis, context.entry)
    answer = twin.heritage(written.numbers, told, calls, context.entry, EVERY_STEP, evaluate)
    # A reason in words says the twin left the function to the Python.
    if isinstance(answer, str):
        return False
    _made(context, region, answer)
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


def lift_by_twin(
    analysis: Analysis, entry: int, upto: int = EVERY_STEP, hold: bool = False
) -> Answer | None:
    """Have the compiled twin lift the function at `entry` and do what `Heritage.apply` does.

    None when the twin does not make it: the Python then lifts the function itself, and
    meets there whatever the twin stopped at. With `hold` the function is not given as
    the numbers `rebuild.build` takes: the twin holds it, for the pass after to go on from.
    """
    twin = native.twin("lift")
    if twin is None or not twin_repeats((SIMPLIFY,)):
        return None
    # Only what the stock front end lifts is the twin's to lift.
    if type(registry.get("frontends", analysis.frontend)) is not Machine:
        return None
    language, program = analysis.language, analysis.program
    told = told_of(analysis)
    image = image_of(language)
    context = analysis.contexts.everywhere()
    if told is None or image is None or context is None:
        return None
    blocks = [
        (start, stop, program.read_run(start, stop, WINDOW)) for start, stop in program.spans(entry)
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
    )
    calls = questions_of(analysis, entry)
    facts = Facts(analysis)
    answer = twin.lift(decoding, told, facts, calls, entry, blocks, upto, evaluate, hold)
    # A reason in words says the twin left the function to the Python.
    return None if isinstance(answer, str) else answer


@register_pass
class Heritage:
    name = "heritage"
    # A function `begin` left with the compiled twins is not laid out for `apply`.
    takes_held = True

    def begin(self, context: FunctionContext) -> ModuleOp | None:
        """The function as this pass leaves it, where the compiled twin lifts it and does so.

        The pipeline asks this in place of lifting, of the pass it runs first. No object
        is then made for the function as decoded, nor for anything this pass only makes
        to take away again, and `apply` has nothing left to do. The function stays with
        the twin (`context.held`), for the passes after to go on from, and the module's
        body is empty until somebody lays it out.
        """
        analysis = context.analysis
        made = lift_by_twin(analysis, context.entry, hold=True)
        if made is None:
            return None
        context.held = made["function"]
        _noted(context, made)
        context.begun = True
        return module_of(analysis.program, context.entry, Region())

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        begun, context.begun = context.begun, False
        if begun:
            # What `begin` left at rest is news for the pass after this one.
            context.left_at_rest = context.found_at_rest
            return
        region = laid_out(module, context)
        analysis = context.analysis
        if _by_twin(region, context):
            return
        changes = overwritten(region, context.entry, Calls(analysis.program).overwrites)
        into_ssa(region, analysis.language, analysis.conventions, changes)
        # With constants folded, the calls and the stack frame can be read off.
        recover_prototypes(region, context)
        if (own := changes[context.entry]) is not None:
            context.notes["signature"]["overwrites"] = own
        drop_stack_checks(region)
        simplify(region)
        recover_frame(region, context, simplify)
        if simplify(region):
            context.left_at_rest = frozenset((SIMPLIFY,))
