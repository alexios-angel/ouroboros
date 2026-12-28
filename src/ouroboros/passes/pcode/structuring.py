"""Raises a function's blocks and branches to structured control flow.

Branches whose arms meet again become `scf.if` or `scf.index_switch`, and
cycles become `scf.while`. A function with a branch whose arms are not known,
such as a computed jump nobody resolved, is left as blocks and branches, and
the emitter prints those with labels. The work is done in `crates/ouro-ir`.
"""

from __future__ import annotations

from xdsl.dialects import func
from xdsl.dialects.builtin import ModuleOp

from ouroboros import _ouro
from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import AT, ReturnOp
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode import flat, rebuild


@register_pass
class Structuring:
    name = "structuring"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        written = flat.write(function.body)
        why, answer = _ouro.structure(written.numbers)
        rebuild.put(function.body, written, answer)
        # A return stands for all of its kind now, and has no address of its own.
        for op in written.ops:
            if isinstance(op, ReturnOp):
                op.attributes.pop(AT, None)
        context.notes["structured"] = why or ""
