"""Raises a function's blocks and branches to structured control flow.

Branches whose arms meet again become `scf.if` or `scf.index_switch`, and
cycles become `scf.while`. The work is done by the port of MLIR's
`transformCFGToSCF` in `cfg_to_scf`. A function it cannot lift, or one with a
computed jump nobody resolved, is left as blocks and branches, and the
emitter prints those with labels.

Where the compiled twin is built it does all of this, and the Python does it
for a function the twin leaves.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import cache

from xdsl.dialects import arith, func, scf, ub
from xdsl.dialects.builtin import UNKNOWN_LOC, ModuleOp
from xdsl.ir import Operation
from xdsl.traits import SymbolOpInterface

from ouroboros.core import native
from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import AT, BranchIndOp, ReturnOp
from ouroboros.emulation.vm import evaluate
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.graph.cfg_to_scf import NotStructurable, lift
from ouroboros.passes.graph.dominance import Dominance
from ouroboros.passes.graph.loop_guards import recover_loop_guards
from ouroboros.passes.graph.simplify_regions import simplify_regions
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.passes.pcode.simplify import twin_repeats
from ouroboros.passes.pcode.tidy_scf import tidy

# How far the compiled twin takes a function: through the clean-ups the pass begins
# with, through the lifting, through the loops' guards, and through the clearing away
# that ends the pass. The pass asks for the last. The stops before it are for tests.
CLEANED, LIFTED, GUARDED, TIDIED = 0, 1, 2, 3
# What the steps after the lifting ask an operation whether it is. The twin knows each
# only as something it made itself, so a function that comes with one is the Python's.
_ASKED = (
    arith.ConstantOp,
    arith.TruncIOp,
    ub.PoisonOp,
    scf.IfOp,
    scf.IndexSwitchOp,
    scf.WhileOp,
    scf.YieldOp,
    scf.ConditionOp,
)


def drop_origins(ops: Iterable[Operation]) -> None:
    """Returns that differ only in where they came from are one way out."""
    for op in ops:
        if isinstance(op, ReturnOp):
            op.attributes.pop(AT, None)


@cache
def _told_by_its_facts(made: type[Operation]) -> bool:
    """Whether what `flat` writes of a class is all the steps after the lifting ask of it.

    They ask whether an operation is one of `_ASKED`. And they ask what an operation
    inside a region does, where a symbol is asked as any other operation is, though
    `flat` writes of every symbol that it is never dead.
    """
    return not issubclass(made, _ASKED) and not made.has_trait(SymbolOpInterface)


def _asked(function: func.FuncOp, until: int) -> tuple[flat.Written, list[int]] | None:
    """The function written out and what the compiled twin answers for it, taken as far
    as `until`. None where the twin is not asked or leaves the function to the Python.

    The twin works on the function written out as numbers, so the function is untouched.
    """
    twin = native.twin("structure")
    if twin is None or not twin_repeats(()):
        return None
    # The twin makes what the lifting makes for a function that gives nothing back and
    # has no place in a source.
    if function.function_type.outputs.data or getattr(function, "location") is not UNKNOWN_LOC:  # noqa: B009
        return None
    try:
        written = flat.write(function.body)
    except flat.NotWritten:
        return None
    if not all(map(_told_by_its_facts, set(map(type, written.ops)))):
        return None
    answer = twin.structure(
        written.numbers, until, evaluate, flat.extras_of(written), flat.exits_of(written)
    )
    # A reason in words says the twin left the function to the Python.
    return None if isinstance(answer, str) else (written, answer)


def structure_by_twin(function: func.FuncOp, until: int = TIDIED) -> bool:
    """Have the compiled twin do the pass. False when it does not.

    `until` is how far it is to go: a stop from the lifting on. The twin stops where
    `lift` would refuse the function or leave a branch in it, and wherever a later step
    would do what it does not repeat; the function is then untouched.
    """
    asked = _asked(function, until)
    if asked is None:
        return False
    written, answer = asked
    rebuild.put_nested(function.body, written, answer)
    # The twin makes no return of this kind, so those written are all there are.
    drop_origins(written.ops)
    return True


def cleaned_by_twin(function: func.FuncOp) -> bool:
    """Have the compiled twin do the clean-ups the pass begins with. False when it does not.

    For a function it leaves the rest of the pass to the Python, which goes on from there.
    """
    asked = _asked(function, CLEANED)
    if asked is None:
        return False
    written, answer = asked
    rebuild.put(function.body, written, answer)
    return True


@register_pass
class Structuring:
    name = "structuring"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        region = function.body
        if not structure_by_twin(function):
            if not cleaned_by_twin(function):
                simplify_regions([region])
            drop_origins(region.walk())
            if any(isinstance(op, BranchIndOp) for op in region.walk()):
                context.notes["structured"] = "a computed jump is not resolved"
                return
            try:
                lift(region, Dominance(), getattr(function, "location"))  # noqa: B009
            except NotStructurable as refused:
                context.notes["structured"] = str(refused)
                return
            recover_loop_guards(region)
            tidy(region)
        context.notes["structured"] = ""
