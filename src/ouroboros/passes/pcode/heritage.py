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

All of it is compiled. It is given the function written out as numbers and
gives it back as it then is, and the function is made anew from that, so no
object is made for what the steps only make to take away again. Where the
compiled lifting can take the function as well, that comes first, and no object
is made for the function as decoded at all.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from functools import partial
from typing import Any, Final, NamedTuple, TypedDict

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region

from ouroboros import _ouro
from ouroboros.abi import prototypes
from ouroboros.analysis.session import WINDOW, Analysis
from ouroboros.core import native
from ouroboros.core.bits import as_signed
from ouroboros.core.registry import register_pass, registry
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.frontends import Machine
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.passes.pcode.lift import Facts, module_of
from ouroboros.passes.pcode.prototype import Calls
from ouroboros.passes.pcode.rebuild import laid_out
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY
from ouroboros.sleigh.decoder import image_of
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import INT_ADD, OPCODE_NUMBERS

# A place as the compiled steps are told it: its space, by the space's place among the
# language's, its offset and its size.
Place = tuple[int, int, int]
# The number of all the steps. The numbers below it stop after one of them, for the tests.
EVERY_STEP = 13
# One more than the largest address the twin holds.
_WORDS: Final = 1 << 64
# Functions the compiler calls when its stack guard was overwritten.
GUARD_FAILURES = frozenset(
    {"__stack_chk_fail", "__stack_chk_fail_local", "__security_check_cookie"}
)
# What moves the stack pointer by a constant, and which way.
MOVES = {INT_ADD: 1, OPCODE_NUMBERS["INT_SUB"]: -1}


class Signature(TypedDict):
    """What a function is found to take and give."""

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
    # Which bytes of the registers a call of the function may leave changed, where that is
    # known: where each run of them starts and where it ends.
    overwrites: Sequence[tuple[int, int]] | None


class Answer(TypedDict):
    """A function as the compiled steps give it back, and what they found on the way, each
    once its step ran."""

    # Whether its last `simplify` left the function at rest.
    rested: bool
    # The function as the numbers `rebuild.build` takes, or held on the compiled side.
    function: Any
    signature: Signature | None
    # The functions it takes a result of two registers from.
    pairs: list[int]
    # Where each object in the stack frame starts and how many bytes it is.
    frame: list[tuple[int, int]] | None


class Told(NamedTuple):
    """What the compiled steps are told of the language and the convention."""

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


def told_of(analysis: Analysis) -> Told:
    """What the compiled steps are told of a program's language and convention."""
    language, conventions = analysis.language, analysis.conventions
    places = partial(places_of, language)
    names = tuple(space.name for space in language.spaces)
    prototype = conventions.default
    pointer = places([conventions.stack_pointer])
    if not pointer:
        raise ValueError("the processor has no stack pointer to find a stack frame by")
    windows = analysis.program.meta("os") == "windows"
    reals = places(prototype.float_arguments)
    # The upper half of a result that takes two registers. It is known by coming after both
    # kinds of result, so there is none where the convention has no register for one of them.
    second = places(
        [prototype.integer_result and prototype.float_result and prototype.second_result]
    )
    arguments = places(prototype.integer_arguments) + reals
    arguments += pointer if prototype.stack_arguments is not None else []
    arguments += [place for place in second if place not in arguments]
    return Told(
        names,
        language.register_space.bigendian,
        names.index("register") if "register" in names else None,
        names.index("unique") if "unique" in names else None,
        tuple(sorted(names).index(name) for name in names),
        arguments,
        places((prototype.integer_result, prototype.float_result)) + second,
        places(conventions.kept),
        pointer[0],
        prototype.extra_pop or 0,
        places(prototype.integer_arguments),
        next(iter(places([prototype.integer_result])), None),
        reals,
        windows and len(reals) == len(prototype.integer_arguments) == 4,
        None
        if prototype.stack_arguments is None
        else (prototype.stack_arguments, analysis.pointer_size, windows),
        sorted(GUARD_FAILURES),
        [(name, *arguments) for name, arguments in prototypes.WRITES.items()],
        language.default_space.bigendian,
        [(places([name])[0], held) for name, held in conventions.entered.items()],
    )


class Questions:
    """What the compiled steps ask of the program: all that `Calls` answers, how deep the
    stack frame of the function goes, and whether its callers take a result of two registers
    from it."""

    def __init__(self, calls: Calls, deep: Callable[[], int], paired: Callable[[], bool]) -> None:
        self._calls = calls
        self.depth = deep
        self.gives_pair = paired

    def __getattr__(self, name: str) -> Any:
        return getattr(self._calls, name)


def depth(analysis: Analysis, entry: int) -> int:
    """How far below where it was on entry a function first puts the stack pointer: what its
    first block takes from it."""
    program = analysis.program
    (stop,) = program.execute("SELECT max(stop) FROM blocks WHERE start = ?", (entry,)).fetchone()
    pointer = analysis.language.register(analysis.conventions.stack_pointer)
    return sum(
        MOVES[number] * as_signed(inputs[1].offset, 8 * inputs[1].size)
        for row in program.instructions(entry, stop or entry)
        for number, output, inputs in analysis.pcode(row.address)[1]
        if number in MOVES and output == inputs[0] == pointer and not inputs[1].space
    )


def questions_of(analysis: Analysis, entry: int) -> Questions:
    """What the compiled steps may ask for the function at `entry`."""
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


def _noted(context: FunctionContext, answer: Answer) -> None:
    """Note what the compiled steps found of the function they answered with."""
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
    """Have the compiled twin lift the function at `entry` and go on with the steps.

    None when the twin does not make it: the Python then lifts the function itself, and
    meets there whatever the twin stopped at. With `hold` the function is not given as
    the numbers `rebuild.build` takes: the twin holds it, for the pass after to go on from.
    """
    twin = native.twin("lift")
    if twin is None:
        return None
    # Only what the stock front end lifts is the twin's to lift.
    if type(registry.get("frontends", analysis.frontend)) is not Machine:
        return None
    language, program = analysis.language, analysis.program
    told = told_of(analysis)
    image = image_of(language)
    context = analysis.contexts.everywhere()
    if image is None or context is None:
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
    answer = twin.lift(decoding, told, facts, calls, entry, blocks, upto, hold)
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
        # The steps work on the function written out, so it is untouched until their answer
        # is made in its place.
        region, analysis = laid_out(module, context), context.analysis
        told, calls = told_of(analysis), questions_of(analysis, context.entry)
        written = flat.write(region, told.spaces)
        answer = _ouro.heritage(written.numbers, told, calls, context.entry, EVERY_STEP)
        rebuild.build(region, answer["function"], told.spaces)
        _noted(context, answer)
