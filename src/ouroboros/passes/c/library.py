"""Calls a C library's headers make of the call a program wrote, written back as that call.

When a program is optimised, glibc's headers put one call in another's place:
`atoi(s)` is `(int)strtol(s, NULL, 10)`, and under `_FORTIFY_SOURCE`
`printf(format, ...)` is `__printf_chk(flag, format, ...)`, which checks what printf
does not. Each is written back only where the two do the same for every input.
"""

from __future__ import annotations

from collections.abc import Callable

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Use
from xdsl.rewriter import Rewriter

import ouroboros.abi.printf as printf
from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import drop, number
from ouroboros.passes.clike.pointers import INT
from ouroboros.passes.context import FunctionContext


def narrowed(use: Use) -> bool:
    """`use` reads no more of a number than its low 32 bits, and at least 8 of them: a
    cast to such a number, a cast to a wider one read so in turn, or a plain assignment
    to a place that holds one. A truth is not such a number, since `(bool)x` asks whether
    the whole of `x` is 0."""
    user = use.operation
    if isinstance(user, clike.CastOp):
        kind = user.result.type
    elif isinstance(user, clike.AssignOp) and not user.op.data:
        kind = clike.held(user.place)
    else:
        return False
    kind = clike.bare(kind)
    if isinstance(user, clike.CastOp) and isinstance(kind, clike.IntType) and kind.bits.data > 32:
        return all(narrowed(further) for further in user.result.uses)
    return isinstance(kind, clike.IntType) and 8 <= kind.bits.data <= 32


def atoi(call: clike.CallOp) -> None:
    """`strtol(s, 0, 10)` read as a number of 32 bits is `atoi(s)`, which glibc makes
    `(int)strtol(s, NULL, 10)`: the same value, and `errno` set the same way."""
    if len(call.arguments) != 3 or not all(narrowed(use) for use in call.result.uses):
        return
    text, end, base = call.arguments
    if number(end) != 0 or number(base) != 10:
        return
    call.properties["callee"] = StringAttr("atoi")
    call.set_operands([text])
    Rewriter.replace_value_with_new_type(call.result, INT)
    drop(end)
    drop(base)


def checked_printf(call: clike.CallOp) -> None:
    """`__printf_chk(flag, format, ...)` is `printf(format, ...)` where it checks
    nothing in `format`, a string the program holds."""
    if len(call.arguments) < 2 or number(call.arguments[0]) is None:
        return
    template = call.arguments[1].owner
    if isinstance(template, clike.StringOp) and printf.unchecked(template.text.data):
        flag = call.arguments[0]
        call.properties["callee"] = StringAttr("printf")
        call.set_operands(call.operands[1:])
        drop(flag)


def square_root(call: clike.CallOp) -> None:
    """`sqrt(x)`, which a compiler calls beside the processor's own square root for `errno`
    alone, where `x < 0`: both are written `sqrt(x)`, so both are the same operation here."""
    kinds = [value.type for value in (*call.arguments, call.result)]
    wide = {"sqrt": 64, "sqrtf": 32}[call.callee.data if call.callee else ""]
    if kinds == [clike.FloatType(IntAttr(wide))] * 2:
        name = {"callee": StringAttr("FLOAT_SQRT")}
        made = clike.IntrinsicOp(operands=[call.arguments], properties=name, result_types=kinds[1:])
        Rewriter.replace_op(call, made)


WRITTEN_BACK: dict[str, Callable[[clike.CallOp], None]] = {
    "strtol": atoi,
    "__printf_chk": checked_printf,
    "sqrt": square_root,
    "sqrtf": square_root,
}


@register_pass
class Library:
    """Writes back the calls glibc's headers make of others: `atoi(s)` where a program
    reads `strtol(s, 0, 10)` as an `int`, and `printf` where the checked printf of
    `_FORTIFY_SOURCE` checks nothing. It runs after `outline`, which holds runs of
    statements to the calls the binary makes by the names it gives them, and after
    `narrow`, which gives a variable the width its reads take of it."""

    name = "c_library"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        program = None if context is None else context.analysis.program
        for call in [op for op in module.walk() if isinstance(op, clike.CallOp)]:
            name = call.callee.data if call.callee else ""
            rewrite = WRITTEN_BACK.get(name)
            found = program.function_named(name) if program and rewrite else None
            # A function of the program's own may do anything by that name.
            if rewrite is not None and (found is None or found.thunk is not None):
                rewrite(call)
