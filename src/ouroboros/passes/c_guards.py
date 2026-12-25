"""Arms that leave early, so that what the other arm holds stands less deep.

Where nothing is left to do after an `if` but to go on with a loop, or to leave it or the
function, the arm with little to do can say so: `if (t) { a; continue; } b;` holds `b` one
level less deep than `if (t) { a; } else { b; }`.
"""

from __future__ import annotations

from collections.abc import Set

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Operation, Region

from ouroboros.core.registry import register_pass
from ouroboros.dialects import c
from ouroboros.passes.c_flat import holding
from ouroboros.passes.c_idioms import LOOPS, taken, tree
from ouroboros.passes.c_variables import away, last_calls, swapped
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.cs_parts import depth, nests

# How many operations the value of a `return` may take for the `return` to be written twice.
SHORT = 4


def links(branch: c.IfOp) -> list[c.IfOp]:
    """An `if` and each `else if` after it."""
    found = [branch]
    while isinstance(after := c.lone(found[-1].otherwise.block), c.IfOp):
        found.append(after)
    return found


def goes_on(statement: Operation) -> Operation | None:
    """A jump to where control goes after a statement, where one can say that: the one that
    comes next, if it is short, and in the last place of a loop or of a function that gives
    nothing `continue` or `return`."""
    after = statement.next_op
    if after is not None:
        value = c.expression_of(after.value) if isinstance(after, c.ReturnOp) else None
        jump = isinstance(after, c.BreakOp | c.ContinueOp | c.ReturnOp)
        return after if jump and (value is None or len(list(tree(value))) <= SHORT) else None
    holder = statement.parent_op()
    if isinstance(holder, LOOPS):
        return c.ContinueOp()
    if isinstance(holder, c.FuncOp) and isinstance(holder.returns, c.VoidType):
        return c.ReturnOp(regions=[Region()])
    return goes_on(holder) if isinstance(holder, c.IfOp) else None


def guarded(branch: c.IfOp, ends: Set[Operation]) -> None:
    """`if (t) { a; } else { b; }` as `if (t) { a; continue; } b;`, or as `if (!t) { b;
    continue; } a;`, where what comes out of its arm holds something that then stands less
    deep. A row of `else if`s is taken apart whole."""
    jump, block = goes_on(branch), branch.parent_block()
    if jump is None or block is None:
        return
    row = links(branch)
    last = row[-1]
    arms = [last.otherwise.block, last.then.block]
    # Each `else if` that becomes an `if` costs as much as it stands deep.
    more = depth(block) * (len(row) - 1)

    saved = [holding(arm) - more for arm in arms]
    if max(saved) <= 0:
        return
    if saved[1] > saved[0]:
        swapped(last)
    after: Operation = branch
    for link in row:
        if not away(link.then.block.last_op, ends):
            link.then.block.add_op(jump.clone())
        rest = taken(link.otherwise.block)
        block.insert_ops_after(rest, after)
        after = rest[-1] if rest else after


@register_pass
class Guards:
    """Has an arm with little to do leave, where nothing is left to do after its `if`."""

    name = "c_guards"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        ends = set() if context is None else last_calls(module, context.analysis.program)
        for op in list(module.walk()):
            if isinstance(op, c.IfOp) and nests(op):
                guarded(op, ends)
