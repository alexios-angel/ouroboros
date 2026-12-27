"""Control-flow cleanups of a region, as MLIR's `simplifyRegions` does them.

Four steps, in MLIR's order: erase blocks nothing reaches, erase operations and
block arguments nothing live reads, merge blocks that do the same thing, and drop
block arguments that receive one value from every predecessor.

Port of mlir/lib/Transforms/Utils/RegionUtils.cpp. The order of work is MLIR's,
because the lifted function is compared with what MLIR leaves.

Copied from ctcompile (compile-time-browser), where it is
ctcompile/python/ctcompile/passes/lift_to_scf/simplify_regions.py, with the
parts for its JavaScript dialect taken out.
"""

from collections.abc import Callable, Iterator, Sequence
from typing import cast

from xdsl.dialects import cf
from xdsl.ir import Block, BlockArgument, Operation, OpResult, Region, SSAValue, Use
from xdsl.traits import (
    IsTerminator,
    MemoryAllocEffect,
    MemoryEffect,
    MemoryFreeEffect,
    MemoryReadEffect,
    MemoryWriteEffect,
    NoMemoryEffect,
    SymbolOpInterface,
    is_side_effect_free,
)

from ouroboros.passes.graph.dominance import successors
from ouroboros.passes.graph.edges import Edge, predecessors

# What the class of an operation settles of it: how many successors it hands values to
# (one or two for `cf`'s branches, none for anything else), whether it ends a block, and
# whether it is dead once nothing reads it. The last is None where the class leaves its
# effects to the operation. A class's traits never change, so each is asked once a class
# and not once an operation every time a region is cleaned.
_Facts = tuple[int, bool, bool | None]
_FACTS: dict[type[Operation], _Facts] = {}
# The effect traits that say the same of every operation, by the function that answers.
_SAME_FOR_ALL = frozenset(
    trait.get_effects.__func__
    for trait in (
        NoMemoryEffect,
        MemoryReadEffect,
        MemoryWriteEffect,
        MemoryAllocEffect,
        MemoryFreeEffect,
    )
)


def _learn(op: Operation) -> _Facts:
    kind = type(op)
    hands = 1 if isinstance(op, cf.BranchOp) else 2 if isinstance(op, cf.ConditionalBranchOp) else 0
    ends = kind.has_trait(IsTerminator)
    dead: bool | None = False
    if not ends and not kind.has_trait(SymbolOpInterface):
        answers = {
            type(trait).get_effects.__func__ for trait in kind.get_traits_of_type(MemoryEffect)
        }
        # With no effect trait at all the effects are unknown, and that too is the same
        # for every operation of the class.
        dead = is_side_effect_free(op) if answers <= _SAME_FOR_ALL else None
    found = (hands, ends, dead)
    _FACTS[kind] = found
    return found


def successor_operands(branch: Operation) -> tuple[Sequence[SSAValue], ...] | None:
    """The operands a branch hands each successor, or None if `branch` is not one."""
    hands = (_FACTS.get(type(branch)) or _learn(branch))[0]
    if hands == 1:
        return (cast("cf.BranchOp", branch).arguments,)
    if hands == 2:
        split = cast("cf.ConditionalBranchOp", branch)
        return (split.then_arguments, split.else_arguments)
    return None


def fed_argument(use: Use) -> BlockArgument | None:
    """The block argument this use feeds, when the use is a successor operand."""
    forwarded = successor_operands(use.operation)
    if forwarded is None:
        return None
    # The forwarded operands are the last ones of the branch, successor by successor.
    start = len(use.operation.operands) - sum(len(operands) for operands in forwarded)
    for successor, operands in zip(use.operation.successors, forwarded, strict=True):
        if start <= use.index < start + len(operands):
            return successor.args[use.index - start]
        start += len(operands)
    return None


def _is_branch(op: Operation | None) -> bool:
    """Whether the op forwards operands to its successors' arguments."""
    return op is not None and (_FACTS.get(type(op)) or _learn(op))[0] != 0


def post_order(entry: Block) -> Iterator[Block]:
    """The blocks reachable from `entry`, each after the blocks it leads to."""
    seen = {entry}
    stack = [(entry, iter(successors(entry)))]
    while stack:
        block, following = stack[-1]
        for successor in following:
            if successor not in seen:
                seen.add(successor)
                stack.append((successor, iter(successors(successor))))
                break
        else:
            yield block
            stack.pop()


def _nested_regions(block: Block) -> Iterator[Region]:
    for op in block.ops:
        yield from op.regions


def erase_unreachable_blocks(regions: Sequence[Region]) -> bool:
    erased = False
    work = list(regions)
    while work:
        region = work.pop()
        entry = region.first_block
        if entry is None:
            continue
        if entry.next_block is None:
            work.extend(_nested_regions(entry))
            continue
        reachable = set(post_order(entry))
        dead = [block for block in region.blocks if block not in reachable]
        for block in region.blocks:
            if block in reachable:
                work.extend(_nested_regions(block))
        # The dead blocks may use each other's values, so all go before any is erased.
        for block in dead:
            region.detach_block(block)
        for block in dead:
            block.erase(safe_erase=False)
        erased |= bool(dead)
    return erased


def _would_be_trivially_dead(op: Operation) -> bool:
    """Whether the op neither ends a block, nor is a symbol, nor has any effect."""
    dead = (_FACTS.get(type(op)) or _learn(op))[2]
    return is_side_effect_free(op) if dead is None else dead


def is_trivially_dead(op: Operation) -> bool:
    """Whether nothing reads the op's results and it does nothing else."""
    return not any(result.uses for result in op.results) and _would_be_trivially_dead(op)


class _Liveness:
    """The operations and block arguments something with an effect depends on.

    An operation is live when it ends a block, when it does something besides making
    its results, or when something live reads one of them. What a branch hands on to
    a block argument is read only if that argument is live. MLIR finds the set by
    going over the region again and again until nothing more is marked. Here each
    thing, when it is found live, passes the word to what it reads, once. Marking
    only ever adds, so both ways end with the same set.
    """

    def __init__(self, regions: Sequence[Region]) -> None:
        self.ops: set[Operation] = set()
        self.arguments: set[BlockArgument] = set()
        # The blocks that can be reached. A block's arguments can be live by being
        # read, but for those of a region's first block, which nothing hands over.
        self._blocks: dict[Block, bool] = {}
        # Set when deleting takes away an argument nobody reads: see `clean_regions`.
        self.dropped = False
        # What was found live and has not yet passed the word on.
        self._work: list[Operation] = []
        self._waiting: list[BlockArgument] = []
        for region in regions:
            self._roots(region)
        while self._work or self._waiting:
            while self._work:
                self._operation(self._work.pop())
            while self._waiting:
                self._argument(self._waiting.pop())

    def _live(self, op: Operation) -> None:
        if op not in self.ops:
            self.ops.add(op)
            self._work.append(op)

    def _handed(self, argument: BlockArgument) -> None:
        if argument not in self.arguments:
            self.arguments.add(argument)
            self._waiting.append(argument)

    def _roots(self, region: Region) -> None:
        """Mark what is live whatever reads it, in every block that can be reached."""
        entry = region.first_block
        if entry is None:
            return
        for block in post_order(entry):
            self._blocks[block] = block is not entry
            for op in block.ops:
                for nested in op.regions:
                    self._roots(nested)
                hands, ends, dead = _FACTS.get(type(op)) or _learn(op)
                if ends:
                    self._live(op)
                    if not hands:
                        for successor in op.successors:
                            for argument in successor.args:
                                self._handed(argument)
                elif not (is_side_effect_free(op) if dead is None else dead):
                    self._live(op)

    def _read(self, value: SSAValue) -> None:
        """Something live reads `value`."""
        # Nearly every value is an operation's result, which the first test settles.
        made = type(value) is OpResult
        if not made and isinstance(value, BlockArgument):
            if self._blocks.get(value.block):
                self._handed(value)
            return
        assert made or isinstance(value.owner, Operation)
        op = cast("Operation", value.owner)
        if op.parent in self._blocks:
            self._live(op)

    def _operation(self, op: Operation) -> None:
        """A live operation reads its operands, but for those a branch hands on."""
        operands = op.operands
        forwarded = successor_operands(op)
        if forwarded is not None:
            # Those are the last ones of the branch, and wait for the argument each
            # goes to: every branch is found live before the first argument is looked at.
            operands = operands[: len(operands) - sum(map(len, forwarded))]
        for value in operands:
            self._read(value)

    def _argument(self, argument: BlockArgument) -> None:
        """A live argument reads what every live branch into its block hands it."""
        for use in argument.block.uses:
            forwarded = successor_operands(use.operation)
            if forwarded is not None and use.operation in self.ops:
                self._read(forwarded[use.index][argument.index])


def _delete_dead(regions: Sequence[Region], live: _Liveness) -> bool:
    erased = False
    for region in regions:
        entry = region.first_block
        if entry is None:
            continue
        single = entry.next_block is None
        for block in post_order(entry):
            terminator = block.last_op
            if not single and _is_branch(terminator):
                for edge in reversed([Edge(block, i) for i in range(len(successors(block)))]):
                    arguments = edge.successor.args
                    kept = [
                        operand
                        for operand, argument in zip(edge.operands, arguments, strict=True)
                        if argument in live.arguments
                    ]
                    if len(kept) != len(arguments):
                        edge.assign(kept)
            op = block.last_op
            while op is not None:
                previous = op.prev_op
                if op not in live.ops:
                    erased = True
                    block.detach_op(op)
                    op.erase(safe_erase=False)
                else:
                    erased |= _delete_dead(op.regions, live)
                op = previous
        for block in tuple(region.blocks)[1:]:
            for argument in reversed(block.args):
                if argument not in live.arguments:
                    block.erase_arg(argument, safe_erase=False)
                    live.dropped = True
    return erased


def run_region_dce(regions: Sequence[Region]) -> bool:
    return _delete_dead(regions, _Liveness(regions))


def _signature(op: Operation) -> tuple[object, ...]:
    """What two operations share when they differ only in their operands."""
    return (
        op.name,
        tuple(op.attributes.items()),
        tuple(op.properties.items()),
        len(op.regions),
        len(op.successors),
        len(op.operands),
        tuple(op.result_types),
    )


def _block_of(value: SSAValue) -> Block | None:
    owner = value.owner
    return owner if isinstance(owner, Block) else owner.parent


def _used_outside(values: Sequence[SSAValue], block: Block) -> bool:
    return any(use.operation.parent is not block for value in values for use in value.uses)


def _order_in_block(block: Block) -> dict[SSAValue, int]:
    """Each value the block defines, numbered in the order it defines them."""
    values = [*block.args, *(result for op in block.ops for result in op.results)]
    return {value: index for index, value in enumerate(values)}


class _Cluster:
    """A block and the blocks found to do the same thing."""

    def __init__(self, leader: Block) -> None:
        self.leader = leader
        self.order = _order_in_block(leader)
        self.blocks: list[Block] = []
        # (op index, operand index) of each operand that differs between the blocks
        # and so becomes a block argument.
        self.operands: set[tuple[int, int]] = set()

    def add(self, block: Block) -> bool:
        leader = self.leader
        if [a.type for a in leader.args] != [a.type for a in block.args]:
            return False
        order = _order_in_block(block)
        mismatched: list[tuple[int, int]] = []
        left_ops, right_ops = tuple(leader.ops), tuple(block.ops)
        if len(left_ops) != len(right_ops):
            return False
        for op_index, (left, right) in enumerate(zip(left_ops, right_ops, strict=True)):
            if _signature(left) != _signature(right):
                return False
            pairs = zip(left.operands, right.operands, strict=True)
            for operand_index, (ours, theirs) in enumerate(pairs):
                if ours is theirs:
                    continue
                if ours.type != theirs.type:
                    return False
                ours_inside = _block_of(ours) is leader
                if ours_inside != (_block_of(theirs) is block):
                    return False
                if not ours_inside:
                    if not _valid_successor_argument(leader, ours):
                        return False
                    if not _valid_successor_argument(block, theirs):
                        return False
                    mismatched.append((op_index, operand_index))
                elif self.order[ours] != order[theirs]:
                    return False
            if _used_outside(right.results, block) or _used_outside(left.results, leader):
                return False
        self.operands.update(mismatched)
        if block not in self.blocks:
            self.blocks.append(block)
        return True

    def merge(self) -> bool:
        if not self.blocks:
            return False
        leader = self.leader
        members = [leader, *self.blocks]
        if self.operands:
            if not all(
                _is_branch(edge.source.last_op) for b in members for edge in predecessors(b)
            ):
                return False
            old_count = len(leader.args)
            ops = [tuple(block.ops) for block in members]
            new_arguments: list[list[SSAValue]] = [[] for _ in members]
            for op_index, operand_index in sorted(self.operands):
                for member, values in enumerate(new_arguments):
                    op = ops[member][op_index]
                    value = op.operands[operand_index]
                    values.append(value)
                    if member == 0:
                        location = (
                            value.location
                            if isinstance(value, BlockArgument)
                            else value.owner.location
                        )
                        op.operands[operand_index] = leader.insert_arg(
                            value.type, len(leader.args), location
                        )
            new_arguments = _prune_redundant(new_arguments, old_count, leader)
            for block, values in zip(members, new_arguments, strict=True):
                for edge in predecessors(block):
                    edge.append(*values)
        for block in self.blocks:
            for use in tuple(block.uses):
                use.operation.successors[use.index] = leader
            region = block.parent
            assert region is not None
            region.detach_block(block)
            block.erase(safe_erase=False)
        return True


def _valid_successor_argument(block: Block, operand: SSAValue) -> bool:
    """False for a value a predecessor's terminator makes, which cannot be forwarded."""
    home = _block_of(operand)
    if home is None or operand.owner is not home.last_op:
        return True
    return all(edge.source is not home for edge in predecessors(block))


def _prune_redundant(
    new_arguments: list[list[SSAValue]], old_count: int, block: Block
) -> list[list[SSAValue]]:
    """Folds two new arguments into one when every block passes them the same value."""
    if not new_arguments:
        return new_arguments
    first = new_arguments[0]
    first_index: dict[SSAValue, int] = {}
    for index, value in enumerate(first):
        first_index.setdefault(value, index)
    replacement: dict[int, int] = {}
    for index, value in enumerate(first):
        earlier = first_index[value]
        if earlier != index and all(row[earlier] is row[index] for row in new_arguments[1:]):
            replacement[index] = earlier
    pruned = [
        [value for index, value in enumerate(row) if index not in replacement]
        for row in new_arguments
    ]
    arguments = block.args
    for index, earlier in replacement.items():
        arguments[old_count + index].replace_all_uses_with(arguments[old_count + earlier])
    for index in sorted(replacement, reverse=True):
        block.erase_arg(arguments[old_count + index])
    return pruned


def _merge_identical_blocks_in(region: Region) -> bool:
    entry = region.first_block
    if entry is None or entry.next_block is None:
        return False
    # Blocks can only be merged when they branch to the same places.
    # ponytail: MLIR walks these groups in the order of a pointer-keyed hash table;
    # here they go in the order their first block appears. The groups do not share
    # blocks, so the result is the same unless one merge changes another group's ops.
    groups: dict[tuple[int, ...], list[Block]] = {}
    for block in tuple(region.blocks)[1:]:
        groups.setdefault(tuple(id(s) for s in successors(block)), []).append(block)
    merged = False
    for blocks in groups.values():
        if len(blocks) == 1:
            continue
        clusters: list[_Cluster] = []
        for block in blocks:
            if any(region.blocks for op in block.ops for region in op.regions):
                continue
            if _used_outside(block.args, block):
                continue
            if not any(cluster.add(block) for cluster in clusters):
                clusters.append(_Cluster(block))
        for cluster in clusters:
            merged |= cluster.merge()
    return merged


def _for_each_region(
    regions: Sequence[Region], step: Callable[[Region], bool], *, repeat: bool
) -> bool:
    """Runs `step` on the regions and everything nested in them, as MLIR's worklist does."""
    work = dict.fromkeys(map(id, regions))
    by_id = {id(region): region for region in regions}
    changed = False
    while work:
        key = next(reversed(work))
        del work[key]
        region = by_id[key]
        if step(region):
            changed = True
            if repeat:
                work[key] = None
        for block in region.blocks:
            for nested in _nested_regions(block):
                by_id[id(nested)] = nested
                work.setdefault(id(nested))
    return changed


def drop_redundant_arguments(region: Region) -> bool:
    """Drop what every way to a block hands it alike, and what blocks hand one another in a
    circle that only one value enters, as a loop does with what it leaves as it is."""
    fed: dict[SSAValue, list[SSAValue]] = {}
    for block in region.blocks:
        edges = predecessors(block)
        if block.args and edges and all(_is_branch(edge.source.last_op) for edge in edges):
            handed = [edge.operands for edge in edges]
            fed.update((one, [each[one.index] for each in handed]) for one in block.args)
    same = _one_value(fed)
    redundant = [one for one, value in same.items() if value is not one]
    for argument in redundant:
        argument.replace_all_uses_with(same[argument])
    for argument in redundant:
        assert isinstance(argument, BlockArgument)
        erase_argument(argument)
    return bool(redundant)


def _one_value(fed: dict[SSAValue, list[SSAValue]]) -> dict[SSAValue, SSAValue]:
    """The one value each argument has on every way to it, by what it is handed: itself where
    there are more. One that nothing is handed yet is taken to be like the others."""
    # ponytail: an argument may be given up for a value that was still being followed. It
    # then stays, which is right but no shorter. Begin again at each one found to have more.
    same: dict[SSAValue, SSAValue] = {}
    while _followed(same, fed):
        pass
    return same


def _followed(same: dict[SSAValue, SSAValue], fed: dict[SSAValue, list[SSAValue]]) -> bool:
    """Go over the arguments once, by what is known of each so far; whether more is known."""
    changed = False
    for argument, handed in fed.items():
        known = {same.get(one, one) for one in handed if one in same or one not in fed}
        value = next(iter(known)) if len(known) == 1 else argument
        if known and same.get(argument) not in (argument, value):
            same[argument] = value
            changed = True
    return changed


def erase_argument(argument: BlockArgument) -> None:
    """Take an argument that nothing reads from its block, and what each way hands on for it."""
    block, index = argument.block, argument.index
    block.erase_arg(argument)
    for edge in predecessors(block):
        operands = list(edge.operands)
        del operands[index]
        edge.assign(operands)


def clean_regions(regions: Sequence[Region]) -> tuple[bool, bool]:
    """Drop what cannot run or is never read, and merge blocks that do the same.

    Gives two answers. The first is whether anything changed, counted as MLIR counts
    it: an argument nobody read may go without counting, as long as no operation went
    with it. The second is whether that happened. A caller that goes round until
    nothing changes wants the first; one that needs to know the regions are exactly
    as it handed them over wants both to be false.
    """
    changed = erase_unreachable_blocks(regions)
    live = _Liveness(regions)
    changed |= _delete_dead(regions, live)
    changed |= _for_each_region(regions, _merge_identical_blocks_in, repeat=True)
    changed |= _for_each_region(regions, drop_redundant_arguments, repeat=False)
    return changed, live.dropped and not changed


def simplify_regions(regions: Sequence[Region]) -> bool:
    return clean_regions(regions)[0]
