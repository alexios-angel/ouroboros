"""Raises a function's blocks and branches to structured control flow.

Branches whose arms meet again become `scf.if` or `scf.index_switch`, and
cycles become `scf.while`. The work is done by the port of MLIR's
`transformCFGToSCF` in `cfg_to_scf`. A function it cannot lift, or one with a
computed jump nobody resolved, is left as blocks and branches, and the
emitter prints those with labels.
"""

from __future__ import annotations

from xdsl.dialects import func
from xdsl.dialects.builtin import ModuleOp

from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import AT, BranchIndOp, ReturnOp
from ouroboros.passes.cfg_to_scf import NotStructurable, lift
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.dominance import Dominance
from ouroboros.passes.loop_guards import recover_loop_guards
from ouroboros.passes.simplify_regions import simplify_regions
from ouroboros.passes.tidy_scf import tidy


@register_pass
class Structuring:
    name = "structuring"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        region = function.body
        simplify_regions([region])
        # Returns that differ only in where they came from are one way out.
        for op in region.walk():
            if isinstance(op, ReturnOp):
                op.attributes.pop(AT, None)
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
