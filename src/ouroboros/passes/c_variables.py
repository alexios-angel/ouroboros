"""Passes over the `c` dialect that leave a function the variables a person would write:
a variable set, then read once by the next statement, is written where it is read; two
arms that each only set one variable become one `?:`; and each variable is declared in
the innermost block that uses it, where it is first set. After rev.ng's Clift
transforms (its variable scopes and hoisted initializers), read for their ideas; none
of their code is here.
"""

from __future__ import annotations

from collections.abc import Iterable

from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import c
from ouroboros.passes.c_idioms import LOOPS, drop, expression, negated, number
from ouroboros.passes.context import FunctionContext

# What does something when an expression is worked out.
_EFFECTS = (c.CallOp, c.AssignOp, c.StepOp)


def variable(place: SSAValue) -> bool:
    """Whether a place is a variable whose address is never taken, so that only the
    function's own statements read and write it."""
    return (
        isinstance(place.owner, c.LocalOp | c.ParamOp)
        and not isinstance(c.held(place), c.ArrayType)
        and not any(isinstance(use.operation, c.AddrOp) for use in place.uses)
    )


def assignment(statement: Operation | None) -> c.AssignOp | None:
    """The assignment `x = e;` a statement is, if it is one."""
    if not isinstance(statement, c.ExprOp):
        return None
    found = expression(statement.value)
    return found if isinstance(found, c.AssignOp) and not found.op.data else None


def work_of(assign: c.AssignOp) -> list[Operation]:
    """What works out the value an assignment of a variable sets."""
    block = assign.parent_block()
    assert block is not None
    return [op for op in block.ops if op is not assign and not isinstance(op, c.YieldOp)]


def effects(ops: Iterable[Operation]) -> bool:
    return any(isinstance(op, _EFFECTS) for op in ops)


def memory(ops: Iterable[Operation]) -> bool:
    """Whether any of `ops` reads what a call could change."""
    return any(isinstance(op, c.ReadOp) and not variable(op.place) for op in ops)


def worked_out_first(statement: Operation) -> Region | None:
    """The region a statement works out once, before it does anything else."""
    if isinstance(statement, c.ExprOp | c.ReturnOp | c.GotoOp | c.SwitchOp):
        return statement.value
    return statement.cond if isinstance(statement, c.IfOp) else None


def path(read: c.ReadOp) -> tuple[set[Operation], bool]:
    """The operations from `read` up to what its region yields, and whether `read` is
    worked out on some ways through them only (a side of `&&`, `||` or `?:`)."""
    found: set[Operation] = set()
    sometimes = False
    value = read.result
    while True:
        use = value.get_unique_use()
        assert use is not None
        user = use.operation
        if isinstance(user, c.YieldOp):
            return found, sometimes
        sometimes = sometimes or (
            isinstance(user, c.BinaryOp) and user.op.data in ("&&", "||") and use.index == 1
        )
        sometimes = sometimes or (isinstance(user, c.SelectOp) and use.index > 0)
        found.add(user)
        value = user.results[0]


def movable(assign: c.AssignOp, read: c.ReadOp, region: Region) -> bool:
    """Whether the value `assign` sets can be worked out where `read` reads it: moved,
    nothing it does or reads may change places with what the statement does."""
    work = work_of(assign)
    on_path, sometimes = path(read)
    rest = [
        op
        for op in region.block.ops
        if op is not read and op not in on_path and not isinstance(op, c.YieldOp)
    ]
    if effects(work) and (sometimes or effects(rest) or memory(rest)):
        return False
    return not (memory(work) and effects(rest))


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
    if not isinstance(place.owner, c.LocalOp) or not variable(place) or len(users) != 2:
        return False
    if not isinstance(read, c.ReadOp) or read.parent_block() is not region.block:
        return False
    if not movable(assign, read, region):
        return False
    for op in work_of(assign):
        op.detach()
        region.block.insert_op_before(op, read)
    value = assign.value
    if value.type != read.result.type:
        # The assignment changed the value's type; written in place, a cast does.
        cast = c.CastOp(operands=[value], result_types=[read.result.type])
        region.block.insert_op_before(cast, read)
        value = cast.result
    read.result.replace_all_uses_with(value)
    Rewriter.erase_op(read)
    Rewriter.erase_op(before)
    Rewriter.erase_op(place.owner)
    return True


def fold(block: Block) -> None:
    """Fold each statement into the next where `folded` allows, first to last."""
    statement = block.first_op
    while statement is not None:
        before = statement.prev_op
        if before is None or not folded(before, statement):
            statement = statement.next_op


def chosen(branch: c.IfOp) -> None:
    """`if (t) { x = a; } else { x = b; }` as `x = t ? a : b;`, and as `x = t;` or
    `x = !t;` where `a` and `b` are 1 and 0, when working out neither has an effect."""
    first = assignment(c.lone(branch.then.block))
    second = assignment(c.lone(branch.otherwise.block))
    if first is None or second is None or first.place is not second.place:
        return
    work = [*work_of(first), *work_of(second)]
    if not variable(first.place) or effects(work) or any(isinstance(op, c.SelectOp) for op in work):
        return
    test = c.expression_of(branch.cond)
    yielded = branch.cond.block.last_op
    assert test is not None and yielded is not None
    for op in work:
        op.detach()
        branch.cond.block.insert_op_before(op, yielded)
    made = choice(test, first.value, second.value, first.place, yielded)
    branch.cond.block.insert_op_before(made, yielded)
    yielded.set_operands([made.result])
    statement = c.ExprOp(regions=[Region()])
    branch.cond.move_blocks(statement.value)
    Rewriter.replace_op(branch, statement)
    for side in (first.value, second.value, test):
        drop(side)


def choice(
    test: SSAValue, then: SSAValue, otherwise: SSAValue, place: SSAValue, before: Operation
) -> c.AssignOp:
    """`place = test ? then : otherwise`, the choice made right `before` an operation;
    as `place = test` or `place = !test` where the two are 1 and 0 and `test` a truth."""
    numbers = (number(then), number(otherwise))
    kind = c.held(place)
    if test.type == c.BOOL and numbers in ((1, 0), (0, 1)):
        value = test if numbers == (1, 0) else negated(test, truth=False)
    else:
        select = c.SelectOp(operands=[test, then, otherwise], result_types=[kind])
        block = before.parent_block()
        assert block is not None
        block.insert_op_before(select, before)
        value = select.result
    properties = {"op": StringAttr("")}
    return c.AssignOp(operands=[place, value], properties=properties, result_types=[kind])


def holds_statements(block: Block) -> bool:
    holder = block.parent_op()
    region = block.parent_region()
    if isinstance(holder, c.FuncOp):
        return True
    if isinstance(holder, c.IfOp):
        return region is not holder.cond
    if isinstance(holder, LOOPS):
        return region is holder.body
    return isinstance(holder, c.SwitchOp) and region is not holder.value


def statement_blocks(module: ModuleOp) -> list[Block]:
    return [
        block
        for op in module.walk()
        for region in op.regions
        for block in region.blocks
        if holds_statements(block)
    ]


@register_pass
class Copies:
    """Writes a value where it is read, and two arms that set one variable as one `?:`."""

    name = "c_copies"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        # The innermost first, so that an arm made one assignment can be chosen in turn.
        for op in reversed(list(module.walk())):
            if isinstance(op, c.IfOp):
                chosen(op)
        for block in statement_blocks(module):
            fold(block)


# Declarations


def scopes(op: Operation) -> list[Block]:
    """The blocks of statements that hold `op`, innermost first."""
    found = []
    block = op.parent_block()
    while block is not None:
        if holds_statements(block):
            found.append(block)
        holder = block.parent_op()
        block = None if holder is None else holder.parent_block()
    return found


def looped(block: Block) -> bool:
    """Whether a block of statements may be worked through more than once a call."""
    holder = block.parent_op()
    return holder is not None and (
        isinstance(holder, LOOPS) or any(isinstance(b.parent_op(), LOOPS) for b in scopes(holder))
    )


def first_holding(block: Block, users: list[Operation]) -> Operation:
    """The first statement of `block` that holds one of `users`."""
    return next(op for op in block.ops if any(op.is_ancestor(user) for user in users))


def started(local: c.LocalOp, statement: Operation, users: list[Operation]) -> bool:
    """Declare `local` with the value `statement` sets it to, where `statement` is its
    plain assignment and reads nothing else of it."""
    assign = assignment(statement)
    if not isinstance(statement, c.ExprOp) or assign is None or assign.place is not local.result:
        return False
    if [user for user in users if statement.is_ancestor(user)] != [assign]:
        return False
    region = statement.value
    yielded = region.block.last_op
    assert yielded is not None
    yielded.set_operands([assign.value])
    Rewriter.erase_op(assign)
    region.move_blocks(local.init)
    local.detach()
    block = statement.parent_block()
    assert block is not None
    block.insert_op_before(local, statement)
    Rewriter.erase_op(statement)
    return True


def counter(local: c.LocalOp, loop: Operation, users: list[Operation]) -> bool:
    """Declare `local` in the start of a `for` that alone uses it."""
    if not isinstance(loop, c.ForOp) or not all(loop.is_ancestor(user) for user in users):
        return False
    start = c.ExprOp(regions=[Region()])
    loop.init.move_blocks(start.value)
    block = loop.parent_block()
    assert block is not None
    block.insert_op_before(start, loop)
    if not started(local, start, users):
        start.value.move_blocks(loop.init)
        Rewriter.erase_op(start)
        return False
    local.detach()
    loop.init.add_block(Block([local]))
    return True


def declared(local: c.LocalOp) -> None:
    """Move the declaration of `local` to the innermost block that uses it, with its
    first value where it is set before anything else reads it."""
    users = [use.operation for use in local.result.uses]
    if not users:
        Rewriter.erase_op(local)
        return
    if not variable(local.result):
        return
    chains = [scopes(user) for user in users]
    block = next(b for b in chains[0] if all(b in chain for chain in chains[1:]))
    statement = first_holding(block, users)
    if started(local, statement, users) or counter(local, statement, users):
        return
    while looped(block):
        # Set on some turns only, it keeps its value from one turn to the next.
        holder = block.parent_op()
        assert holder is not None
        block = scopes(holder)[0]
    local.detach()
    block.insert_op_before(local, first_holding(block, users))


@register_pass
class Declarations:
    """Declares each variable in the innermost block that uses it, where it is first set."""

    name = "c_declare"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if any(isinstance(op, c.LabelOp | c.GotoOp) for op in module.walk()):
            # A jump may pass a declaration, which C++ forbids where it sets a value.
            return
        for op in list(module.walk()):
            if isinstance(op, c.LocalOp) and isinstance(op.parent_op(), c.FuncOp):
                declared(op)
