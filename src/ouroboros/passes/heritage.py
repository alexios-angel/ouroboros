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

from xdsl.dialects import cf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Region
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import high
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.frame import recover_frame
from ouroboros.passes.prototype import recover_prototypes
from ouroboros.passes.simplify import GROUP as SIMPLIFY
from ouroboros.passes.simplify import simplify
from ouroboros.passes.simplify_regions import erase_unreachable_blocks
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

# Functions the compiler calls when its stack guard was overwritten.
GUARD_FAILURES = frozenset(
    {"__stack_chk_fail", "__stack_chk_fail_local", "__security_check_cookie"}
)


def drop_stack_checks(region: Region) -> None:
    """Take out the compiler's check of its stack guard: it is not the program's logic."""
    changed = False
    for block in tuple(region.blocks):
        last = block.last_op
        if not isinstance(last, cf.ConditionalBranchOp):
            continue
        ways = (
            (last.then_block, last.else_block, last.else_arguments),
            (last.else_block, last.then_block, last.then_arguments),
        )
        for failing, other, handed in ways:
            first = failing.first_op
            if isinstance(first, high.CallOp) and first.callee.data in GUARD_FAILURES:
                Rewriter.replace_op(last, cf.BranchOp(other, *handed))
                changed = True
                break
    if changed:
        erase_unreachable_blocks([region])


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
        drop_stack_checks(region)
        simplify(region)
        recover_frame(region, context)
        if simplify(region):
            context.left_at_rest = frozenset((SIMPLIFY,))
