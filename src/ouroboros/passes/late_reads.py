"""Memory read where its value is used.

A program that keeps its state in globals reads them again and again. What works out its
values has each number read at one point and used at another, and where something is stored
in between, the number needs a name of its own: `v = g; h = 1; if (v > 9)`. A store to a
place that is known leaves every other known place alone, so the load can go down to the
statement its value ends up in: `h = 1; if (g > 9)`.
"""

from __future__ import annotations

from typing import NamedTuple

from xdsl.ir import Operation, Region

from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import LoadOp, StoreOp, constant
from ouroboros.passes.simplify import apart
from ouroboros.passes.statements import CALLS, STATEMENTS, bits_of


class Stretch(NamedTuple):
    """Bytes next to one another in the frame or in the program: from one up to another."""

    where: str
    start: int
    stop: int

    def beside(self, other: Stretch) -> bool:
        """Whether two stretches have no byte in common."""
        return self.where != other.where or self.stop <= other.start or other.stop <= self.start


def stretch(op: LoadOp | StoreOp, program: ProgramDB) -> Stretch | None:
    """The bytes an operation reads or writes, where that is known. What is no part of the
    program may be a device, which sees in what order it is read and written."""
    base, past = apart(op.address)
    owner = base.owner
    if isinstance(owner, high.VarOp):
        where, at = "frame", owner.offset.data
    else:
        where, at = "program", constant(base)
        at = owner.address.data if isinstance(owner, high.SymbolOp) else at
    if at is None:
        return None
    start = (at + past) % (1 << bits_of(base))
    if where == "program" and program.segment_at(start) is None:
        return None
    size = bits_of(op.result if isinstance(op, LoadOp) else op.value) // 8
    return Stretch(where, start, start + size)


def may_change(op: Operation, held: Stretch, program: ProgramDB) -> bool:
    """Whether an operation may write to some of these bytes."""
    if isinstance(op, StoreOp):
        written = stretch(op, program)
        return written is None or not written.beside(held)
    return isinstance(op, CALLS)


def ends_up(op: Operation) -> list[Operation]:
    """An operation, each one that alone reads what the one before it gives, and last the
    statement the value ends up in, or what is read more than once or in another block."""
    found = [op]
    while found[-1].results and not isinstance(found[-1], (STATEMENTS, CALLS)):
        use = found[-1].results[0].get_unique_use()
        if use is None or use.operation.parent is not op.parent:
            break
        found.append(use.operation)
    return found


def go_down(load: LoadOp, program: ProgramDB) -> None:
    """Move a load, with what its value goes through, down to the statement that ends up with
    it, where a store stands in between and leaves what is read alone."""
    held, block = stretch(load, program), load.parent
    *moved, last = ends_up(load)
    if held is None or block is None or not moved:
        return
    ops = list(block.ops)
    between = ops[ops.index(load) : ops.index(last)]
    if any(may_change(op, held, program) for op in between):
        return
    if any(isinstance(op, StoreOp) for op in between):
        for op in moved:
            op.detach()
            block.insert_op_before(op, last)


def read_late(region: Region, program: ProgramDB) -> None:
    """Read memory where its value is used, as far as that is sure to be the same."""
    for op in list(region.walk()):
        if isinstance(op, LoadOp):
            go_down(op, program)
