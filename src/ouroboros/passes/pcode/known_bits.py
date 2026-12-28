"""Works out which bits of a value are settled, and what follows from that.

Three things come of it. A test whose answer cannot vary, an opaque predicate,
becomes a constant, and the branch on it becomes a plain jump. A load from
memory the program cannot write becomes the number stored there. And a
computed jump whose target is read from such a table, behind a test that
bounds the index, becomes a switch.

All of it is compiled: the rules of the group in `known_bits.rs` of the crate
`ouro-ir`, and the rest in `folds.rs`. What is here says what the program holds.
"""

from __future__ import annotations

from collections.abc import Callable

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region

from ouroboros import _ouro
from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY

GROUP = "known_bits"
# The name, where a pass says what it left at rest, of the folding `settle` does
# besides running rules. No rule group has it.
FOLDS = "the folds of settle"

# Sections the system's loader fills in once and then protects from writing.
SETTLED = (".got", ".data.rel.ro")


def read_only(program: ProgramDB, address: int, size: int, bigendian: bool) -> int | None:
    """The number stored at `address`, if the program cannot change it."""
    segment = program.segment_at(address)
    if segment is None or address + size > segment.stop:
        return None
    if segment.writable:
        # A slot of such a section that is not an import holds what the file
        # says, or what the loader's relocation made of it.
        if segment.name not in SETTLED or size != program.meta("pointer_size"):
            return None
        if program.import_at(address) is not None:
            return None
    stored = program.read_int(address, size, bigendian=bigendian)
    if segment.writable and (not stored or program.segment_at(stored) is None):
        # Empty, or not an address: something fills it in when the program starts.
        return None
    return stored


def settle(
    region: Region, context: FunctionContext, groups: tuple[str, ...], variables: int = 0
) -> bool:
    """Fold everything that is settled, until nothing more is.

    True when the function came to rest: `simplify` did, and then no fold found
    anything. Run again on a function left like that, with the same groups or fewer,
    this would change nothing. `variables` is what the rule of the group `mba` goes by.
    """
    written = flat.write(region)
    answer = _ouro.settle(written.numbers, groups, _stored(context), variables)
    rebuild.put(region, written, answer)
    return bool(answer[1])


def settle_held(
    module: ModuleOp, context: FunctionContext, groups: tuple[str, ...], variables: int = 0
) -> bool:
    """`settle`, of a function that may still be held as the numbers it was compiled to.
    Then it stays so."""
    if context.held is None:
        return settle(body_of(module), context, groups, variables)
    rested, context.held = context.held.settled(groups, _stored(context), variables)
    return rested


def _stored(context: FunctionContext) -> Callable[[int, int], int | None]:
    """What the program of a function has at an address, where it cannot change it."""

    def stored(address: int, size: int) -> int | None:
        program, language = context.analysis.program, context.analysis.language
        return read_only(program, address, size, language.bigendian)

    return stored


@register_pass
class KnownBits:
    name = "known_bits"
    # A function that is held is settled as it is.
    takes_held = True

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if context.found_at_rest.issuperset((SIMPLIFY, GROUP, FOLDS)):
            # The pass before settled with these groups and more, and stopped because
            # nothing was left to do. Settling again would ask the same questions of
            # the same function and get the same answers.
            context.left_at_rest = context.found_at_rest
            return
        settle_held(module, context, (SIMPLIFY, GROUP))
