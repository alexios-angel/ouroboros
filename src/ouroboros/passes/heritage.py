"""Puts a function into SSA form.

Registers and temporaries stop being places that are read and written and
become values: each `pcode.write` names a new value, each `pcode.read` uses
the value that reaches it, and where two values meet the block takes an
argument. Reads and writes of part of a register are first rewritten in terms
of the whole of it, so that every place is one variable.

A call is given the registers the calling convention passes and returns, and
the registers it does not promise to keep are left holding nothing known.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp

from ouroboros.core.registry import register_pass
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.frame import recover_frame
from ouroboros.passes.prototype import recover_prototypes
from ouroboros.passes.simplify import simplify
from ouroboros.passes.ssa import (
    REGISTER,
    UNIQUE,
    call_effects,
    clobber,
    cover,
    promote,
    register_key,
    to_cf,
)


@register_pass
class Heritage:
    name = "heritage"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        analysis = context.analysis
        language = analysis.language
        conventions = analysis.conventions
        region = body_of(module)
        to_cf(region)
        pointer = register_key(language, conventions.stack_pointer)
        assert pointer is not None
        call_effects(region, language, conventions.default, pointer)
        places = cover(
            region, lambda space: space in (REGISTER, UNIQUE), language.register_space.bigendian
        )
        clobber(region, language, conventions.default, places)
        promote(region, places)
        simplify(region)
        # With constants folded, the calls and the stack frame can be read off.
        recover_prototypes(region, context)
        simplify(region)
        recover_frame(region, context)
        simplify(region)
