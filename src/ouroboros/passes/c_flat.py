"""Branches kept few and shallow, as a person writes them.

A machine, a macro or a puzzle nests what can stand side by side, and writes twice what can
stand once. Here two tests of which one stands in the other, and which choose nothing else,
are one `a && b`, and a way out that a loop begins with, or a `do` ends with, is a part of
the loop's test. Two tests that lead to the same are one `a || b`, and what both arms of an
`if` end with comes after it.
"""

from __future__ import annotations

from collections.abc import Set
from typing import TypeGuard

from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Block, IRNode, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.core.registry import register_pass
from ouroboros.dialects import c
from ouroboros.passes.c_idioms import (
    compound,
    expression,
    jumps,
    number,
    reads,
    stepped,
    taken,
    tree,
    turned_test,
)
from ouroboros.passes.c_loops import set_inside, statements_before
from ouroboros.passes.c_variables import assignment, away, emptied, last_calls, swapped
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


def equal(one: Operation, other: Operation) -> bool:
    """Whether two statements, each in a block of its own, are one written twice."""
    block, beside = one.parent_block(), other.parent_block()
    assert block is not None and beside is not None
    known: dict[IRNode | SSAValue, IRNode | SSAValue] = {block: beside}
    return one.is_structurally_equivalent(other, known)


def ended_alike(branch: c.IfOp) -> bool:
    """`if (t) { a; s; } else { b; s; }` as `if (t) { a; } else { b; } s;`."""
    last, other = branch.then.block.last_op, branch.otherwise.block.last_op
    if last is None or other is None or not nests(branch) or not equal(last, other):
        return False
    Rewriter.erase_op(other)
    last.detach()
    Rewriter.insert_op(last, InsertPoint.after(branch))
    emptied(branch.then.block)
    return True


def either(branch: c.IfOp, ends: Set[Operation]) -> bool:
    """`if (a) { s; } else if (b) { s; } else { r; }` as `if (a || b) { s; } else { r; }`, and
    `if (a) { s; return; } if (b) { s; return; }` as `if (a || b) { s; return; }`."""
    then, otherwise = branch.then.block, branch.otherwise.block
    after = otherwise.first_op is None and away(then.last_op, ends)
    other = branch.next_op if after else c.lone(otherwise)
    if not isinstance(other, c.IfOp) or len(then.ops) != len(other.then.block.ops):
        return False
    if not all(map(equal, then.ops, other.then.block.ops)):
        return False
    both(branch.cond, "||", other.cond)
    Rewriter.insert_op(taken(other.otherwise.block), InsertPoint.before(other))
    Rewriter.erase_op(other)
    return True


def trimmed(region: Region) -> None:
    """Take out of an expression region what its value is not worked out from."""
    value = c.expression_of(region)
    assert value is not None
    wanted = set(tree(value))
    for op in reversed(list(region.block.ops)):
        if op not in wanted and not isinstance(op, c.YieldOp):
            Rewriter.erase_op(op)


def choice(statement: Operation | None) -> c.SelectOp | None:
    """The choice in `x = a ? p : q;`."""
    assign = assignment(statement)
    made = None if assign is None else assign.value.owner
    return made if isinstance(made, c.SelectOp) else None


def one_side(statement: c.ExprOp, side: int) -> list[Operation]:
    """`x = p;` for a statement `x = a ? p : q;`, and nothing where `p` is what `x` holds."""
    assign, select = assignment(statement), choice(statement)
    assert assign is not None and select is not None
    if reads(select.operands[side], assign.place):
        return []
    made = statement.clone()
    assign, select = assignment(made), choice(made)
    assert assign is not None and select is not None
    value, kind = select.operands[side], select.result.type
    if kind not in (value.type, c.held(assign.place)):
        cast = c.CastOp(operands=[value], result_types=[kind])
        Rewriter.insert_op(cast, InsertPoint.before(select))
        value = cast.result
    assign.operands[1] = value
    trimmed(made.value)
    compound(assign)
    stepped(assign)
    return [made]


def parted(statement: c.ExprOp) -> c.IfOp:
    """`x = a ? p : q;` as `if (a) { x = p; } else { x = q; }`, and `x = a ? p : x;` as `if (a)
    { x = p; }`."""
    select, ends = choice(statement), statement.value.block.last_op
    assert select is not None and ends is not None
    arms = [Region(Block(one_side(statement, side))) for side in (1, 2)]
    ends.operands[0] = select.cond
    trimmed(statement.value)
    cond = Region()
    statement.value.move_blocks(cond)
    branch = c.IfOp(regions=[cond, *arms])
    Rewriter.replace_op(statement, branch)
    emptied(branch.then.block)
    return branch


def kept_else(statement: c.ExprOp) -> bool:
    """`x = a ? p : x;` as `if (a) { x = p; }`."""
    assign, select = assignment(statement), choice(statement)
    if assign is None or select is None:
        return False
    if not any(reads(side, assign.place) for side in (select.then, select.otherwise)):
        return False
    parted(statement)
    return True


def holding(block: Block) -> int:
    """How many loops, choices and branches a block holds."""
    return sum(nests(op) for op in block.walk())


def asks(block: Block) -> bool:
    """Whether a block is no more than an `if`, once what is set right before that is set in
    its test, and a choice between two values is written as one."""
    last = block.last_op
    if isinstance(last, c.ExprOp) and last.prev_op is None and choice(last) is not None:
        last = parted(last)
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


def flattened(op: Operation, ends: Set[Operation]) -> bool:
    """Whether a statement could be written flatter, as it is now."""
    if isinstance(op, c.ExprOp):
        return kept_else(op)
    if isinstance(op, c.IfOp):
        return joined(op) or ended_alike(op) or either(op, ends) or second(op)
    if isinstance(op, c.WhileOp | c.ForOp):
        return asked_first(op)
    return isinstance(op, c.DoOp) and asked_last(op)


@register_pass
class Flat:
    """Joins tests that stand one in another."""

    name = "c_flat"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        ends = set() if context is None else last_calls(module, context.analysis.program)
        # Each comes after those it holds and those that follow it, as they are then.
        for op in list(module.walk(reverse=True, region_first=True)):
            while flattened(op, ends):
                pass
