"""Tidies computations: folds constants, drops what does nothing, and turns the
processor's flag arithmetic back into comparisons.

These are the rules every later pass relies on having been applied, so the
pass is run again after each of them. The rules and the clean-ups between them
are compiled: `rules.rs` and `cleanups.rs` of the crate `ouro-ir`.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region

from ouroboros import _ouro
from ouroboros.core.registry import register_pass
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode import flat, rebuild

GROUP = "simplify"
# The bit of what `simplify_and_look` answers that says the function came to rest.
RESTED = 1
# The numbers of the compiled steps that are all of `simplify`, and that with a look at
# what is left afterwards.
_WHOLE, _AND_LOOK = 0, 6


def simplify(region: Region, groups: tuple[str, ...] = (GROUP,)) -> bool:
    """Run the rule groups and the clean-ups until the function stops changing.

    True when the function came to rest: in the last round every rule of `groups` was
    asked of every computation and had nothing to say, and no clean-up touched
    anything. Run again on a function left like that, with the same groups or fewer,
    this would change nothing, so a caller that knows nothing changed since may leave
    the second run out.
    """
    return bool(run_step(region, _WHOLE, groups) & RESTED)


def simplify_and_look(region: Region, groups: tuple[str, ...], variables: int = 0) -> int:
    """`simplify`, and what it saw of the function as it left it.

    The bit `RESTED` of the answer is what `simplify` returns. Each of the other bits
    says that one fold of `known_bits.settle` would look the function over and find
    nothing; that module says which bit is whose. `variables` is what the rule of the
    group `mba` goes by.
    """
    return run_step(region, _AND_LOOK, groups, variables)


def run_step(region: Region, step: int, groups: tuple[str, ...], variables: int = 0) -> int:
    """Run the compiled step of that number on a function made of xDSL's objects."""
    written = flat.write(region)
    answer = _ouro.simplify(written.numbers, step, groups, variables)
    rebuild.put(region, written, answer)
    return answer[1]


@register_pass
class Simplify:
    name = "simplify"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        simplify(body_of(module))
