"""Puts back arithmetic that was split over two registers.

A machine adds two numbers twice its word size in halves: the low halves
first, then the high halves plus the carry out of the low ones. Read half by
half that is three operations and a flag. The rules of the `double_prec`
group write the high half as what it is, the top of one wide addition or
subtraction, and join two halves of the same wide value back into it. A
product twice the word size comes in two halves as well.

The rules are compiled: `double_prec.rs` of the crate `ouro-ir`.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp

from ouroboros import _ouro
from ouroboros.core.registry import register_pass
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import flat
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY
from ouroboros.passes.pcode.simplify import simplify

GROUP = "double_prec"


@register_pass
class DoublePrecision:
    name = "double_prec"
    # A function that is held is asked and simplified as it is.
    takes_held = True

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        held = context.held
        if SIMPLIFY in context.found_at_rest:
            # The simplifying rules have nothing left to say. Where these have nothing
            # either, running them all once more would find the function as it is.
            asked = _ouro.Held(flat.write(body_of(module)).numbers) if held is None else held
            if not asked.fits((GROUP,)):
                return
        if held is None:
            simplify(body_of(module), (SIMPLIFY, GROUP))
        else:
            _, context.held = held.simplified((SIMPLIFY, GROUP))
