"""Puts a function into SSA form.

Registers and temporaries stop being places that are read and written and
become values: each `pcode.write` names a new value, each `pcode.read` uses
the value that reaches it, and where two values meet the block takes an
argument. Reads and writes of part of a register are first rewritten in terms
of the whole of it, so that every place is one variable.

A call is given the registers the calling convention passes and returns, and
the registers it does not promise to keep are left holding nothing known.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from xdsl.dialects import cf
from xdsl.dialects.builtin import ArrayAttr, ModuleOp, i1
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.abi.profiles import Prototype
from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import (
    BoolOp,
    BranchIndOp,
    BranchOp,
    CallIndOp,
    CallOp,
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
from ouroboros.passes.cfg_to_scf import successor_edges
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.dominance import DominatorTree, successors
from ouroboros.passes.simplify_regions import erase_unreachable_blocks, simplify_regions
from ouroboros.sleigh.language import Language
from ouroboros.sleigh.types import OPCODE_NUMBERS

Key = tuple[str, int, int]

INT_ADD = OPCODE_NUMBERS["INT_ADD"]
PIECE = OPCODE_NUMBERS["PIECE"]
SUBPIECE = OPCODE_NUMBERS["SUBPIECE"]

REGISTER = "register"
UNIQUE = "unique"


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
    return ReadOp.build(
        properties={"varnode": VarnodeAttr.of(*where)}, result_types=[int_type(where[2])]
    )


def _write(where: Key, value: SSAValue) -> WriteOp:
    return WriteOp.build(operands=[value], properties={"varnode": VarnodeAttr.of(*where)})


def _register(language: Language, name: str) -> Key | None:
    found = language.register(name)
    return None if found is None else (language.spaces[found[0]].name, found[1], found[2])


def call_effects(region: Region, language: Language, prototype: Prototype, pointer: Key) -> None:
    """Give every call the registers it reads and sets, and every return the result."""
    arguments = [
        key
        for name in (*prototype.integer_arguments, *prototype.float_arguments)
        if (key := _register(language, name)) is not None
    ]
    results = [
        key
        for name in (prototype.integer_result, prototype.float_result)
        if name and (key := _register(language, name)) is not None
    ]
    for block in region.blocks:
        for op in tuple(block.ops):
            if isinstance(op, CallOp | CallIndOp):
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
                    _write(key, value) for key, value in zip(results, made.results, strict=True)
                ]
                if prototype.extra_pop:
                    # The callee takes the return address off the stack again.
                    old = _read(pointer)
                    step = ConstOp.of(prototype.extra_pop, pointer[2])
                    moved = compute(INT_ADD, [old.result, step.result], pointer[2])
                    after += [old, step, moved, _write(pointer, moved.result)]
                block.insert_ops_after(after, made)
            elif isinstance(op, ReturnOp) and not op.values:
                reads = [_read(key) for key in results]
                block.insert_ops_before(reads, op)
                made_return = ReturnOp.build(
                    operands=[[read.result for read in reads]], attributes=dict(op.attributes)
                )
                block.insert_op_before(made_return, op)
                op.detach()
                op.erase()


def _places(region: Region, wanted: Callable[[str], bool]) -> dict[str, list[tuple[int, int]]]:
    """The whole places the function touches: per space, runs that do not overlap."""
    touched: dict[str, set[tuple[int, int]]] = {}
    for op in region.walk():
        if isinstance(op, ReadOp | WriteOp):
            space, offset, size = op.varnode.key
            if wanted(space):
                touched.setdefault(space, set()).add((offset, offset + size))
    merged: dict[str, list[tuple[int, int]]] = {}
    for space, runs in touched.items():
        out: list[tuple[int, int]] = []
        for start, stop in sorted(runs):
            if out and start < out[-1][1]:
                out[-1] = (out[-1][0], max(stop, out[-1][1]))
            else:
                out.append((start, stop))
        merged[space] = out
    return merged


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


def clobber(region: Region, language: Language, prototype: Prototype, places: list[Key]) -> None:
    """After each call, forget the registers the callee is free to overwrite."""
    kept = [key for name in prototype.unaffected if (key := _register(language, name))]

    def survives(place: Key) -> bool:
        return any(
            place[0] == key[0] and key[1] <= place[1] and place[1] + place[2] <= key[1] + key[2]
            for key in kept
        )

    lost = [place for place in places if place[0] == REGISTER and not survives(place)]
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
                nothing = UndefOp.build(result_types=[int_type(place[2])])
                after += [nothing, _write(place, nothing.result)]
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


def promote(region: Region, variables: Iterable[Key]) -> None:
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
        written: set[Key] = set()
        for op in block.ops:
            if isinstance(op, ReadOp) and op.varnode.key in wanted:
                if op.varnode.key not in written:
                    exposed.add(op.varnode.key)
            elif isinstance(op, WriteOp) and op.varnode.key in wanted:
                written.add(op.varnode.key)
                writers.setdefault(op.varnode.key, set()).add(block)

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
            made = InputOp.build(
                properties={"varnode": VarnodeAttr.of(*key)}, result_types=[int_type(key[2])]
            )
            first = entry.first_op
            assert first is not None
            entry.insert_op_before(made, first)
            inputs[key] = made.result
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


@register_pass
class Heritage:
    name = "heritage"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        analysis = context.analysis
        language = analysis.language
        conventions = analysis.conventions
        region = body_of(module)
        to_cf(region)
        pointer = _register(language, conventions.stack_pointer)
        assert pointer is not None
        call_effects(region, language, conventions.default, pointer)
        places = cover(
            region, lambda space: space in (REGISTER, UNIQUE), language.register_space.bigendian
        )
        clobber(region, language, conventions.default, places)
        promote(region, places)
        simplify_regions([region])
