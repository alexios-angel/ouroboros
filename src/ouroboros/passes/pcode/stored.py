"""Values followed through the globals they are kept in, also past calls of the C library.

`j = 0; c = getchar(); j += c;` is all a compiler can make of `j = 0; j += getchar();`: for
all it knows, `getchar` reads `j` or sets it. A function of the C library knows nothing of a
program's variables but what it is told, so one that is told numbers or a stream does
neither, and one that is told where to read from sets none. A load then gives what was
stored last, and a store that another follows before anything reads it is not needed.
"""

from __future__ import annotations

from xdsl.dialects.builtin import UnitAttr
from xdsl.ir import Block, BlockArgument, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.abi.prototypes import UNSETTLING, asked, known, reaches
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import high
from ouroboros.dialects.pcode import LoadOp, StoreOp, constant
from ouroboros.passes.graph.cfg_to_scf import predecessors, successor_edges
from ouroboros.passes.pcode.late_reads import (
    READS_NOTHING,
    SETS_NOTHING,
    Stretch,
    may_change,
    since,
    stretch,
)
from ouroboros.passes.pcode.prototype import c_string
from ouroboros.passes.pcode.statements import CALLS

type Stores = list[tuple[StoreOp, Stretch]]


def mark(region: Region, program: ProgramDB) -> None:
    """Mark the calls of the C library that leave the program's memory alone."""
    if any(program.function_named(name) for name in UNSETTLING):
        return
    for op in region.walk():
        reads, writes = reached(op, program) if isinstance(op, high.CallOp) else (True, True)
        if not writes:
            op.attributes[SETS_NOTHING] = UnitAttr()
        if not reads:
            op.attributes[READS_NOTHING] = UnitAttr()


def reached(op: high.CallOp, program: ProgramDB) -> tuple[bool, bool]:
    """Whether a call may read memory of the program, and whether it may write it."""
    own = program.function_named(op.callee.data)
    if own is not None and not own.thunk:
        return True, True
    reads, writes = reaches(op.callee.data)
    return reads, writes or counts(op, program)


def counts(op: high.CallOp, program: ProgramDB) -> bool:
    """Whether a call may write how much it has printed so far, as `%n` in a format asks."""
    takes = known(op.callee.data)
    if takes is None or takes.format is None:
        return False
    base = op.arguments[takes.format] if takes.format < len(op.arguments) else None
    if base is None:
        return True
    named = base.owner
    at = named.address.data if isinstance(named, high.SymbolOp) else constant(base)
    text = None if at is None else c_string(program, at)
    return text is None or "n" in asked(text)


def last_stored(load: LoadOp, stores: Stores, program: ProgramDB) -> StoreOp | None:
    """The store of what a load gives, whichever way control comes to it."""
    held = stretch(load, program)
    for store, written in stores:
        if held != written or store.value.type != load.result.type:
            continue
        if goes_on(store.value, written, program):
            continue
        # Where its variable has gone on to the next value, this one would need another, and
        # where there is no call the program reads what it stored of its own accord.
        gone = {value.owner for value in nexts(store.value)}
        between = list(since(store, load))
        if not any(isinstance(op, CALLS) for op in between):
            continue
        if not any(op is None or op in gone or may_change(op, written, program) for op in between):
            return store
    return None


def goes_on(value: SSAValue, held: Stretch, program: ProgramDB) -> bool:
    """Whether a value is worked out from what these bytes hold, as `h += b` does: what is
    there is a variable of its own then."""
    seen: set[Operation] = set()
    left = [value]
    while left:
        owner = left.pop().owner
        if isinstance(owner, LoadOp) and stretch(owner, program) == held:
            return True
        if owner in seen or isinstance(owner, (Block, LoadOp, *CALLS)):
            continue
        seen.add(owner)
        left += owner.operands
    return False


def nexts(value: SSAValue) -> list[SSAValue]:
    """What a block is handed as the value it calls `value`, on each way to it."""
    if not isinstance(value, BlockArgument):
        return []
    return [edge.operands[value.index] for edge in predecessors(value.block)]


def may_read(op: Operation, held: Stretch, program: ProgramDB) -> bool:
    """Whether an operation may read some of these bytes."""
    if isinstance(op, LoadOp):
        read = stretch(op, program)
        return read is None or not read.beside(held)
    return isinstance(op, CALLS) and READS_NOTHING not in op.attributes


def covers(op: Operation, held: Stretch, program: ProgramDB) -> bool:
    """Whether an operation writes all of these bytes."""
    over = stretch(op, program) if isinstance(op, StoreOp) else None
    if over is None or over.where != held.where:
        return False
    return over.start <= held.start and held.stop <= over.stop


def needless(store: StoreOp, held: Stretch, program: ProgramDB) -> bool:
    """Whether what a store puts away is written over before anything can read it, past a
    call: a store that is needless without one is the program's own way to put it."""
    called = False
    seen: set[Block] = set()
    left: list[Operation | None] = [store.next_op]
    while left:
        op = left.pop()
        if op is None or covers(op, held, program):
            continue
        if may_read(op, held, program):
            return False
        called |= isinstance(op, CALLS)
        if op.next_op is not None:
            left.append(op.next_op)
            continue
        assert op.parent is not None
        after = {edge.successor for edge in successor_edges(op.parent)} - seen
        if not successor_edges(op.parent):
            return False
        left += [block.first_op for block in after]
        seen |= after
    return called


def follow_stored(region: Region, program: ProgramDB) -> bool:
    """Have each load of what was stored last give that, and drop each store that is not
    needed; says whether there was one."""
    mark(region, program)
    ops = list(region.walk())
    found = [(op, stretch(op, program)) for op in ops if isinstance(op, StoreOp)]
    stores = [(op, held) for op, held in found if held is not None and held.where == "program"]
    followed = False
    for load in ops:
        store = last_stored(load, stores, program) if isinstance(load, LoadOp) else None
        if store is not None:
            Rewriter.replace_op(load, [], [store.value])
            followed = True
    for store, held in stores:
        if needless(store, held, program):
            Rewriter.erase_op(store)
            followed = True
    return followed
