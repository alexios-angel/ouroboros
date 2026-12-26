"""Writes a value where it is read: a variable set, then read once by the next statement, goes
away, and two arms that each only set one variable become one `?:`.
After rev.ng's Clift transforms, read for their ideas; none of their code is here.
"""

from __future__ import annotations

from collections.abc import Set
from typing import cast

from xdsl.dialects.builtin import IntAttr, ModuleOp, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import effects, movable, own, settled, worked_out_first
from ouroboros.passes.clike.expressions import (
    before_cast,
    bits,
    drop,
    negated,
    number,
    same,
    truth,
    variable,
)
from ouroboros.passes.clike.operators import dereferenced
from ouroboros.passes.clike.statements import assignment, statement_blocks, sunk, work_of
from ouroboros.passes.context import FunctionContext


def cut(value: SSAValue, read: clike.ReadOp) -> bool:
    """Whether what a variable is read for is to set a place that takes no more bits than the
    variable has, and so takes the same ones of the whole number `value` it was given."""
    use = read.result.get_unique_use()
    assign = None if use is None else use.operation
    if not isinstance(assign, clike.AssignOp) or assign.op.data:
        return False
    return bits(value) > 0 and 1 < bits(assign.place) <= bits(read.result)


def written_at(ops: list[Operation], value: SSAValue, read: clike.ReadOp) -> None:
    """Work out `value`, which `ops` do, where an expression has `read`, and in its place."""
    block = read.parent_block()
    assert block is not None
    for op in ops:
        op.detach()
        block.insert_op_before(op, read)
    if value.type != read.result.type and not cut(value, read):
        # The assignment changed the value's type; written in place, a cast does.
        cast = clike.CastOp(operands=[value], result_types=[read.result.type])
        block.insert_op_before(cast, read)
        value = cast.result
    read.result.replace_all_uses_with(value)
    drop(read.result)


def folded(before: Operation, statement: Operation) -> bool:
    """Write the value `before` sets where `statement` reads it, when nothing else reads
    the variable and the move changes nothing either does."""
    assign = assignment(before)
    region = worked_out_first(statement)
    if assign is None or region is None or not region.blocks:
        return False
    place = assign.place
    users = [use.operation for use in place.uses]
    read = next((op for op in users if op is not assign), None)
    if not isinstance(place.owner, clike.LocalOp) or not variable(place) or len(users) != 2:
        return False
    if not isinstance(read, clike.ReadOp) or read.parent_block() is not region.block:
        return False
    if not movable(assign, read, region):
        return False
    written_at(work_of(assign), assign.value, read)
    Rewriter.erase_op(before)
    Rewriter.erase_op(place.owner)
    return True


def low(value: SSAValue, wide: int) -> Operation:
    """What works out the lowest `wide` bits of a whole number, past the casts that keep
    those."""
    while (
        isinstance(made := value.owner, clike.CastOp)
        and min(bits(value), bits(made.operand)) >= wide
    ):
        value = made.operand
    return cast(Operation, value.owner)


def stepped_from(value: SSAValue, wide: int) -> tuple[clike.ReadOp, StringAttr] | None:
    """What `value` is one more or one less than, in its lowest `wide` bits, and which."""
    total = low(value, wide)
    if not isinstance(total, clike.BinaryOp) or total.op.data not in ("+", "-"):
        return None
    read = low(total.lhs, wide)
    return (read, total.op) if isinstance(read, clike.ReadOp) and number(total.rhs) == 1 else None


def stepped_past(before: Operation | None, statement: Operation) -> None:
    """`t = p; p = t + 1;` as `t = p++;`, and `t = p + 1; p = t;` as `t = ++p;`, where `p`
    is not a variable of the function's own: the steps of those tell what a loop counts."""
    first, second = assignment(before), assignment(statement)
    wide = 0 if second is None else bits(second.place)
    if first is None or second is None or not wide or bits(first.place) < wide:
        return
    read, again = low(first.value, wide), low(second.value, wide)
    post = stepped_from(second.value, wide)
    found = post or stepped_from(first.value, wide)
    if found is None or (post is None and bits(first.place) > wide):
        return
    read, again = (read, found[0]) if post else (found[0], again)
    if not isinstance(read, clike.ReadOp) or own(read.place) or not same(read.place, second.place):
        return
    if not isinstance(again, clike.ReadOp) or again.place is not first.place:
        return
    step = clike.StepOp(
        operands=[read.place],
        properties={"op": found[1], "post": IntAttr(int(post is not None))},
        result_types=[read.result.type],
    )
    if post:
        Rewriter.replace_op(read, step)
    else:
        put(first, step)
    Rewriter.erase_op(statement)


def put(assign: clike.AssignOp, step: clike.StepOp) -> None:
    """Have a statement set its place to what `step` gives, as a number of its own type."""
    old, block = assign.value, assign.parent_block()
    assert block is not None
    made: Operation = step
    block.insert_op_before(made, assign)
    if old.type != step.result.type:
        made = clike.CastOp(operands=[step.result], result_types=[old.type])
        block.insert_op_before(made, assign)
    # What works out the place stays with the step.
    assign.set_operands([assign.place, made.results[0]])
    drop(old)


def fold(block: Block) -> None:
    """Fold each statement into the next where `folded` allows, first to last."""
    statement = block.first_op
    while statement is not None:
        before = statement.prev_op
        if before is None or not folded(before, statement):
            statement = statement.next_op


def truthful(value: SSAValue) -> bool:
    """Whether a value is a truth, or a choice of one and 0 or 1, which `logical` makes one."""
    select = before_cast(value).owner
    if not isinstance(select, clike.SelectOp):
        return truth(value) is not None
    arms = select.operands[1:]
    return any(number(arm) in (0, 1) for arm in arms) and any(map(truthful, arms))


def called(assign: clike.AssignOp | None) -> clike.CallOp | None:
    """The call whose value, or that value cast, is all an assignment sets its place to."""
    made = None if assign is None else before_cast(assign.value).owner
    return made if isinstance(made, clike.CallOp) else None


def chosen(branch: clike.IfOp, short: bool) -> None:
    """`if (t) { x = a; } else { x = b; }` as `x = t ? a : b;`, and as `x = t;` or
    `x = !t;` where `a` and `b` are 1 and 0, when working out neither has an effect but that
    of a call it is, or took a statement of its own (`short`)."""
    first = assignment(clike.lone(branch.then.block))
    second = assignment(clike.lone(branch.otherwise.block))
    if first is None or second is None or first.place is not second.place:
        return
    work = [*work_of(first), *work_of(second)]
    if not variable(first.place):
        return
    # With a truth beside 0 or 1 it comes to be a `&&` or a `||`, where a reader looks for what
    # is done only sometimes.
    sides = {number(each.value): truthful(each.value) for each in (first, second)}
    # A call that is all of a side is seen at once in a `?:`, as one deeper in it is not.
    if not (sides.keys() & {0, 1} and any(sides.values())) and (
        not short
        or effects([op for op in work if op not in map(called, (first, second))])
        or any(isinstance(op, clike.SelectOp) for op in work)
    ):
        return
    test = clike.expression_of(branch.cond)
    yielded = branch.cond.block.last_op
    assert test is not None and yielded is not None
    for op in work:
        op.detach()
        branch.cond.block.insert_op_before(op, yielded)
    made = choice(test, first.value, second.value, first.place, yielded)
    branch.cond.block.insert_op_before(made, yielded)
    yielded.set_operands([made.result])
    statement = clike.ExprOp(regions=[Region()])
    branch.cond.move_blocks(statement.value)
    Rewriter.replace_op(branch, statement)
    for side in (first.value, second.value, test):
        drop(side)


def arms_chosen(branch: clike.IfOp) -> None:
    """Make each arm as few statements as it can be, then `chosen`."""
    arms = branch.then.block, branch.otherwise.block
    short = all(clike.lone(arm) is not None for arm in arms)
    for arm in arms:
        fold(arm)
    # What a call gives is put in a variable first, wherever it goes then.
    chosen(branch, short or any(called(assignment(clike.lone(arm))) for arm in arms))


def choice(
    test: SSAValue, then: SSAValue, otherwise: SSAValue, place: SSAValue, before: Operation
) -> clike.AssignOp:
    """`place = test ? then : otherwise`, the choice made right `before` an operation;
    as `place = test` or `place = !test` where the two are 1 and 0 and `test` a truth."""
    numbers = (number(then), number(otherwise))
    kind = clike.held(place)
    if test.type == clike.BOOL and numbers in ((1, 0), (0, 1)):
        value = test if numbers == (1, 0) else negated(test, truth=False)
    else:
        select = clike.SelectOp(operands=[test, then, otherwise], result_types=[kind])
        block = before.parent_block()
        assert block is not None
        block.insert_op_before(select, before)
        value = select.result
    properties = {"op": StringAttr("")}
    return clike.AssignOp(operands=[place, value], properties=properties, result_types=[kind])


def tidied(module: Operation, made: Set[Block | None]) -> None:
    """The blocks an abstraction was written in, `made`, with a value read once written where
    it is read, since the work an abstraction takes the place of may have read it more than
    once, and a read through a pointer with a number added to it written as an index."""
    for block in statement_blocks(module):
        if block not in made:
            continue
        fold(block)
        for op in [op for op in block.walk() if isinstance(op, clike.DerefOp)]:
            dereferenced(op)


@register_pass
class Copies:
    """Writes a value where it is read, and two arms that set one variable as one `?:`.
    A loop's step goes last first, where nothing after it reads or sets its variable, so
    that what was worked out before the step is written where it is read after it."""

    name = "copies"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        for function in module.ops:
            if isinstance(function, clike.FuncOp):
                settled(function, context)
        # The innermost first, so that an arm made one assignment can be chosen in turn.
        for op in reversed(list(module.walk())):
            if isinstance(op, clike.IfOp):
                arms_chosen(op)
            elif isinstance(op, clike.WhileOp):
                sunk(op)
        for block in statement_blocks(module):
            for statement in list(block.ops)[1:]:
                stepped_past(statement.prev_op, statement)
            fold(block)
