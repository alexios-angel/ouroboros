"""Which statements of a function are needed, and by which: what a piece of it sets, reads and
does, and what would be left with nothing to do if an expression or a statement went.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import cast

from xdsl.ir import Operation, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import emptied
from ouroboros.passes.clike.expressions import variable
from ouroboros.passes.clike.statements import jumps


def statements_of(ops: Iterable[Operation | None]) -> list[Operation]:
    return [op for op in ops if isinstance(op, clike.Statement)]


def holder(op: Operation) -> Operation:
    """The statement an operation is part of, or itself if it is one."""
    while not isinstance(op, clike.Statement):
        op = cast(Operation, op.parent_op())
    return op


def own_ops(op: Operation) -> list[Operation]:
    """The operations of a statement's own expressions: its test, its value."""
    return [
        inner
        for region in op.regions
        if region.blocks and isinstance(region.block.last_op, clike.YieldOp)
        for inner in region.block.ops
    ]


def set_places(op: Operation) -> list[SSAValue]:
    """The variables a statement's own expressions set."""
    return [
        inner.place
        for inner in own_ops(op)
        if isinstance(inner, clike.Store) and variable(inner.place)
    ]


def read_places(op: Operation) -> list[SSAValue]:
    if isinstance(op, clike.ReadOp) or (isinstance(op, clike.AssignOp) and op.op.data):
        return [op.operands[0]]
    return [op.place] if isinstance(op, clike.StepOp) else []


def passed(jump: clike.GotoOp) -> Iterator[Operation]:
    """What a `goto` to a label further down passes: each statement on the way to the label,
    and each loop or `switch` it leaves; then the label."""
    at: Operation | None = jump
    while at is not None and not (isinstance(at, clike.LabelOp) and at.label == jump.label):
        later = at.next_op
        at = later or at.parent_op()
        if at is not None and (at is later or isinstance(at, clike.Loop | clike.SwitchOp)):
            yield at


class Needs:
    """Which statements of a function are needed: a `return`, one that changes what a
    caller could see, one that sets a variable a needed statement reads, one a needed
    statement is inside, a `break` or `continue` of a needed loop or `switch`, and a `goto`
    that passes a needed statement, with its label. Where a variable is set and read is not
    looked at, so a statement may be kept that is not needed, never the other way round."""

    def __init__(self, function: clike.FuncOp) -> None:
        self.function = function
        self.statements = statements_of(function.walk())
        self.setters: dict[SSAValue, list[Operation]] = {}
        # The `goto`s that pass each statement, and the label each goes to.
        self.passing: dict[Operation, list[Operation]] = {}
        self.labels: dict[Operation, Operation] = {}
        for op in self.statements:
            for place in set_places(op):
                self.setters.setdefault(place, []).append(op)
        for jump in (op for op in self.statements if isinstance(op, clike.GotoOp)):
            *between, self.labels[jump] = passed(jump)
            for op in between:
                self.passing.setdefault(op, []).append(jump)

    def needed(self, gone: set[Operation], read: Iterable[SSAValue] = ()) -> set[Operation]:
        """The needed statements, were the operations `gone` taken away and the
        variables `read` read."""
        found: set[Operation] = set()
        work = [op for op in self.statements if self.root(op)]
        work += [setter for place in read for setter in self.setters.get(place, [])]
        while work:
            op = work.pop()
            if op not in found:
                found.add(op)
                work += self.reasons(op, gone)
        return found

    @staticmethod
    def root(op: Operation) -> bool:
        return isinstance(op, clike.ReturnOp | clike.CommentOp) or acts(own_ops(op))

    def reasons(self, op: Operation, gone: set[Operation]) -> list[Operation]:
        """The statements a needed statement makes needed."""
        found = statements_of([op.parent_op()])
        for inner in own_ops(op):
            if inner not in gone:
                found += [s for place in read_places(inner) for s in self.setters.get(place, [])]
        if isinstance(op, clike.Loop | clike.SwitchOp):
            found += jumps(op, clike.BreakOp) + jumps(op, clike.ContinueOp)
        if op in self.labels:
            found.append(self.labels[op])
        return found + self.passing.get(op, [])

    def sweep(self, among: Iterable[Operation], every: bool = False) -> None:
        """Take away the statements of `among` that are not needed, or `every` one of them,
        none inside another, and every variable left unread."""
        found = set() if every else self.needed(set())
        holders = []
        for op in among:
            if op not in found:
                holders.append(op.parent_op())
                Rewriter.erase_op(op)
        for holder in dict.fromkeys(holders):
            if isinstance(holder, clike.IfOp) and holder.parent is not None:
                emptied(holder.then.block)
        for op in list(self.function.body.block.ops):
            if isinstance(op, clike.LocalOp) and not op.result.uses:
                Rewriter.erase_op(op)


def acts(ops: Iterable[Operation]) -> bool:
    """Whether any of `ops` changes what a caller could see: a call that is not pure, or
    a store to a place that is not a variable."""
    return any(
        (isinstance(op, clike.CallOp) and op.pure is None)
        or (isinstance(op, clike.Store) and not variable(op.place))
        for op in ops
    )


def subtree(top: Operation) -> list[Operation]:
    """What works out `top`'s value and nothing else, `top` first."""
    found = [top]
    inside = {top}
    for op in found:
        for owner in owned(op, inside):
            inside.add(owner)
            found.append(owner)
    return found


def owned(op: Operation, inside: set[Operation]) -> Iterable[Operation]:
    """What works out an operand of `op` in its block and is read by nothing outside
    `inside`, as it is reached."""
    for operand in op.operands:
        owner = operand.owner
        if (
            isinstance(owner, Operation)
            and owner not in inside
            and owner.parent_block() is op.parent_block()
            and all(use.operation in inside for use in operand.uses)
        ):
            yield owner


def in_a_loop(op: Operation) -> bool:
    holder = op.parent_op()
    while holder is not None:
        if isinstance(holder, clike.Loop):
            return True
        holder = holder.parent_op()
    return False


@dataclass(slots=True)
class Work:
    """An expression, what works it out, and the statements only it needs; and whether
    that is all the function does, which only an algorithm may then stand for."""

    top: Operation
    gone: list[Operation]
    dead: list[Operation]
    size: int
    whole: bool = False

    def ops(self) -> list[Operation]:
        return self.gone + [inner for op in self.dead for inner in op.walk()]
