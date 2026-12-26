"""Memory read where its value is used.

A program that keeps its state in globals reads them again and again. What works out its
values has each number read at one point and used at another, and where something is stored
in between, the number needs a name of its own: `v = g; h = 1; if (v > 9)`. A store to a
place that is known leaves every other known place alone, so the load can go down to the
statement its value ends up in: `h = 1; if (g > 9)`.

What was just stored is at hand as well: `v = f(); g = v; if (v > 9)`. While the place holds
it, whatever asks for it can read it there: `g = f(); if (g > 9)`.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple

from xdsl.dialects import cf
from xdsl.ir import Block, Operation, Region, Use
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import ConstOp, LoadOp, StoreOp, constant
from ouroboros.passes.graph.cfg_to_scf import predecessors
from ouroboros.passes.pcode.rules import name_of
from ouroboros.passes.pcode.simplify import apart
from ouroboros.passes.pcode.statements import CALLS, LEAVES, STATEMENTS, bits_of

# What a call is marked with that writes to nothing the program has, and one that reads
# nothing of it either.
SETS_NOTHING = "sets_nothing"
READS_NOTHING = "reads_nothing"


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
    return isinstance(op, CALLS) and not (held.where == "program" and SETS_NOTHING in op.attributes)


def ends_up(op: Operation) -> list[Operation]:
    """An operation, each one that alone reads what the one before it gives, and last the
    statement the value ends up in, or what is read more than once or in another block, or
    reads memory itself."""
    found = [op]
    while found[-1].results and not isinstance(found[-1], (STATEMENTS, CALLS, LoadOp)):
        use = found[-1].results[0].get_unique_use()
        if use is None or use.operation.parent is not op.parent:
            break
        found.append(use.operation)
    return found


def go_down(load: LoadOp, program: ProgramDB) -> None:
    """Move a load, with what its value goes through, down to the statement that ends up with
    it, where a store stands in between and leaves what is read alone."""
    held, block, use = stretch(load, program), load.parent, load.result.get_unique_use()
    if held is None or block is None or use is None or use.operation.parent is not block:
        return
    *moved, last = load, *ends_up(use.operation)
    ops = list(block.ops)
    between = ops[ops.index(load) : ops.index(last)]
    if any(may_change(op, held, program) for op in between):
        return
    if any(isinstance(op, StoreOp) for op in between):
        put_down(moved, last)


def put_down(moved: list[Operation], last: Operation) -> None:
    """Have operations stand right before the one that ends up with what they give."""
    for op in moved:
        op.detach()
        Rewriter.insert_op(op, InsertPoint.before(last))


def since(store: StoreOp, at: Operation) -> Iterator[Operation | None]:
    """What runs after a store on the ways from it to an operation, last first, and None for
    a way that comes from the start of the function without passing the store."""
    assert at.parent is not None
    seen: set[Block] = set()
    left: list[tuple[Block, Operation | None]] = [(at.parent, at.prev_op)]
    while left:
        block, op = left.pop()
        while op is not None and op is not store:
            yield op
            op = op.prev_op
        before = {edge.source for edge in predecessors(block)} if op is None else set()
        if op is None and not before:
            yield None
        left += [(source, source.last_op) for source in before - seen]
        seen |= before


def holds(store: StoreOp, at: Operation, program: ProgramDB) -> bool:
    """Whether every way to an operation comes from a store, with nothing after it that may
    change what it wrote, or that works its value out anew."""
    held = stretch(store, program)
    return held is not None and not any(
        op is None or op is store.value.owner or may_change(op, held, program)
        for op in since(store, at)
    )


def asked_of_sum(store: StoreOp) -> list[tuple[Operation, int]]:
    """The tests `v == n` where a store puts `v + k` away, each with `n + k`, if nothing else
    reads `v`."""
    base, added = apart(store.value)
    if not added or isinstance(base.owner, (Block, *LEAVES)):
        return []
    found = []
    for test in [use.operation for use in base.uses if use.operation is not store.value.owner]:
        name = name_of(test.results[0]) if test.results else None
        asked = constant(test.operands[1]) if name in ("INT_EQUAL", "INT_NOTEQUAL") else None
        if asked is None:
            return []
        found.append((test, (asked + added) % (1 << bits_of(base))))
    return found


def read_from(store: StoreOp, use: Use) -> None:
    """Have an operand be what a store put away, read from there."""
    # What was worked out of the value before the store has to come after it now.
    *moved, last = ends_up(use.operation)
    put_down(moved, last)
    load = LoadOp.of(store.address, bits_of(store.value) // 8)
    Rewriter.insert_op(load, InsertPoint.before(use.operation))
    use.operation.operands[use.index] = load.result


def read_back(store: StoreOp, program: ProgramDB) -> None:
    """Have all that reads a value after it was stored read it from where it is, where that
    spares it a variable."""
    value = store.value
    if isinstance(value.owner, (Block, *LEAVES)):
        return
    tests = asked_of_sum(store)
    uses = [use for use in value.uses if use.operation is not store]
    readers = [use.operation for use in uses] + [test for test, _ in tests]
    if any(isinstance(op, cf.BranchOp | cf.ConditionalBranchOp) for op in readers):
        return
    if not all(holds(store, ends_up(op)[-1], program) for op in readers):
        return
    size = bits_of(value) // 8
    for test, asked in tests:
        number = ConstOp.of(asked, size)
        Rewriter.insert_op(number, InsertPoint.before(test))
        test.operands[0], test.operands[1] = value, number.result
    for use in list(value.uses):
        if use.operation is not store:
            read_from(store, use)


def read_late(region: Region, program: ProgramDB) -> None:
    """Read memory where its value is used, as far as that is sure to be the same."""
    for op in list(region.walk()):
        if isinstance(op, StoreOp):
            read_back(op, program)
    for op in list(region.walk()):
        if isinstance(op, LoadOp):
            go_down(op, program)
