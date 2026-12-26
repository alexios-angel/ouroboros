"""The abstractions of the `cs` dialect, found where a function did their work.

A choice between two numbers by their order is their `min` or `max`, a `min` of a `max`
of numbers is a `clamp`, and a choice between a number and its negation by its sign is
its `abs`; a variable given a number only where the number is the larger of the two, or
the smaller, is given their `max` or `min`; two shifts of one number, one each way, whose
counts add up to its width, are a rotation; and a value kept in a variable while one
place takes another's and then is given back is a `swap`. The counts of ones and of
leading zeros that p-code has and C has not are `popcount` and `clz`, and so are a sum of
the counts of the ones of each byte of a number, and a loop that takes the lowest one off
a number and counts it until none is left. A loop that walks the bits of a number to its
highest one, or to its lowest, as x86's `bsr` and `bsf` are lifted, is the number of that
bit, from the count of its leading zeros, or of its trailing zeros, `ctz`. Each is put
where what did its work was, and nothing it rests on is guessed: a rewrite holds for every
input that has a meaning in C.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Operation

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.bit_counts import (
    bit_found,
    bit_walked_to,
    bytes_counted,
    count,
    ones_counted,
)
from ouroboros.passes.clike.choices import OTHER, chosen, clamped, extreme_kept
from ouroboros.passes.clike.copies import tidied
from ouroboros.passes.clike.counted import numbers_read, walks
from ouroboros.passes.clike.rotations import (
    TURNED,
    byte_swap,
    counted,
    rotation,
)
from ouroboros.passes.clike.statements import (
    statement_blocks,
    written_in,
)
from ouroboros.passes.clike.swaps import swaps
from ouroboros.passes.context import FunctionContext


def operated(op: clike.BinaryOp) -> None:
    """The abstraction an operator may be the top of: a byte swap, a count of the ones of
    each byte of a number, or a rotation."""
    if byte_swap(op):
        return
    if op.op.data == "+":
        bytes_counted(op)
    else:
        rotation(op)


# What may write each kind of loop as an abstraction, and then each kind of expression and
# choice.
Rules = dict[type[Operation], Callable[[Any], object]]
LOOPS: Rules = {clike.WhileOp: ones_counted, clike.DoOp: bit_found, clike.ForOp: bit_walked_to}
RULES: Rules = {
    clike.SelectOp: chosen,
    clike.IfOp: extreme_kept,
    clike.IntrinsicOp: count,
    clike.BinaryOp: operated,
    clike.CastOp: byte_swap,
}


def rewritten(module: ModuleOp, rules: Rules) -> None:
    """Try the rule for each operation, but one that the rewrite of what it was in took
    away."""
    for op in list(module.walk()):
        if type(op) in rules and op.parent_block() is not None:
            rules[type(op)](op)


@register_pass
class Abstractions:
    """Writes the abstractions of the `cs` dialect where operators and loops did their work:
    `min` and `max` (of a choice, or of a variable given a number only where it is the larger,
    or the smaller), `abs`, rotations, byte swaps, counts of bits, loops that count ones or
    find the highest or the lowest one, and `swap`, and a loop that walks an array by pointers
    or counts down as the `for` over an index it was (`counted.py`). Last, a rotation's count
    is read through to what it was masked or negated from, and a `min` of a `max` of numbers
    is a `clamp`."""

    name = "abstractions"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        rewritten(module, LOOPS)
        rewritten(module, RULES)
        for block in statement_blocks(module):
            swaps(block)
        functions = [op for op in module.ops if isinstance(op, clike.FuncOp)]
        loops = [loop for function in functions for loop in walks(function)]
        for function in functions if loops else ():
            numbers_read(function)
        found = {written_in(op) for op in module.walk() if isinstance(op, cs.ApplyOp | cs.SwapOp)}
        tidied(module, found | {loop.body.block for loop in loops})
        for op in list(module.walk()):
            if isinstance(op, cs.ApplyOp) and op.abstraction.data in TURNED:
                counted(op)
            elif isinstance(op, cs.ApplyOp) and op.abstraction.data in OTHER:
                clamped(op)
