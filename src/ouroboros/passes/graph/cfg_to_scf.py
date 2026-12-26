"""Lifts a region's control flow graph of `cf` branches to `scf.if`, `scf.while`
and `scf.index_switch`.

A port of MLIR's `transformCFGToSCF` (mlir/lib/Transforms/Utils/CFGToSCF.cpp) and
its `cf` interface (ControlFlowToSCF.cpp), after Bahmann, Reissmann, Jahre and
Meyer, "Perfect Reconstructability of Control Flow from Demand Dependence Graphs".
Every cycle becomes a single-entry, single-exit loop and then an `scf.while`; every
branch whose arms meet again becomes an `scf.if` or `scf.index_switch`.

The port keeps MLIR's order of work exactly - which edge is redirected first, where
a block is inserted, when the dominator tree is rebuilt - because that order decides
the order of block arguments and operations in the result, and the result is
compared with MLIR's.

A region the transformation cannot lift raises `NotStructurable` and is left partly
rewritten, as MLIR leaves it.

Copied from ctcompile (compile-time-browser), where it is
ctcompile/python/ctcompile/passes/lift_to_scf/cfg_to_scf.py, with the parts for
its JavaScript dialect taken out.
"""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from xdsl.dialects import arith, cf, func, scf, ub
from xdsl.dialects.builtin import (
    DenseArrayBase,
    DenseIntElementsAttr,
    IndexType,
    LocationAttr,
    VectorType,
    i1,
    i32,
    i64,
)
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.graph.dominance import Dominance, successors

SwitchValue = Callable[[int], SSAValue]
UndefValue = Callable[[Attribute], SSAValue]

_BRANCHES = (cf.BranchOp, cf.ConditionalBranchOp, cf.SwitchOp)
_SEGMENTS = "operandSegmentSizes"


class NotStructurable(Exception):
    """The region has control flow the transformation does not lift."""


def refusal(code: str, op: str = "") -> str:
    return f"{code} ({op})" if op else code


def _located[OperationT: Operation](op: OperationT, location: LocationAttr) -> OperationT:
    op.location = location
    return op


def _erase(op: Operation) -> None:
    block = op.parent
    assert block is not None
    block.erase_op(op)


def _terminator(block: Block) -> Operation:
    last = block.last_op
    assert last is not None
    return last


def _add_argument(block: Block, kind: Attribute, location: LocationAttr) -> SSAValue:
    return block.insert_arg(kind, len(block.args), location)


def _add_arguments_from(block: Block, other: Block) -> None:
    for argument in other.args:
        _add_argument(block, argument.type, argument.location)


def _successor_operand_counts(op: Operation) -> list[int]:
    match op:
        case cf.BranchOp():
            return [len(op.operands)]
        case cf.ConditionalBranchOp():
            return [len(op.then_arguments), len(op.else_arguments)]
        case cf.SwitchOp():
            return [len(op.default_operands), *op.case_operand_segments.get_values()]
        case _:
            # Any other branch names one operand group per successor and nothing else.
            sizes = op.properties.get(_SEGMENTS)
            if isinstance(sizes, DenseArrayBase) and len(sizes) == len(op.successors):
                return list(sizes.get_values())
            raise TypeError(f"{op.name} forwards no operands to its successors")


def predecessors(block: Block) -> list["Edge"]:
    """The edges into `block`, newest first, which is the order MLIR keeps them in."""
    edges: list[Edge] = []
    for use in block.uses:
        source = use.operation.parent
        assert source is not None
        edges.append(Edge(source, use.index))
    return edges


class Edge(NamedTuple):
    """One successor of a block's terminator."""

    source: Block
    index: int

    @property
    def successor(self) -> Block:
        return _terminator(self.source).successors[self.index]

    def set_successor(self, block: Block) -> None:
        _terminator(self.source).successors[self.index] = block

    def _span(self) -> tuple[Operation, list[int], int]:
        op = _terminator(self.source)
        counts = _successor_operand_counts(op)
        leading = 1 if isinstance(op, cf.ConditionalBranchOp | cf.SwitchOp) else 0
        return op, counts, leading + sum(counts[: self.index])

    @property
    def operands(self) -> tuple[SSAValue, ...]:
        op, counts, start = self._span()
        return tuple(op.operands[start : start + counts[self.index]])

    def assign(self, values: Sequence[SSAValue]) -> None:
        """Replaces the operands this edge forwards, in place."""
        op, counts, start = self._span()
        operands = list(op.operands)
        operands[start : start + counts[self.index]] = values
        counts[self.index] = len(values)
        op.set_operands(operands)
        match op:
            case cf.ConditionalBranchOp():
                op.properties[_SEGMENTS] = DenseArrayBase.from_list(i32, [1, *counts])
            case cf.SwitchOp():
                op.properties[_SEGMENTS] = DenseArrayBase.from_list(
                    i32, [1, counts[0], sum(counts[1:])]
                )
                op.properties["case_operand_segments"] = DenseArrayBase.from_list(i32, counts[1:])
            case cf.BranchOp():
                pass
            case _:
                op.properties[_SEGMENTS] = DenseArrayBase.from_list(i32, counts)

    def append(self, *values: SSAValue) -> None:
        self.assign([*self.operands, *values])


def successor_edges(block: Block) -> list[Edge]:
    return [Edge(block, index) for index in range(len(successors(block)))]


def _switch(
    location: LocationAttr,
    flag: SSAValue,
    case_values: Sequence[int],
    case_destinations: Sequence[Block],
    case_arguments: Sequence[Sequence[SSAValue]],
    default: Block,
    default_arguments: Sequence[SSAValue],
) -> cf.SwitchOp:
    """Every branch the transformation makes is a `cf.switch`, with any number of cases."""
    values = (
        DenseIntElementsAttr.from_list(  # ty: ignore[no-matching-overload]
            VectorType(flag.type, [len(case_values)]), case_values
        )
        if case_values
        else None
    )
    made = cf.SwitchOp(flag, default, default_arguments, values, case_destinations, case_arguments)
    return _located(made, location)


@dataclass
class _Multiplexer:
    """One block standing in front of several, taking every edge that led to them.

    Its arguments are the arguments of each block it fronts, one after the other, and
    then a discriminator saying which block the edge was going to.
    """

    block: Block
    switch_value: SwitchValue
    undef_value: UndefValue
    # Where each fronted block's arguments start among the multiplexer's.
    offsets: dict[Block, int]
    discriminator: SSAValue | None

    @classmethod
    def create(
        cls,
        location: LocationAttr,
        entries: Sequence[Block],
        switch_value: SwitchValue,
        undef_value: UndefValue,
        extra: Sequence[Attribute] = (),
    ) -> "_Multiplexer":
        block = Block()
        region = entries[0].parent
        assert region is not None
        region.insert_block_after(block, entries[0])
        offsets: dict[Block, int] = {}
        for entry in entries:
            if entry not in offsets:
                offsets[entry] = len(block.args)
                _add_arguments_from(block, entry)
        discriminator = None
        if len(offsets) > 1:
            discriminator = _add_argument(block, switch_value(0).type, location)
        for kind in extra:
            _add_argument(block, kind, location)
        return cls(block, switch_value, undef_value, offsets, discriminator)

    def redirect(self, edge: Edge, extra: Sequence[SSAValue] = ()) -> None:
        """Points `edge` at the multiplexer, forwarding what it forwarded before."""
        target = edge.successor
        offset = self.offsets[target]
        forwarded = edge.operands
        extra_begin = len(self.block.args) - len(extra)
        discriminator_index = extra_begin - 1 if self.discriminator is not None else None
        operands: list[SSAValue] = []
        for index, argument in enumerate(self.block.args):
            if offset <= index < offset + len(target.args):
                operands.append(forwarded[index - offset])
            elif index == discriminator_index:
                operands.append(self.switch_value(list(self.offsets).index(target)))
            elif index >= extra_begin:
                operands.append(extra[index - extra_begin])
            else:
                operands.append(self.undef_value(argument.type))
        edge.set_successor(self.block)
        edge.assign(operands)

    def switch(self, location: LocationAttr, excluded: Sequence[Block] = ()) -> cf.SwitchOp:
        """The branch from the multiplexer on to the blocks it fronts."""
        values: list[int] = []
        arguments: list[Sequence[SSAValue]] = []
        destinations: list[Block] = []
        for index, (target, offset) in enumerate(self.offsets.items()):
            if target not in excluded:
                values.append(index)
                arguments.append(self.block.args[offset : offset + len(target.args)])
                destinations.append(target)
        flag = self.discriminator
        if flag is None or len(arguments) == 1:
            flag = self.switch_value(0)
        values.pop()
        return _switch(
            location,
            flag,
            values,
            destinations[:-1],
            arguments[:-1],
            destinations[-1],
            arguments[-1],
        )


@dataclass
class _ExitCombiner:
    """Gives every kind of return-like terminator one block the whole region leaves by."""

    region: Region
    # Per kind of terminator: the first one seen, and the block it now ends.
    exits: dict[object, tuple[Operation, Block]] = field(
        default_factory=dict[object, tuple[Operation, Block]]
    )

    def combine(self, op: Operation, switch_value: SwitchValue) -> None:
        # Two terminators are one kind when they differ only in their operands.
        kind = (
            op.name,
            tuple(op.properties.items()),
            tuple(op.attributes.items()),
            len(op.operands),
            tuple(op.result_types),
        )
        known = self.exits.get(kind)
        if known is not None and known[0] is op:
            return
        if known is None:
            leave = Block()
            self.region.add_block(leave)
            for operand in op.operands:
                _add_argument(leave, operand.type, op.location)
            self.exits[kind] = (op, leave)
        else:
            leave = known[1]
        source = op.parent
        assert source is not None
        branch = _switch(op.location, switch_value(0), (), (), (), leave, tuple(op.operands))
        source.insert_op_before(branch, op)
        if known is not None:
            _erase(op)
            return
        op.detach()
        leave.add_op(op)
        op.set_operands(leave.args)


def _components(entry: Block) -> Iterator[tuple[list[Block], bool]]:
    """The strongly connected components reachable from `entry`, and whether each
    holds a cycle.

    Tarjan's algorithm as llvm::scc_iterator runs it, successors read as the walk
    reaches them: the caller rewrites the graph between two components, and LLVM's
    iterator sees those rewrites too.
    """
    visited: dict[Block, int] = {}
    component_stack: list[Block] = []
    # Per block on the walk: the block, its terminator, the next successor to read,
    # and the lowest visit number it reaches.
    walk: list[list] = []
    count = 0

    def visit(block: Block) -> None:
        nonlocal count
        count += 1
        visited[block] = count
        component_stack.append(block)
        walk.append([block, block.last_op, 0, count])

    visit(entry)
    while walk:
        frame = walk[-1]
        while frame[1] is not None and frame[2] < len(frame[1].successors):
            child = frame[1].successors[frame[2]]
            frame[2] += 1
            if child not in visited:
                visit(child)
                frame = walk[-1]
                continue
            frame[3] = min(frame[3], visited[child])
        block, _, _, lowest = walk.pop()
        if walk:
            walk[-1][3] = min(walk[-1][3], lowest)
        if lowest != visited[block]:
            continue
        component: list[Block] = []
        while True:
            component.append(component_stack.pop())
            visited[component[-1]] = 1 << 62
            if component[-1] is block:
                break
        yield component, len(component) > 1 or block in successors(block)


@dataclass
class _CycleEdges:
    entry: list[Edge] = field(default_factory=list[Edge])
    exit: list[Edge] = field(default_factory=list[Edge])
    back: list[Edge] = field(default_factory=list[Edge])


def _cycle_edges(cycle: dict[Block, None]) -> _CycleEdges:
    edges = _CycleEdges()
    entered: set[Block] = set()
    for block in cycle:
        for edge in predecessors(block):
            if edge.source not in cycle:
                edges.entry.append(edge)
                entered.add(block)
        edges.exit.extend(edge for edge in successor_edges(block) if edge.successor not in cycle)
    for block in cycle:
        edges.back.extend(edge for edge in successor_edges(block) if edge.successor in entered)
    return edges


def _single_entry_block(
    location: LocationAttr,
    edges: Sequence[Edge],
    switch_value: SwitchValue,
    undef_value: UndefValue,
) -> _Multiplexer:
    multiplexer = _Multiplexer.create(
        location, [edge.successor for edge in edges], switch_value, undef_value
    )
    for edge in edges:
        multiplexer.redirect(edge)
    multiplexer.block.add_op(multiplexer.switch(location))
    return multiplexer


def _single_exiting_latch(
    location: LocationAttr,
    back: Sequence[Edge],
    leaving: Sequence[Edge],
    switch_value: SwitchValue,
    undef_value: UndefValue,
    combiner: "_ExitCombiner",
) -> tuple[Block, SSAValue, Block]:
    """Routes every back edge and every exit of a loop through one new block.

    Returns that latch, the value saying whether the loop repeats, and the block the
    loop is left by.
    """
    targets = [edge.successor for edge in (*back, *leaving)]
    multiplexer = _Multiplexer.create(
        location, targets, switch_value, undef_value, extra=[switch_value(0).type]
    )
    latch = multiplexer.block
    leave = Block()
    region = latch.parent
    assert region is not None
    region.insert_block_after(leave, latch)
    header = back[0].successor
    for edge in back:
        multiplexer.redirect(edge, [switch_value(1)])
    for edge in leaving:
        multiplexer.redirect(edge, [switch_value(0)])
    repeats = latch.args[-1]
    latch.add_op(
        _switch(location, repeats, [0], [leave], [()], header, latch.args[: len(header.args)])
    )
    if not leaving:
        # Nothing leaves the loop, so the block after it cannot be reached. Only a
        # func.func can be given a terminator for it: a return of poison.
        holder = region.parent
        if not isinstance(holder, func.FuncOp):
            raise NotStructurable(
                refusal("no-unreachable-terminator", op=holder.name if holder else "")
            )
        poisons = [_located(ub.PoisonOp(kind), location) for kind in holder.function_type.outputs]
        returned = _located(func.ReturnOp(*poisons), location)
        leave.add_ops([*poisons, returned])
        combiner.combine(returned, switch_value)
        return latch, repeats, leave
    leave.add_op(multiplexer.switch(location, excluded=[header]))
    return latch, repeats, leave


def _to_reduce_loop(
    header: Block,
    leave: Block,
    loop: dict[Block, None],
    undef_value: UndefValue,
    dominance: Dominance,
) -> list[SSAValue]:
    """Makes every value the loop computes and the rest of the region reads a loop
    variable, and returns the values the latch passes to the next iteration."""
    (latch_edge,) = predecessors(leave)
    latch = latch_edge.source
    to_header, to_leave = Edge(latch, 0), Edge(latch, 1)
    if to_header.successor is not header:
        to_header, to_leave = to_leave, to_header
    next_iteration = list(to_header.operands)
    for value in next_iteration:
        outside = _add_argument(leave, value.type, _location_of(value))
        to_leave.append(value)
        value.replace_uses_with_if(outside, lambda use: use.operation.parent not in loop)

    latch_arguments = list(latch.args)
    header_arguments = list(header.args)
    region = header.parent
    for block in loop:
        dominated: dict[Block, bool] = {}

        def dominates(
            other: Block, block: Block = block, known: dict[Block, bool] = dominated
        ) -> bool:
            if other not in known:
                known[other] = dominance.dominates(block, other)
            return known[other]

        def carry(value: SSAValue, dominates: Callable[[Block], bool] = dominates) -> None:
            outside: SSAValue | None = None
            for use in tuple(value.uses):
                user = use.operation.parent
                while user is not None and user.parent is not region:
                    user = user.parent.parent.parent if user.parent and user.parent.parent else None
                if user in loop:
                    continue
                if outside is None:
                    location = _location_of(value)
                    outside = _add_argument(leave, value.type, location)
                    _add_argument(header, value.type, location)
                    carried = value
                    sources = predecessors(latch)
                    if _block_of(value) is not latch and any(
                        not dominates(edge.source) for edge in sources
                    ):
                        # Not every path to the latch computes the value.
                        carried = _add_argument(latch, value.type, location)
                        for edge in sources:
                            edge.append(
                                value if dominates(edge.source) else undef_value(value.type)
                            )
                    next_iteration.append(carried)
                    for edge in successor_edges(latch):
                        edge.append(carried)
                use.operation.operands[use.index] = outside

        if block is latch:
            arguments = latch_arguments
        elif block is header:
            arguments = header_arguments
        else:
            arguments = list(block.args)
        for argument in arguments:
            carry(argument)
        for op in block.ops:
            for result in op.results:
                carry(result)

    for edge in predecessors(header):
        if edge.source is not latch:
            missing = header.args[len(edge.operands) :]
            edge.append(*(undef_value(argument.type) for argument in missing))
    return next_iteration


def _block_of(value: SSAValue) -> Block | None:
    owner = value.owner
    return owner if isinstance(owner, Block) else owner.parent


def _location_of(value: SSAValue) -> LocationAttr:
    owner = value.owner
    holder = value if isinstance(owner, Block) else owner
    located: LocationAttr = holder.location  # ty: ignore[missing-union-attribute]
    return located


def _while(
    location: LocationAttr,
    initial: Sequence[SSAValue],
    condition: SSAValue,
    next_iteration: Sequence[SSAValue],
    body: Region,
) -> scf.WhileOp:
    """A do-while loop: the whole body is the `before` region and `after` does nothing."""
    kinds = [value.type for value in initial]
    after = Block(arg_types=kinds)
    for argument in after.args:
        argument.location = location
    after.add_op(_located(scf.YieldOp(*after.args), location))
    loop = _located(scf.WhileOp(initial, kinds, body, Region(after)), location)
    latch = body.last_block
    assert latch is not None
    truncated = _located(arith.TruncIOp(condition, i1), location)
    latch.add_ops(
        [truncated, _located(scf.ConditionOp(truncated.result, *next_iteration), location)]
    )
    return loop


def _cycles_to_loops(
    entry: Block,
    switch_value: SwitchValue,
    undef_value: UndefValue,
    dominance: Dominance,
    combiner: _ExitCombiner,
) -> list[Block]:
    """Turns every cycle reachable from `entry` into an `scf.while`.

    Returns the first block of each loop body, which still has to be lifted itself.
    """
    bodies: list[Block] = []
    components = _components(entry)
    current = next(components, None)
    while current is not None:
        blocks, has_cycle = current
        # The next component is found before this one is rewritten, as LLVM finds it.
        current = next(components, None)
        if not has_cycle:
            continue
        cycle = dict.fromkeys(blocks)
        edges = _cycle_edges(cycle)
        header = edges.entry[0].successor
        if len(edges.entry) > 1:
            header = _single_entry_block(
                _terminator(header).location, [*edges.entry, *edges.back], switch_value, undef_value
            ).block
        cycle[header] = None
        latch, repeats, leave = _single_exiting_latch(
            _terminator(edges.back[0].source).location,
            edges.back,
            edges.exit,
            switch_value,
            undef_value,
            combiner,
        )
        cycle[latch] = None
        next_iteration = _to_reduce_loop(header, leave, cycle, undef_value, dominance)

        region = entry.parent
        assert region is not None
        parent = Block()
        region.insert_block_before(parent, header)
        _add_arguments_from(parent, header)
        body = Region()
        for block in (header, *(b for b in cycle if b is not latch and b is not header), latch):
            region.detach_block(block)
            body.add_block(block)
        old_terminator = _terminator(latch)
        old_terminator.detach()
        loop = _while(old_terminator.location, parent.args, repeats, next_iteration, body)
        parent.add_op(loop)
        old_terminator.erase()
        bodies.append(header)

        for old, new in zip(leave.args, loop.results, strict=False):
            old.replace_all_uses_with(new)
        for use in tuple(header.uses):
            use.operation.successors[use.index] = parent
        _splice(parent, leave)
    return bodies


def _splice(block: Block, emptied: Block) -> None:
    """Moves every op of `emptied` to the end of `block` and erases `emptied`."""
    for op in tuple(emptied.ops):
        op.detach()
        block.add_op(op)
    region = emptied.parent
    assert region is not None
    region.detach_block(emptied)
    emptied.erase()


def _branch_region_op(
    terminator: Operation, result_types: Sequence[Attribute], regions: list[Region]
) -> list[Operation]:
    """The `scf` op for a branch whose arms are `regions`, after anything it needs."""
    location = terminator.location
    match terminator:
        case cf.ConditionalBranchOp():
            then, otherwise = regions
            return [_located(scf.IfOp(terminator.cond, result_types, then, otherwise), location)]
        case cf.SwitchOp():
            index = _located(
                IndexCastUIOp.build(operands=[terminator.flag], result_types=[IndexType()]),
                location,
            )
            values = terminator.case_values
            cases = list(values.get_values()) if values is not None else []
            default, *arms = regions
            switch = scf.IndexSwitchOp(
                index.result, DenseArrayBase.from_list(i64, cases), default, arms, result_types
            )
            return [index, _located(switch, location)]
        case _:
            raise NotStructurable(refusal("unknown-branch", op=terminator.name))


def _single_exit_branch_region(
    blocks: Sequence[Block],
    continuation: Block,
    empty_blocks: list[tuple[Block, Sequence[SSAValue]]],
    arm: Region,
) -> None:
    """Moves one arm of a branch into `arm`, with one edge left to the continuation."""
    single_exit: Block | None = None
    first: Edge | None = None
    region = blocks[0].parent
    assert region is not None
    for block in blocks:
        for edge in successor_edges(block):
            if edge.successor is not continuation:
                continue
            if first is None:
                first = edge
                continue
            if single_exit is None:
                single_exit = Block()
                _add_arguments_from(single_exit, continuation)
                first.set_successor(single_exit)
                empty_blocks.append((single_exit, single_exit.args))
            edge.set_successor(single_exit)
        region.detach_block(block)
        arm.add_block(block)
    if single_exit is not None:
        arm.add_block(single_exit)


def _branches_to_structured(
    entry: Block,
    switch_value: SwitchValue,
    undef_value: UndefValue,
    dominance: Dominance,
) -> list[Block]:
    """Turns the branch that ends `entry` into an `scf` op, when its arms meet again.

    Returns the blocks that start a region still to be lifted.
    """
    following = successors(entry)
    if not following:
        return []
    if len(following) == 1:
        (only,) = following
        for old, new in zip(only.args, Edge(entry, 0).operands, strict=False):
            old.replace_all_uses_with(new)
        _erase(_terminator(entry))
        _splice(entry, only)
        return [entry]

    not_continuation: set[Block] = {entry}
    arms: list[list[Block]] = [[] for _ in following]
    for arm, successor in zip(arms, following, strict=True):
        edges = predecessors(successor)
        if len(edges) != 1 or edges[0].source is not entry:
            continue
        region = successor.parent
        assert region is not None
        arm.extend(dominance.tree(region).subtree(successor))
        not_continuation.update(arm)

    continuation_edges: list[Edge] = []
    post_dominates = True
    no_continuation_edge = True
    for entry_edge, arm in zip(successor_edges(entry), arms, strict=True):
        if not arm:
            continuation_edges.append(entry_edge)
            no_continuation_edge = False
            continue
        for block in arm:
            if not successors(block):
                post_dominates = False
                continuation_edges.extend(predecessors(block))
                continue
            for edge in successor_edges(block):
                if edge.successor not in not_continuation:
                    continuation_edges.append(edge)
                    no_continuation_edge = False
    if no_continuation_edge:
        return list(following)

    targets = {edge.successor for edge in continuation_edges}
    continuation = next(iter(targets)) if len(targets) == 1 else None
    if continuation is None or not post_dominates:
        continuation = _single_entry_block(
            _terminator(continuation_edges[0].source).location,
            continuation_edges,
            switch_value,
            undef_value,
        ).block
    region = entry.parent
    assert region is not None
    if not post_dominates:
        dominance.invalidate(region)
        return [entry]

    to_lift: list[Block] = []
    empty_blocks: list[tuple[Block, Sequence[SSAValue]]] = []
    regions = [Region() for _ in arms]
    for arm, entry_edge, arm_region in zip(arms, successor_edges(entry), regions, strict=True):
        if not arm:
            empty = Block()
            empty_blocks.append((empty, entry_edge.operands))
            arm_region.add_block(empty)
            continue
        _single_exit_branch_region(arm, continuation, empty_blocks, arm_region)
        first = arm_region.first_block
        assert first is not None
        for old, new in zip(first.args, entry_edge.operands, strict=False):
            old.replace_all_uses_with(new)
        for argument in reversed(first.args):
            first.erase_arg(argument)
        to_lift.append(first)

    terminator = _terminator(entry)
    made = _branch_region_op(terminator, [argument.type for argument in continuation.args], regions)
    entry.insert_ops_before(made, terminator)
    structured = made[-1]
    _erase(terminator)

    for block, values in empty_blocks:
        block.add_op(_located(scf.YieldOp(*values), structured.location))
    for use in tuple(continuation.uses):
        user = use.operation
        source = user.parent
        assert source is not None
        source.insert_op_before(
            _located(scf.YieldOp(*Edge(source, 0).operands), user.location), user
        )
        _erase(user)
    for old, new in zip(continuation.args, structured.results, strict=False):
        old.replace_all_uses_with(new)
    _splice(entry, continuation)
    to_lift.append(entry)
    return to_lift


def _check_preconditions(region: Region, effectful: tuple[type[Operation], ...]) -> None:
    entry = region.first_block
    assert entry is not None
    reachable: set[Block] = set()
    stack = [entry]
    while stack:
        block = stack.pop()
        if block not in reachable:
            reachable.add(block)
            stack.extend(successors(block))
    for block in region.blocks:
        if block not in reachable:
            first = block.first_op
            raise NotStructurable(refusal("unreachable-blocks", op=first.name if first else ""))
    # MLIR walks nested regions before the op that holds them.
    for op in region.walk(reverse=False, region_first=True):
        if not op.successors:
            continue
        if isinstance(op, effectful):
            raise NotStructurable(refusal("effectful-terminator", op=op.name))
        if not isinstance(op, _BRANCHES):
            raise NotStructurable(refusal("non-branch-terminator", op=op.name))
    for block in region.blocks:
        terminator = _terminator(block)
        if len(terminator.successors) > 1 and not isinstance(
            terminator, cf.ConditionalBranchOp | cf.SwitchOp
        ):
            raise NotStructurable(refusal("unknown-terminator", op=terminator.name))


def lift(
    region: Region,
    dominance: Dominance,
    location: LocationAttr,
    effectful: tuple[type[Operation], ...] = (),
) -> bool:
    """Lifts the control flow of `region` to structured ops; False if it had none.

    `location` is given to the constants the transformation adds, and `effectful`
    names the branch ops with side effects, which make a region not structurable.
    """
    entry = region.first_block
    if entry is None or entry.next_block is None:
        return False
    _check_preconditions(region, effectful)

    # Both kinds of constant go to the very start of the region, newest first.
    undefined: dict[Attribute, SSAValue] = {}

    def at_start(op: Operation) -> None:
        first = entry.first_op
        if first is None:
            entry.add_op(op)
        else:
            entry.insert_op_before(op, first)

    def undef_value(kind: Attribute) -> SSAValue:
        if kind not in undefined:
            made = _located(ub.PoisonOp(kind), location)
            at_start(made)
            undefined[kind] = made.results[0]
        return undefined[kind]

    switch_values: dict[int, SSAValue] = {}

    def switch_value(value: int) -> SSAValue:
        if value not in switch_values:
            made = _located(arith.ConstantOp.from_int_and_width(value, 32), location)
            at_start(made)
            switch_values[value] = made.result
        return switch_values[value]

    combiner = _ExitCombiner(region)
    block: Block | None = entry
    while block is not None:  # the blocks the combiner adds are visited too
        if not successors(block):
            combiner.combine(_terminator(block), switch_value)
        block = block.next_block
    dominance.invalidate(region)

    work = [entry]
    while work:
        current = work.pop()
        bodies = _cycles_to_loops(current, switch_value, undef_value, dominance, combiner)
        work.extend(bodies)
        if bodies:
            holder = current.parent
            assert holder is not None
            dominance.invalidate(holder)
        work.extend(_branches_to_structured(current, switch_value, undef_value, dominance))
    return True
