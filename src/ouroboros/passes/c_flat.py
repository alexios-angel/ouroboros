"""Branches kept few and shallow, as a person writes them.

A machine, a macro or a puzzle nests what can stand side by side. Here two tests of which
one stands in the other, and which choose nothing else, are one `a && b`, and a way out that
a loop begins with, or a `do` ends with, is a part of the loop's test.
"""

from __future__ import annotations

from typing import TypeGuard

from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import c
from ouroboros.passes.c_idioms import expression, jumps, number, taken, turned_test
from ouroboros.passes.c_loops import set_inside, statements_before
from ouroboros.passes.c_variables import swapped
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.cs_parts import nests


def both(first: Region, symbol: str, second: Region) -> None:
    """Make the test in `first` ask what `second` does as well, after it and only where it
    has to: `a && b` or `a || b`."""
    ends = first.block.last_op
    left, right = c.expression_of(first), c.expression_of(second)
    assert ends is not None and left is not None and right is not None
    *ops, ended = taken(second.block)
    ended.erase()
    first.block.insert_ops_before(ops, ends)

    def with_left(right: SSAValue) -> SSAValue:
        top = right.owner
        assert isinstance(top, Operation)
        if isinstance(top, c.BinaryOp) and top.op.data == symbol:
            # `a && (b && c)` is `(a && b) && c`, which needs no brackets.
            top.operands[0] = with_left(top.lhs)
            return right
        made = c.BinaryOp(
            operands=[left, right], properties={"op": StringAttr(symbol)}, result_types=[c.BOOL]
        )
        first.block.insert_op_after(made, top)
        return made.result

    ends.operands[0] = with_left(right)


def adds(statement: Operation) -> bool:
    """Whether a statement is `x += e;`, with this or another operator."""
    assign = expression(statement.value) if isinstance(statement, c.ExprOp) else None
    return isinstance(assign, c.AssignOp) and assign.op.data != ""


def begins(branch: c.IfOp) -> bool:
    """Whether its block begins with an `if`, once what is set right before it is set in its
    test. What adds to a sum stays a statement, as it is work, not a part of a question."""
    before = statements_before(branch)
    if not any(adds(op) for op in before):
        set_inside(before, branch.cond)
    return branch.prev_op is None


def joined(branch: c.IfOp) -> bool:
    """`if (a) { if (b) { s; } }` as `if (a && b) { s; }`, and `if (a) { x = f(); if (x < 0) {
    s; } }` as `if (a && (x = f()) < 0) { s; }`."""
    inner = branch.then.block.last_op
    if not isinstance(inner, c.IfOp) or branch.otherwise.block.first_op is not None:
        return False
    if inner.otherwise.block.first_op is not None or not begins(inner):
        return False
    both(branch.cond, "&&", inner.cond)
    held = taken(inner.then.block)
    Rewriter.erase_op(inner)
    branch.then.block.add_ops(held)
    return True


def holding(block: Block) -> int:
    """How many loops, choices and branches a block holds."""
    return sum(nests(op) for op in block.walk())


def asks(block: Block) -> bool:
    """Whether a block is no more than an `if`, once what is set right before that is set in
    its test."""
    last = block.last_op
    return isinstance(last, c.IfOp) and begins(last)


def second(branch: c.IfOp) -> bool:
    """`if (a) { if (b) { s; } } else { r; }` as `if (!a) { r; } else if (b) { s; }`, as what
    the second arm asks stands no deeper than the first test. Of two arms that ask, the one
    that holds more comes second."""
    then, otherwise = branch.then.block, branch.otherwise.block
    if otherwise.first_op is None or (asks(otherwise) and holding(then) - 1 <= holding(otherwise)):
        return False
    if not asks(then):
        return False
    swapped(branch)
    return True


def only_leaves(guard: Operation | None) -> TypeGuard[c.IfOp]:
    """Whether a statement is an `if (t) break;`."""
    return (
        isinstance(guard, c.IfOp)
        and isinstance(c.lone(guard.then.block), c.BreakOp)
        and guard.otherwise.block.first_op is None
    )


def asked_first(loop: c.WhileOp | c.ForOp) -> bool:
    """`while (a) { if (!b) break; s; }` as `while (a && b) { s; }`, and `while (a) { x = f();
    if (x < 0) break; s; }` as `while (a && (x = f()) >= 0) { s; }`."""
    test, body = c.expression_of(loop.cond), loop.body.block
    guard = next((op for op in body.ops if isinstance(op, c.IfOp)), None)
    if test is None or number(test) is not None or not only_leaves(guard):
        return False
    if guard is body.last_op and guard is not body.first_op:
        return False  # the loop would do all it does in its test
    if not begins(guard):
        return False
    both(loop.cond, "&&", turned_test(guard))
    Rewriter.erase_op(guard)
    return True


def asked_last(loop: c.DoOp) -> bool:
    """`do { s; if (!b) break; } while (a);` as `do { s; } while (b && a);`."""
    guard = loop.body.block.last_op
    if not only_leaves(guard) or jumps(loop, c.ContinueOp):
        return False
    asked = turned_test(guard)
    Rewriter.erase_op(guard)
    both(asked, "&&", loop.cond)
    loop.cond.erase_block(loop.cond.block)
    asked.move_blocks(loop.cond)
    return True


def flattened(op: Operation) -> bool:
    """Whether a statement could be written flatter, as it is now."""
    if isinstance(op, c.IfOp):
        return joined(op) or second(op)
    if isinstance(op, c.WhileOp | c.ForOp):
        return asked_first(op)
    return isinstance(op, c.DoOp) and asked_last(op)


@register_pass
class Flat:
    """Joins tests that stand one in another."""

    name = "c_flat"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        # Each comes after those it holds, which are all that these take away.
        for op in list(module.walk(region_first=True)):
            while flattened(op):
                pass
