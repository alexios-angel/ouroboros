"""Returns a value where it is set when a variable only carries it to a `return`, and writes no
`else` after an arm that goes elsewhere.
After rev.ng's Clift transforms (its terminal branches), read for their ideas; none of their
code is here.
"""

from __future__ import annotations

from collections.abc import Set

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import expression, variable
from ouroboros.passes.clike.statements import (
    assignment,
    away,
    closed,
    closing,
    endless,
    jumps,
    last_calls,
    onward,
    swapped,
    target,
)
from ouroboros.passes.context import FunctionContext


def settings(
    statement: Operation | None, place: SSAValue, ends: Set[Operation], loops: bool = False
) -> list[Operation] | None:
    """The assignments of `place` that each way through `statement` to its end does
    last, or None where a way gets there without one, or with `loops` false may do so out
    of a loop."""
    found = assignment(statement)
    if found is not None and found.place is place:
        assert statement is not None
        return [statement]
    if away(statement, ends):
        return []
    if isinstance(statement, clike.IfOp):
        arms = [statement.then.block, statement.otherwise.block]
    elif isinstance(statement, clike.SwitchOp) and closed(statement, ends):
        arms = [*(case.block for case in statement.cases), statement.default.block]
    elif loops and isinstance(statement, clike.WhileOp) and endless(statement):
        # It is left by `break` alone, and each has to come right after an assignment.
        set_last = [assignment(jump.prev_op) for jump in jumps(statement, clike.BreakOp)]
        if not all(assign is not None and assign.place is place for assign in set_last):
            return None
        return [
            jump.prev_op for jump in jumps(statement, clike.BreakOp) if jump.prev_op is not None
        ]
    else:
        return None
    each = [settings(closing(arm), place, ends, loops) for arm in arms]
    if any(arm is None for arm in each):
        return None
    return [setting for arm in each for setting in arm or ()]


def jumps_out(branch: clike.IfOp) -> bool:
    """Whether a jump goes out of `branch` to another statement, which may read what a
    variable held before."""
    within = list(branch.walk())
    labels = {op.label.data for op in within if isinstance(op, clike.LabelOp)}
    return any(
        (isinstance(op, clike.GotoOp) and op.label.data not in labels)
        or (isinstance(op, clike.BreakOp | clike.ContinueOp) and target(op) not in within)
        for op in within
    )


def set_in_arm(
    branch: Operation | None, place: SSAValue, ends: Set[Operation], loops: bool
) -> None:
    """`x = 7; if (t) { a; x = b; } return x;` as `if (t) { a; x = b; } else { x = 7; }
    return x;`, where nothing in `t` or `a`, or that a jump goes to from there, can tell what
    `x` holds: each way then sets what it returns."""
    if not isinstance(branch, clike.IfOp) or branch.prev_op is None:
        return
    before, arms = branch.prev_op, [branch.then.block, branch.otherwise.block]
    usual = assignment(before)
    if (
        usual is None
        or usual.place is not place
        or not isinstance(usual.value.owner, clike.ConstOp)
    ):
        return
    arms.sort(key=lambda arm: arm.first_op is not None)
    asked = not variable(place) or any(place in op.operands for op in branch.cond.walk())
    users = [op for op in branch.walk() if place in op.operands]
    if asked or arms[0].first_op or not settings(closing(arms[1]), place, ends, loops):
        return
    only_set = all(isinstance(op, clike.AssignOp) and not op.op.data for op in users)
    if only_set and not jumps_out(branch):
        before.detach()
        arms[0].add_op(before)


def to_return(statement: Operation, returns: Attribute) -> None:
    """`x = e;` as `return e;`, and without the `break` after it in a case."""
    assert isinstance(statement, clike.ExprOp)
    assign = expression(statement.value)
    yielded = statement.value.block.last_op
    assert isinstance(assign, clike.AssignOp) and yielded is not None
    value, kind = assign.value, clike.held(assign.place)
    if kind != returns:
        # `x` held the value as its own type, which the `return` then converts.
        cast = clike.CastOp(operands=[value], result_types=[kind])
        statement.value.block.insert_op_before(cast, yielded)
        value = cast.result
    yielded.set_operands([value])
    Rewriter.erase_op(assign)
    made = clike.ReturnOp(regions=[Region()])
    statement.value.move_blocks(made.value)
    if isinstance(statement.next_op, clike.BreakOp):
        Rewriter.erase_op(statement.next_op)
    Rewriter.replace_op(statement, made)


def returned(
    ret: clike.ReturnOp, returns: Attribute, ends: Set[Operation], loops: bool = True
) -> None:
    """`if (t) { x = a; } else { x = b; } return x;` as `if (t) { return a; } else {
    return b; }`, `x = a; return x;` as `return a;`, and `while (1) { ...; x = a; break; }
    return x;` as `while (1) { ...; return a; }`, where `x` has the function's type or both
    are whole numbers. Nothing runs between where each way sets `x` last and the
    `return`, so no other read of `x` can tell. A loop is looked into with `loops`, once a
    `break` is not what its test may yet be made of."""
    value = clike.expression_of(ret.value) if ret.value.blocks else None
    read = None if value is None else value.owner
    if not isinstance(read, clike.ReadOp):
        return
    place = read.place
    set_in_arm(ret.prev_op, place, ends, loops)
    found = settings(ret.prev_op, place, ends, loops)
    kinds = {clike.held(place), returns}
    if not found or (len(kinds) > 1 and not all(isinstance(kind, clike.IntType) for kind in kinds)):
        return
    for statement in found:
        to_return(statement, returns)
    Rewriter.erase_op(ret)
    if isinstance(place.owner, clike.LocalOp) and not place.uses:
        Rewriter.erase_op(place.owner)


def size(block: Block) -> int:
    return sum(1 for _ in block.walk())


def hoisted(branch: clike.IfOp, ends: Set[Operation]) -> None:
    """`if (t) { a; return; } else { b; }` as `if (t) { a; return; } b;`: an arm that
    goes elsewhere needs no `else` after it. The arms are turned round where only the
    second goes elsewhere, or both do and only the second never comes back, or else is
    the shorter."""
    then, otherwise = branch.then.block, branch.otherwise.block
    first, second = (away(block.last_op, ends) for block in (then, otherwise))
    if otherwise.first_op is None or not (first or second):
        return
    ranks = [(block.last_op not in ends, size(block)) for block in (then, otherwise)]
    if not first or (second and ranks[1] < ranks[0]):
        swapped(branch)
    rest = list(branch.otherwise.block.ops)
    for op in rest:
        op.detach()
    block = branch.parent_block()
    assert block is not None
    block.insert_ops_after(rest, branch)


@register_pass
class Returns:
    """Returns a value from each arm that sets it where a variable only carries it to a
    `return`, takes away the `else` after an arm that goes elsewhere, and the `return;`
    that ends a function. A call that never comes back is a statement, not a value
    returned, and no `return` follows it."""

    name = "returns"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if not onward(module):
            return  # a jump could reach a statement these move
        function = next(op for op in module.ops if isinstance(op, clike.FuncOp))
        ends = set() if context is None else last_calls(module, context.analysis.program)
        for op in list(module.walk()):
            if isinstance(op, clike.ReturnOp):
                returned(op, function.returns, ends, loops=False)
        # Inner first, so that an arm ending in an `if` whose arms both go elsewhere
        # ends in a statement that does by the time its own `if` is seen.
        for op in list(module.walk(region_first=True)):
            if isinstance(op, clike.IfOp):
                hoisted(op, ends)
        last = function.body.block.last_op
        if isinstance(last, clike.ReturnOp) and not last.value.blocks:
            Rewriter.erase_op(last)
