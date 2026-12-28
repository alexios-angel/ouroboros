"""Simplifies mixed boolean-arithmetic expressions.

An obfuscator hides `x + y` as `(x ^ y) + 2 * (x & y)`: arithmetic over
bitwise operations, true for every input and hard to read. The `mba` group
undoes such things. It is compiled: `mba.rs` of the crate `ouro-ir`.

Its one rule handles the whole linear family at once. A sum of bitwise
expressions of a few variables, each times a constant, is settled by its
values where every variable is all zeros or all ones. Those values give its
coefficients over the products `x`, `y`, `x & y`, ...; from them a short
expression with the same coefficients is built, and it replaces the original
when it is shorter.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp

from ouroboros.core.registry import register_pass
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode.known_bits import FOLDS, settle_held
from ouroboros.passes.pcode.known_bits import GROUP as KNOWN_BITS
from ouroboros.passes.pcode.simplify import GROUP as SIMPLIFY

GROUP = "mba"
# How many variables an expression may have where the options of the pass do not say how
# many `variables`, and the most they may say. The work doubles with each.
VARIABLES, MOST = 3, 4


@register_pass
class MixedBooleanArithmetic:
    name = "mba"
    # A function that is held is settled as it is.
    takes_held = True

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        asked = int(context.options.get(self.name, {}).get("variables", VARIABLES))
        groups = (SIMPLIFY, KNOWN_BITS, GROUP)
        if settle_held(module, context, groups, min(max(asked, 0), MOST)):
            context.left_at_rest = frozenset((*groups, FOLDS))
