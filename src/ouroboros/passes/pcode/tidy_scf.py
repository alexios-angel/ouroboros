"""Clears away the bookkeeping that lifting to structured control flow leaves.

The lifting gives every way out of a loop or branch a number and a flag, and
hands back a value from every arm even where one arm has none to give. Most of
that is never read. What is left after it is removed reads like the source.
"""

from __future__ import annotations

from collections.abc import Sequence

from xdsl.dialects import arith, scf, ub
from xdsl.dialects.builtin import i1
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.dialects.pcode import ConstOp
from ouroboros.passes.graph.simplify_regions import run_region_dce

Branching = scf.IfOp | scf.IndexSwitchOp


def _yield(region: Region) -> scf.YieldOp:
    block = region.blocks.last
    assert block is not None and isinstance(block.last_op, scf.YieldOp)
    return block.last_op


def _replace(old: Operation, new: Operation, results: Sequence[SSAValue | None]) -> None:
    block = old.parent
    assert block is not None
    block.insert_op_before(new, old)
    for value, by in zip(old.results, results, strict=True):
        if by is not None:
            value.replace_all_uses_with(by)
    block.erase_op(old)


def keep_results(op: Branching, keep: list[int]) -> Operation:
    """Rebuild a branch so that it hands back only the results numbered in `keep`."""
    kinds = [op.results[index].type for index in keep]
    regions = [op.detach_region(region) for region in tuple(op.regions)]
    for region in regions:
        old = _yield(region)
        block = old.parent
        assert block is not None
        block.insert_op_before(scf.YieldOp(*(old.operands[index] for index in keep)), old)
        block.erase_op(old)
    if isinstance(op, scf.IfOp):
        made: Operation = scf.IfOp(op.cond, kinds, regions[0], regions[1])
    else:
        made = scf.IndexSwitchOp(op.arg, op.cases, regions[0], regions[1:], kinds)
    made.attributes.update(op.attributes)
    by: list[SSAValue | None] = [None] * len(op.results)
    for position, index in enumerate(keep):
        by[index] = made.results[position]
    _replace(op, made, by)
    return made


def _outside(value: SSAValue, op: Operation) -> bool:
    """Whether a value is made outside `op`, so that it can be read after it."""
    owner = value.owner
    return not (owner is op or (isinstance(owner, Operation | Block) and op.is_ancestor(owner)))


def _is_poison(value: SSAValue) -> bool:
    return isinstance(value.owner, ub.PoisonOp)


def _only_yields(region: Region) -> bool:
    block = region.blocks.first
    return block is not None and block.next_block is None and block.first_op is block.last_op


def tidy_branch(op: Branching) -> bool:
    changed = False
    yields = [_yield(region) for region in op.regions]
    for index, result in enumerate(op.results):
        if not result.uses:
            continue
        given = [y.operands[index] for y in yields]
        real = {value for value in given if not _is_poison(value)}
        # One value from every arm that has one, and it can be read from here.
        if len(real) == 1 and _outside(next(iter(real)), op):
            result.replace_all_uses_with(next(iter(real)))
            changed = True
        elif not real:
            result.replace_all_uses_with(given[0])
            changed = True
    if isinstance(op, scf.IfOp):
        changed |= _flags(op, yields)
    keep = [index for index, result in enumerate(op.results) if result.uses]
    left: Operation = op
    if len(keep) < len(op.results):
        left = keep_results(op, keep)
        changed = True
    if not left.results and all(_only_yields(region) for region in left.regions):
        block = left.parent
        assert block is not None
        block.erase_op(left)
        changed = True
    return changed


def _constant(value: SSAValue) -> int | None:
    owner = value.owner
    if isinstance(owner, arith.ConstantOp):
        number = getattr(owner.value, "value", None)
        return getattr(number, "data", None)
    return None


def _flags(op: scf.IfOp, yields: list[scf.YieldOp]) -> bool:
    """A flag that is one in one arm and zero in the other is the condition itself."""
    changed = False
    for index, result in enumerate(op.results):
        then, otherwise = _constant(yields[0].operands[index]), _constant(yields[1].operands[index])
        if then is None or otherwise is None or {then, otherwise} != {0, 1}:
            continue
        for use in tuple(result.uses):
            user = use.operation
            if not isinstance(user, arith.TruncIOp) or user.result.type != i1:
                continue
            block = op.parent
            assert block is not None
            flag = op.cond
            if then == 0:
                true = arith.ConstantOp.from_int_and_width(1, 1)
                inverse = arith.XOrIOp(op.cond, true.result)
                block.insert_ops_before([true, inverse], op)
                flag = inverse.result
            user.result.replace_all_uses_with(flag)
            changed = True
    return changed


def tidy_while(op: scf.WhileOp) -> bool:
    """Drop the values a loop carries round that nothing reads."""
    before = op.before_region.blocks.first
    after = op.after_region.blocks.first
    assert before is not None and after is not None
    condition = before.last_op
    assert isinstance(condition, scf.ConditionOp)
    forward = after.last_op
    assert isinstance(forward, scf.YieldOp)
    count = len(op.arguments)
    passed = condition.operands[1:]

    carried, returned = before.args, after.args

    def dead(index: int) -> bool:
        if op.results[index].uses:
            return False
        if not returned[index].uses and not carried[index].uses:
            return True
        # The value goes round only to be handed round again, in its own place:
        # handed on in another place, it is what that place reads.
        return all(
            use.operation is forward and use.index == index for use in returned[index].uses
        ) and all(
            use.operation is condition and use.index == index + 1 for use in carried[index].uses
        )

    # Dropping a result must not move what the remaining results are tied to,
    # so only the carried values and results at the same position go together.
    if len(op.results) != count or len(passed) != len(op.results):
        return False
    if len(forward.operands) != count:
        return False
    # Two places handed the same value each turn, one of them never read
    # inside the loop: its result is the other's.
    for index in range(count):
        for other in range(index):
            if (
                passed[index] is passed[other]
                and not carried[index].uses
                and not returned[index].uses
                and op.results[index].uses
            ):
                op.results[index].replace_all_uses_with(op.results[other])
    drop = [index for index in range(count) if dead(index)]
    # A value handed round from one carried place to another keeps both alive.
    drop = [
        index
        for index in drop
        if not after.args[index].uses or forward.operands[index] is after.args[index]
    ]
    if not drop:
        return False
    keep = [index for index in range(count) if index not in drop]
    block = op.parent
    assert block is not None
    before.insert_op_before(
        scf.ConditionOp(condition.operands[0], *(passed[index] for index in keep)), condition
    )
    before.erase_op(condition)
    after.insert_op_before(scf.YieldOp(*(forward.operands[index] for index in keep)), forward)
    after.erase_op(forward)
    for index in reversed(drop):
        before.erase_arg(before.args[index])
        after.erase_arg(after.args[index])
    regions = [op.detach_region(region) for region in tuple(op.regions)]
    made = scf.WhileOp(
        [op.arguments[index] for index in keep],
        [op.results[index].type for index in keep],
        regions[0],
        regions[1],
    )
    by: list[SSAValue | None] = [None] * count
    for position, index in enumerate(keep):
        by[index] = made.results[position]
    _replace(op, made, by)
    return True


def forward_loop_values(op: scf.WhileOp) -> bool:
    """Let the work of a loop, and what follows it, read directly what the
    test only hands on: a value from outside the loop, or a constant."""
    before, after = op.before_region.blocks.first, op.after_region.blocks.first
    assert before is not None and after is not None
    closing = before.last_op
    if not isinstance(closing, scf.ConditionOp):
        return False
    changed = False
    for index, handed in enumerate(closing.operands[1:]):
        owner = handed.owner
        targets = [t for t in (after.args[index], op.results[index]) if t.uses]
        if not targets:
            continue
        if isinstance(owner, ConstOp):
            for target in targets:
                copy = owner.clone()
                if target is op.results[index]:
                    home = op.parent_block()
                    assert home is not None
                    home.insert_op_after(copy, op)
                else:
                    after.insert_op_before(copy, after.first_op)  # ty: ignore[invalid-argument-type]
                target.replace_all_uses_with(copy.results[0])
            changed = True
        elif not op.is_ancestor(owner):
            for target in targets:
                target.replace_all_uses_with(handed)
            changed = True
    return changed


def tidy(region: Region) -> None:
    for _ in range(32):
        changed = False
        # Innermost first, so that an outer operation sees its inner ones tidied.
        for op in reversed(tuple(region.walk())):
            if op.parent is None:
                continue
            if isinstance(op, scf.IfOp | scf.IndexSwitchOp):
                changed |= tidy_branch(op)
            elif isinstance(op, scf.WhileOp):
                changed |= tidy_while(op) or forward_loop_values(op)
        changed |= run_region_dce([region])
        if not changed:
            return
