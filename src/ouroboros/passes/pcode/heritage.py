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

All of it is compiled, and so is the lifting that comes before it, which makes
the function from its instructions. `lifted` does both, and no object is made for
the function as decoded. A function that somebody else lifted is given to the steps
written out as numbers and is made anew from what they give back.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from functools import partial
from typing import Any, NamedTuple, TypedDict

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region

from ouroboros import _ouro
from ouroboros.analysis.session import WINDOW, Analysis
from ouroboros.core.bits import as_signed
from ouroboros.core.registry import register_pass
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.passes.pcode.lift import Facts, module_of
from ouroboros.passes.pcode.prototype import Calls
from ouroboros.passes.pcode.rebuild import laid_out
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY
from ouroboros.passes.pcode.told import told_of
from ouroboros.sleigh.decoder import image_of
from ouroboros.sleigh.types import INT_ADD, OPCODE_NUMBERS

# The number of all the steps. The numbers below it stop after one of them, for the tests.
EVERY_STEP = 13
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
    # The register each parameter comes in, or its place on the stack, which has no number
    # among the spaces.
    registers: list[tuple[int | None, int, int]]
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


def keys_of(
    places: Iterable[tuple[int | None, int, int]], spaces: Sequence[str]
) -> list[tuple[str, int, int]]:
    """Places as the passes after this one have them: each by the name of its space."""
    return [
        (flat.STACK if space is None else spaces[space], offset, size)
        for space, offset, size in places
    ]


def _noted(context: FunctionContext, answer: Answer) -> None:
    """Note what the compiled steps found of the function they answered with."""
    found = answer["signature"]
    assert found is not None and answer["frame"] is not None
    context.notes["pairs"] = answer["pairs"]
    context.notes["signature"] = signature_of(found)
    spaces = [space.name for space in context.analysis.language.spaces]
    context.notes["parameters"] = keys_of(found["registers"], spaces)
    context.notes["frame"] = answer["frame"]
    if answer["rested"]:
        context.left_at_rest = frozenset((SIMPLIFY,))


class Decoding(NamedTuple):
    """What the compiled lifting is told of the language and of how it is decoded."""

    # The language, as the compiled decoder reads it.
    image: Any
    # The context each address of the program is decoded in.
    contexts: _ouro.ContextDatabase
    # How many bytes a decoder is shown.
    window: int
    # The space memory is in, and how many spaces the language has.
    ram: int
    spaces: int
    pointer_size: int


def lifted(analysis: Analysis, entry: int, upto: int = EVERY_STEP, hold: bool = False) -> Answer:
    """Lift the function at `entry` and take it through the steps, up to the one of number
    `upto`. At 0 it is as it was decoded.

    With `hold` the function is not given as the numbers `rebuild.build` takes: it stays
    on the compiled side, for the pass after to go on from.
    """
    language, program, told = analysis.language, analysis.program, told_of(analysis)
    blocks = [
        (start, stop, program.read_run(start, stop, WINDOW)) for start, stop in program.spans(entry)
    ]
    ram, spaces = language.default_space.index, len(told.spaces)
    decoding = Decoding(
        image_of(language), analysis.contexts, WINDOW, ram, spaces, analysis.pointer_size
    )
    facts, calls = Facts(analysis), questions_of(analysis, entry)
    return _ouro.lift(decoding, told, facts, calls, entry, blocks, upto, hold)


def lift_function(analysis: Analysis, entry: int) -> ModuleOp:
    """The p-code of the function at `entry`, as decoded."""
    region = Region()
    spaces = [space.name for space in analysis.language.spaces]
    rebuild.build(region, lifted(analysis, entry, upto=0)["function"], spaces)
    return module_of(analysis.program, entry, region)


@register_pass
class Heritage:
    name = "heritage"
    # A function that `begin` left on the compiled side is not laid out for `apply`.
    takes_held = True

    def begin(self, context: FunctionContext) -> ModuleOp | None:
        """The function as this pass leaves it, where the stock front end would lift it.

        The pipeline asks this in place of lifting, of the pass it runs first. No object
        is then made for the function as decoded, nor for anything this pass only makes
        to take away again, and `apply` has nothing left to do. The function stays on the
        compiled side (`context.held`), for the passes after to go on from, and the module's
        body is empty until somebody lays it out.
        """
        analysis = context.analysis
        if analysis.frontend != "machine":
            return None
        made = lifted(analysis, context.entry, hold=True)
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
