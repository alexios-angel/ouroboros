"""The abstractions of the `cs` dialect, found in a function raised to C.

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
where the C that did its work was, and nothing it rests on is guessed: a rewrite holds
for every input C gives a meaning to. A local array given its first values by stores
before anything else is done with it is declared with them: as text, as zeros, or as a
list of the values of its first elements.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.arrays import arrays_started
from ouroboros.passes.clike.bit_counts import (
    bit_found,
    bit_walked_to,
    bytes_counted,
    count,
    ones_counted,
)
from ouroboros.passes.clike.choices import OTHER, chosen, clamped, extreme_kept
from ouroboros.passes.clike.constant_tables import tables
from ouroboros.passes.clike.copies import fold
from ouroboros.passes.clike.counted import walks
from ouroboros.passes.clike.fills import filled, numbers_read
from ouroboros.passes.clike.function_tables import lists_named, table_call_cut, tables_typed
from ouroboros.passes.clike.operators import dereferenced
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


def tidied(block: Block) -> None:
    """A block an abstraction was written in, with a value read once written where it is
    read, and a read through a pointer with a number added to it written as an index."""
    fold(block)
    for op in [op for op in block.walk() if isinstance(op, clike.DerefOp)]:
        dereferenced(op)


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
    """Writes the abstractions of the `cs` dialect where C did their work: `min` and `max` (of
    a choice, or of a variable given a number only where it is the larger, or the smaller),
    `abs`, rotations, byte swaps, counts of bits, loops that count ones or find the highest
    or the lowest one, and `swap`, and a loop that walks an array by pointers or counts
    down as the `for` over an index it was (`counted.py`). Then, in each block it wrote
    one in, a value read once is written where it is read, as `copies` writes it, since
    the work an abstraction took the place of may have read it more than once, and a read
    through a pointer with a number added to it is an index, as `operators` writes it;
    and a rotation's count is read through to what it was masked or negated from. First, a
    local array given its first values by stores is declared with them, and a call through
    such an array of the program's functions is given only as many values as they take,
    and a table of numbers in data nothing writes that is read at indices the function
    bounds is declared as a constant array of what the program holds there. Last, such an
    array of functions that is only called through is typed as an array of pointers to the
    type they have, and a `min` of a `max` of numbers is a `clamp`."""

    name = "abstractions"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        # A function built by hand, with no program, is taken to be little-endian.
        bigendian = context is not None and context.analysis.language.bigendian
        program = None if context is None else context.analysis.program
        for op in module.ops:
            if isinstance(op, clike.FuncOp):
                arrays_started(op, bigendian)
                lists_named(op, context)
                tables(op, program, bigendian)
        calls = [op for op in module.walk() if isinstance(op, clike.CallOp)]
        cut = set() if program is None else {table_call_cut(op, program) for op in calls}
        rewritten(module, LOOPS)
        rewritten(module, RULES)
        for block in statement_blocks(module):
            swaps(block)
        fors = [loop for op in module.ops if isinstance(op, clike.FuncOp) for loop in walks(op)]
        made = cut | {
            written_in(op) for op in module.walk() if isinstance(op, cs.ApplyOp | cs.SwapOp)
        }
        made |= {loop.body.block for loop in fors}
        for op in module.ops:
            if isinstance(op, clike.FuncOp) and fors:
                numbers_read(op)
        made |= {filled(op) for op in list(module.walk()) if isinstance(op, clike.ForOp)}
        for block in statement_blocks(module):
            if block in made:
                tidied(block)
        for op in module.ops:
            if isinstance(op, clike.FuncOp) and program is not None:
                tables_typed(op, program)
        for op in list(module.walk()):
            if isinstance(op, cs.ApplyOp) and op.abstraction.data in TURNED:
                counted(op)
            elif isinstance(op, cs.ApplyOp) and op.abstraction.data in OTHER:
                clamped(op)
