"""Declares each variable in the innermost block that uses it, where it is first set.
After rev.ng's Clift transforms (its variable scopes and hoisted initializers), read for
their ideas; none of their code is here.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import variable
from ouroboros.passes.clike.statements import assignment, holds_statements, onward
from ouroboros.passes.context import FunctionContext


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
        isinstance(holder, clike.Loop)
        or any(isinstance(b.parent_op(), clike.Loop) for b in scopes(holder))
    )


def follows(block: Block) -> bool:
    """Whether a block is no more than the `else if` of the `if` it is an arm of."""
    holder = block.parent_op()
    second = isinstance(holder, clike.IfOp) and block is holder.otherwise.block
    return second and isinstance(clike.lone(block), clike.IfOp)


def first_holding(block: Block, users: list[Operation]) -> Operation:
    """The first statement of `block` that holds one of `users`."""
    return next(op for op in block.ops if any(op.is_ancestor(user) for user in users))


def started(local: clike.LocalOp, statement: Operation, users: list[Operation]) -> bool:
    """Declare `local` with the value `statement` sets it to, where `statement` is its
    plain assignment and reads nothing else of it."""
    assign = assignment(statement)
    if (
        not isinstance(statement, clike.ExprOp)
        or assign is None
        or assign.place is not local.result
    ):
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


def counter(local: clike.LocalOp, loop: Operation, users: list[Operation]) -> bool:
    """Declare `local` in the start of a `for` that alone uses it."""
    if not isinstance(loop, clike.ForOp) or not all(loop.is_ancestor(user) for user in users):
        return False
    start = clike.ExprOp(regions=[Region()])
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


def declared(local: clike.LocalOp) -> None:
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
    while looped(block) or follows(block):
        # Set on some turns only, it keeps its value from one turn to the next. Before the
        # `if` of an `else if` a declaration would make it an `else { ... }`.
        holder = block.parent_op()
        assert holder is not None
        block = scopes(holder)[0]
    local.detach()
    block.insert_op_before(local, first_holding(block, users))


@register_pass
class Declarations:
    """Declares each variable in the innermost block that uses it, where it is first set."""

    name = "declare"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        if not onward(module):
            return  # a jump back could begin a block again that is no loop
        for op in list(module.walk()):
            if isinstance(op, clike.LocalOp) and isinstance(op.parent_op(), clike.FuncOp):
                declared(op)
