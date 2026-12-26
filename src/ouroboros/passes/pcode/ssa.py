"""The steps that put a function into SSA form. `heritage` runs them."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from types import MappingProxyType

from xdsl.dialects import cf
from xdsl.dialects.builtin import ArrayAttr, i1
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.abi.profiles import Conventions, Prototype
from ouroboros.dialects.pcode import (
    NO_PCODE,
    BoolOp,
    BranchIndOp,
    BranchOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    CBranchOp,
    ConstOp,
    InputOp,
    ReadOp,
    ReturnOp,
    UndefOp,
    VarnodeAttr,
    WriteOp,
    compute,
    int_type,
)
from ouroboros.passes.graph.cfg_to_scf import successor_edges
from ouroboros.passes.graph.dominance import DominatorTree, successors
from ouroboros.passes.graph.simplify_regions import erase_unreachable_blocks
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import OPCODE_NUMBERS

Key = tuple[str, int, int]
# Bytes of the registers: where each run of them starts and where it ends.
Runs = Sequence[tuple[int, int]]
# What a call of each function may leave changed, by where the function starts. None where
# that is not known: then it is every register the convention does not have it keep.
Changes = Mapping[int, Runs | None]

INT_ADD = OPCODE_NUMBERS["INT_ADD"]
PIECE = OPCODE_NUMBERS["PIECE"]
SUBPIECE = OPCODE_NUMBERS["SUBPIECE"]

REGISTER = "register"
UNIQUE = "unique"
# Where the slots of a stack frame are, once they are variables. It is no space of the
# language: a slot is counted from the stack pointer on entry, below zero or not.
STACK = "stack"


def to_cf(region: Region) -> None:
    """Swap the decoded branches for the `cf` dialect's, which can carry values."""
    for block in tuple(region.blocks):
        last = block.last_op
        if isinstance(last, BranchOp):
            made: Operation = cf.BranchOp(last.dest)
        elif isinstance(last, CBranchOp):
            flag = BoolOp.build(operands=[last.cond], result_types=[i1])
            block.insert_op_before(flag, last)
            made = cf.ConditionalBranchOp(flag.result, last.then, [], last.otherwise, [])
        elif isinstance(last, BranchIndOp):
            # A computed jump cannot hand values on, so each way out of it goes
            # through a block of its own that can.
            for index, dest in enumerate(last.dests):
                hop = Block([cf.BranchOp(dest)])
                region.insert_block_after(hop, block)
                last.successors[index] = hop
            continue
        else:
            continue
        made.attributes.update(last.attributes)
        block.insert_op_before(made, last)
        last.detach()
        last.erase()


def _read(where: Key) -> ReadOp:
    return ReadOp.of(*where)


def _write(where: Key, value: SSAValue) -> WriteOp:
    return WriteOp.of(*where, value)


def register_key(language: Language, name: str) -> Key | None:
    found = language.register(name)
    return None if found is None else (language.spaces[found[0]].name, found[1], found[2])


def overwritten(
    region: Region, entry: int, known: Callable[[int], Runs | None]
) -> dict[int, Runs | None]:
    """What a call of each function this one calls may leave changed, as `known` tells it,
    and what a call of this one may: what it writes, and what those it calls do.

    A compiler that sees both sides of a call keeps values in the registers the callee
    leaves alone, whatever the convention says of them.
    """
    ops = list(region.walk())
    targets = dict.fromkeys(op.target.data for op in ops if isinstance(op, CallOp))
    changes = {target: known(target) for target in targets if target != entry}
    told = [run for runs in changes.values() for run in runs or ()]
    own = [op.varnode.key for op in ops if isinstance(op, WriteOp)]
    told += [(start, start + size) for space, start, size in own if space == REGISTER]
    whole = None not in changes.values() and not any(map(_hides_writes, ops))
    changes[entry] = _joined(told, touching=True) if whole else None
    return changes


def _hides_writes(op: Operation) -> bool:
    """Whether an operation may change registers without naming them."""
    if isinstance(op, CallOtherOp):
        return op.userop.data == NO_PCODE
    return isinstance(op, CallIndOp) or (isinstance(op, BranchIndOp) and not op.dests)


def _joined(runs: Iterable[tuple[int, int]], touching: bool) -> list[tuple[int, int]]:
    """The same bytes in runs that do not overlap, and with `touching` none next to another."""
    out: list[tuple[int, int]] = []
    for start, stop in sorted(runs):
        if out and start < out[-1][1] + touching:
            out[-1] = (out[-1][0], max(stop, out[-1][1]))
        else:
            out.append((start, stop))
    return out


def _leaves(op: CallOp | CallIndOp, place: Key, changes: Changes) -> bool:
    """Whether a register is known to be after a call what it was before."""
    runs = changes.get(op.target.data) if isinstance(op, CallOp) else None
    _, offset, size = place
    return runs is not None and not any(
        start < offset + size and offset < stop for start, stop in runs
    )


def call_effects(
    region: Region, language: Language, prototype: Prototype, pointer: Key, changes: Changes
) -> None:
    """Give every call the registers it reads and sets, and every return the result.

    Where the convention passes arguments on the stack too, a call reads the stack
    pointer, for those to be found from it. Where a result may take two registers, a
    call and a return have the second as well, and a call also reads it, for the callee
    that leaves it alone. A result the callee is known not to set is not taken from it.
    """
    arguments = [
        key
        for name in (*prototype.integer_arguments, *prototype.float_arguments)
        if (key := register_key(language, name)) is not None
    ]
    if prototype.stack_arguments is not None:
        arguments.append(pointer)
    results = [
        key
        for name in (prototype.integer_result, prototype.float_result)
        if name and (key := register_key(language, name)) is not None
    ]
    second = second_register(language, prototype)
    if second is not None:
        results.append(second)
        arguments += [second] if second not in arguments else []
    for block in region.blocks:
        for op in tuple(block.ops):
            if isinstance(op, CallOp | CallIndOp):
                _give_call(block, op, (arguments, results), prototype, pointer, changes)
            elif isinstance(op, ReturnOp) and not op.values:
                reads = [_read(key) for key in results]
                block.insert_ops_before(reads, op)
                made_return = ReturnOp.build(
                    operands=[[read.result for read in reads]], attributes=dict(op.attributes)
                )
                block.insert_op_before(made_return, op)
                op.detach()
                op.erase()


def second_register(language: Language, prototype: Prototype) -> Key | None:
    """The register the upper half of a result is in that takes two. None where the
    convention has no register for one of the kinds of result: the second is known by
    coming after both."""
    if not (prototype.integer_result and prototype.float_result and prototype.second_result):
        return None
    return register_key(language, prototype.second_result)


def _give_call(
    block: Block,
    op: CallOp | CallIndOp,
    keys: tuple[list[Key], list[Key]],
    prototype: Prototype,
    pointer: Key,
    changes: Changes,
) -> None:
    """Put in place of `op` a call that reads the first of `keys` and sets the second."""
    arguments, results = keys
    reads = [_read(key) for key in arguments]
    block.insert_ops_before(reads, op)
    made = type(op).build(
        operands=[
            *([op.callee] if isinstance(op, CallIndOp) else []),
            [read.result for read in reads],
        ],
        properties={
            **op.properties,
            "inputs": ArrayAttr([VarnodeAttr.of(*key) for key in arguments]),
            "outputs": ArrayAttr([VarnodeAttr.of(*key) for key in results]),
        },
        attributes=dict(op.attributes),
        result_types=[[int_type(key[2]) for key in results]],
    )
    block.insert_op_before(made, op)
    op.detach()
    op.erase()
    after: list[Operation] = [
        _write(key, value)
        for key, value in zip(results, made.results, strict=True)
        if not _leaves(made, key, changes)
    ]
    if prototype.extra_pop:
        # The callee takes the return address off the stack again.
        old = _read(pointer)
        step = ConstOp.of(prototype.extra_pop, pointer[2])
        moved = compute(INT_ADD, [old.result, step.result], pointer[2])
        after += [old, step, moved, _write(pointer, moved.result)]
    block.insert_ops_after(after, made)


def _places(region: Region, wanted: Callable[[str], bool]) -> dict[str, list[tuple[int, int]]]:
    """The whole places the function touches: per space, runs that do not overlap."""
    touched: dict[str, set[tuple[int, int]]] = {}
    for op in region.walk():
        if isinstance(op, ReadOp | WriteOp):
            space, offset, size = op.varnode.key
            if wanted(space):
                touched.setdefault(space, set()).add((offset, offset + size))
    return {space: _joined(runs, touching=False) for space, runs in touched.items()}


def cover(region: Region, wanted: Callable[[str], bool], bigendian: bool) -> list[Key]:
    """Rewrite reads and writes of part of a place as reads and writes of all of it.

    Returns the whole places, which are the variables to promote.
    """
    places = _places(region, wanted)

    def whole(space: str, offset: int) -> tuple[int, int]:
        return next(run for run in places[space] if run[0] <= offset < run[1])

    for block in region.blocks:
        for op in tuple(block.ops):
            if not isinstance(op, ReadOp | WriteOp):
                continue
            space, offset, size = op.varnode.key
            if not wanted(space):
                continue
            start, stop = whole(space, offset)
            total = stop - start
            if total == size:
                continue
            key = (space, start, total)
            # How many bytes of the place are less significant than the part.
            below = stop - offset - size if bigendian else offset - start
            above = total - below - size
            old = _read(key)
            new: list[Operation] = [old]
            if isinstance(op, ReadOp):
                shift = ConstOp.of(below, 4)
                part = compute(SUBPIECE, [old.result, shift.result], size)
                new += [shift, part]
                block.insert_ops_before(new, op)
                op.result.replace_all_uses_with(part.result)
            else:
                value = op.value
                if below:
                    zero = ConstOp.of(0, 4)
                    low = compute(SUBPIECE, [old.result, zero.result], below)
                    joined = compute(PIECE, [value, low.result], below + size)
                    new += [zero, low, joined]
                    value = joined.result
                if above:
                    shift = ConstOp.of(below + size, 4)
                    high = compute(SUBPIECE, [old.result, shift.result], above)
                    joined = compute(PIECE, [high.result, value], total)
                    new += [shift, high, joined]
                    value = joined.result
                new.append(_write(key, value))
                block.insert_ops_before(new, op)
            op.detach()
            op.erase()
    return [(space, start, stop - start) for space, runs in places.items() for start, stop in runs]


def entered(language: Language, conventions: Conventions) -> dict[Key, int]:
    """The registers known to hold a number when any function starts, with the number."""
    keys = {register_key(language, name): held for name, held in conventions.entered.items()}
    return {key: held for key, held in keys.items() if key is not None}


def held_after(place: Key, known: Mapping[Key, int]) -> ConstOp | UndefOp:
    """What a call leaves in a register it may change: the number `known` has for it, or
    nothing known."""
    if place in known:
        return ConstOp.of(known[place], place[2])
    return UndefOp.build(result_types=[int_type(place[2])])


def clobber(
    region: Region,
    language: Language,
    conventions: Conventions,
    places: list[Key],
    changes: Changes,
) -> None:
    """After each call, forget the registers the callee is free to overwrite, but for those
    it is known to leave alone. One that holds a number wherever a function starts, as the
    direction flag of x86 is 0, holds it again when a call returns."""
    kept = [key for name in conventions.kept if (key := register_key(language, name))]

    def survives(place: Key) -> bool:
        return any(
            place[0] == key[0] and key[1] <= place[1] and place[1] + place[2] <= key[1] + key[2]
            for key in kept
        )

    lost = [place for place in places if place[0] == REGISTER and not survives(place)]
    known = entered(language, conventions)
    for block in region.blocks:
        for op in tuple(block.ops):
            if not isinstance(op, CallOp | CallIndOp):
                continue
            outputs = {attr.key for attr in (op.outputs.data if op.outputs else ())}
            after: list[Operation] = []
            for place in lost:
                # A place that holds a result is written by the lines after the
                # call. One that only overlaps a result keeps its other bytes
                # unknown, which is what the callee leaves there.
                if place in outputs or any(_overlap(place, out) for out in outputs):
                    continue
                if _leaves(op, place, changes):
                    continue
                held = held_after(place, known)
                after += [held, _write(place, held.result)]
            block.insert_ops_after(after, op)


def _overlap(a: Key, b: Key) -> bool:
    return a[0] == b[0] and a[1] < b[1] + b[2] and b[1] < a[1] + a[2]


def frontiers(tree: DominatorTree, entry: Block) -> dict[Block, set[Block]]:
    """The dominance frontier of every block: where its dominance ends."""
    parent = {child: block for block, children in tree.children.items() for child in children}
    frontier: dict[Block, set[Block]] = {block: set() for block in tree.children}
    for block in reversed(list(tree.subtree(entry))):
        for successor in successors(block):
            if parent.get(successor) is not block:
                frontier[block].add(successor)
        for child in tree.children[block]:
            frontier[block] |= {far for far in frontier[child] if parent.get(far) is not block}
    return frontier


def writes(block: Block, wanted: set[Key], exposed: set[Key]) -> set[Key]:
    """The variables of `wanted` that a block writes. Those it reads before it does are added
    to `exposed`."""
    written: set[Key] = set()
    for op in block.ops:
        if isinstance(op, WriteOp):
            written.add(op.varnode.key)
        elif isinstance(op, ReadOp) and op.varnode.key not in written and op.varnode.key in wanted:
            exposed.add(op.varnode.key)
    return written & wanted


def promote(
    region: Region, variables: Iterable[Key], entered: Mapping[Key, int] = MappingProxyType({})
) -> None:
    """Replace the reads and writes of `variables` with values and block arguments.

    Every read and write must name a whole variable. A variable read before
    anything wrote it holds what it held on entry: a `pcode.input`.
    """
    erase_unreachable_blocks([region])
    wanted = set(variables)
    entry = region.first_block
    assert entry is not None
    tree = DominatorTree(region)
    frontier = frontiers(tree, entry)

    writers: dict[Key, set[Block]] = {}
    # Variables some block reads before writing: only these can need an argument.
    exposed: set[Key] = set()
    for block in region.blocks:
        for key in writes(block, wanted, exposed):
            writers.setdefault(key, set()).add(block)

    # Where values of one variable meet, the block takes an argument for it.
    joins: dict[Block, list[Key]] = {}
    for key in sorted(exposed & writers.keys()):
        work = list(writers[key])
        placed: set[Block] = set()
        while work:
            for far in frontier[work.pop()]:
                if far not in placed:
                    placed.add(far)
                    joins.setdefault(far, []).append(key)
                    work.append(far)

    inputs: dict[Key, SSAValue] = {}

    def on_entry(key: Key) -> SSAValue:
        if key not in inputs:
            made: Operation = InputOp.build(
                properties={"varnode": VarnodeAttr.of(*key)}, result_types=[int_type(key[2])]
            )
            if key in entered:
                made = ConstOp.of(entered[key], key[2])
            first = entry.first_op
            assert first is not None
            entry.insert_op_before(made, first)
            inputs[key] = made.results[0]
        return inputs[key]

    arguments: dict[Block, dict[Key, SSAValue]] = {
        block: {key: block.insert_arg(int_type(key[2]), len(block.args)) for key in keys}
        for block, keys in joins.items()
    }
    # Walk the dominator tree, carrying the value each variable has.
    walk: list[tuple[Block, dict[Key, SSAValue]]] = [(entry, {})]
    while walk:
        block, reaching = walk.pop()
        current = {**reaching, **arguments.get(block, {})}
        for op in tuple(block.ops):
            if isinstance(op, ReadOp) and op.varnode.key in wanted:
                key = op.varnode.key
                op.result.replace_all_uses_with(current[key] if key in current else on_entry(key))
            elif isinstance(op, WriteOp) and op.varnode.key in wanted:
                current[op.varnode.key] = op.value
            else:
                continue
            op.detach()
            op.erase()
        for edge in successor_edges(block):
            keys = joins.get(edge.successor)
            if keys:
                edge.append(*(current[key] if key in current else on_entry(key) for key in keys))
        walk.extend((child, current) for child in tree.children[block])
