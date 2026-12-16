"""Raises a function's blocks and branches to structured control flow.

Branches whose arms meet again become `scf.if` or `scf.index_switch`, and
cycles become `scf.while`. The work is done by the port of MLIR's
`transformCFGToSCF` in `cfg_to_scf`. A function it cannot lift, or one with a
computed jump nobody resolved, is left as blocks and branches, and the
emitter prints those with labels.

Where the compiled twin is built it does the clean-ups and the lifting, and
the Python does them for a function the twin leaves.
"""

from __future__ import annotations

from xdsl.dialects import func
from xdsl.dialects.builtin import UNKNOWN_LOC, ModuleOp
from xdsl.ir import Region

from ouroboros.core import native
from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import AT, BranchIndOp, ReturnOp
from ouroboros.emulation.vm import evaluate
from ouroboros.passes import flat
from ouroboros.passes.cfg_to_scf import NotStructurable, lift
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.dominance import Dominance
from ouroboros.passes.loop_guards import recover_loop_guards
from ouroboros.passes.simplify import twin_repeats
from ouroboros.passes.simplify_regions import simplify_regions
from ouroboros.passes.tidy_scf import tidy

# How far the compiled twin takes a function: through the clean-ups the pass begins
# with, and on through the lifting.
CLEANED, LIFTED = 0, 1


def drop_origins(region: Region) -> None:
    """Returns that differ only in where they came from are one way out."""
    for op in region.walk():
        if isinstance(op, ReturnOp):
            op.attributes.pop(AT, None)


def lift_by_twin(function: func.FuncOp) -> bool:
    """Have the compiled twin clean the function's regions and lift them. False when it does not.

    The twin works on the function written out as numbers, so the function is untouched
    until an answer is put onto it. It stops where `lift` would refuse the function or
    leave a branch in it, and the Python then does all of the work.
    """
    twin = native.twin("structure")
    if twin is None or not twin_repeats(()):
        return False
    # The twin makes what the lifting makes for a function that gives nothing back and
    # has no place in a source.
    if function.function_type.outputs.data or getattr(function, "location") is not UNKNOWN_LOC:  # noqa: B009
        return False
    region = function.body
    try:
        written = flat.write(region)
    except flat.NotWritten:
        return False
    answer = twin.structure(
        written.numbers, LIFTED, evaluate, flat.extras_of(written), flat.exits_of(written)
    )
    if isinstance(answer, str):
        # A reason in words says the twin left the function to the Python.
        return False
    flat.put_nested(region, written, answer)
    drop_origins(region)
    return True


@register_pass
class Structuring:
    name = "structuring"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        region = function.body
        if not lift_by_twin(function):
            simplify_regions([region])
            drop_origins(region)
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
