"""Decides which values share one C variable.

Structured control flow hands values on at fixed points: a loop's carried
values at the end of each turn, a branch's results at the end of each arm.
Each such hand-over would be a copy in C. Where the value handed over is
itself only made to be handed over, and its target is not read in between,
both can be one variable and the copy disappears.

Values that share a variable are given the same `name_hint`, which is how the
emitter learns of it.
"""

from __future__ import annotations

from typing import cast

from xdsl.dialects import scf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.dialects.pcode import fits
from ouroboros.passes.context import FunctionContext, body_of, ops_of

Branching = scf.IfOp | scf.IndexSwitchOp
PREFIX = "m"
_IS_LOOP = fits(scf.WhileOp)
_IS_BRANCHING = fits(Branching)


class _Groups:
    """Sets of values that are one variable."""

    def __init__(self) -> None:
        # Every value met, in the order they were met: the variables are numbered in it.
        self.parent: dict[SSAValue, SSAValue] = {}
        # The values of each set, under the one that stands for it.
        self.held: dict[SSAValue, list[SSAValue]] = {}

    def find(self, value: SSAValue) -> SSAValue:
        if value not in self.parent:
            self.parent[value] = value
            self.held[value] = [value]
            return value
        while self.parent[value] is not value:
            self.parent[value] = self.parent[self.parent[value]]
            value = self.parent[value]
        return value

    def join(self, a: SSAValue, b: SSAValue) -> None:
        # The second is looked up first, and so met first where both are new.
        onto = self.find(b)
        gone = self.find(a)
        if gone is not onto:
            self.parent[gone] = onto
            self.held[onto] += self.held.pop(gone)

    def members(self, value: SSAValue) -> list[SSAValue]:
        """The values that are one variable with `value`, in no order to rely on."""
        return self.held[self.find(value)]


def identity_loop(op: scf.WhileOp) -> tuple[Block, scf.ConditionOp] | None:
    """The body and closing condition of a loop whose second region only hands values back."""
    before, after = op.before_region.blocks.first, op.after_region.blocks.first
    assert before is not None and after is not None
    condition, forward = before.last_op, after.first_op
    if not isinstance(condition, scf.ConditionOp) or not isinstance(forward, scf.YieldOp):
        return None
    count = len(op.arguments)
    if tuple(forward.operands) != tuple(after.args) or len(op.results) != count:
        return None
    return (before, condition) if len(condition.operands) == count + 1 else None


def _reads(op: Operation, values: set[SSAValue]) -> bool:
    return any(operand in values for inner in op.walk() for operand in inner.operands)


def _derived(groups: _Groups, target: SSAValue) -> set[SSAValue]:
    """The variable's values and everything worked out from them."""
    found: set[SSAValue] = set()
    work = list(groups.members(target))
    while work:
        value = work.pop()
        if value in found:
            continue
        found.add(value)
        for use in value.uses:
            work.extend(use.operation.results)
    return found


def absorb(
    groups: _Groups,
    source: SSAValue,
    target: SSAValue,
    consumer: Operation,
) -> None:
    """Make `source` the variable `target`, which `consumer` copies it to, if that is safe."""
    made = source.owner
    if not isinstance(made, Branching) or made.parent is not consumer.parent:
        return
    if len(list(source.uses)) != 1 or groups.find(source) is not source:
        return
    # From the branch to the copy nothing may read the target, or anything
    # worked out from it: the branch writes it early.
    stale = _derived(groups, target) - {source}
    following = made.next_op
    while following is not None and following is not consumer:
        if _reads(following, stale):
            return
        following = following.next_op
    if any(operand in stale for operand in consumer.operands):
        return
    groups.join(source, target)
    position = made.results.index(source)
    for region in made.regions:
        block = region.blocks.last
        assert block is not None and block.last_op is not None
        absorb(groups, block.last_op.operands[position], target, block.last_op)


def merge(region: Region) -> None:
    groups = _Groups()
    ops = ops_of(region)
    loops = [cast(scf.WhileOp, op) for op in ops if _IS_LOOP(type(op))]
    for op in loops:
        before, after = op.before_region.blocks.first, op.after_region.blocks.first
        assert before is not None and after is not None and before.last_op is not None
        if identity_loop(op) is not None:
            for result, carried, back in zip(op.results, before.args, after.args, strict=True):
                groups.join(result, carried)
                groups.join(back, carried)
            continue
        # A loop that tests first. What the test hands on unchanged is still
        # the same variable in the work and after the loop.
        for index, handed in enumerate(before.last_op.operands[1:]):
            made = handed.owner
            # A value the test works out is one variable, read on both sides of it.
            if made is before or (isinstance(made, Operation) and made.parent is before):
                groups.join(after.args[index], handed)
                groups.join(op.results[index], handed)
            else:
                groups.find(after.args[index])
                groups.find(op.results[index])
    for op in loops:
        before, after = op.before_region.blocks.first, op.after_region.blocks.first
        assert before is not None and after is not None
        closing = before.last_op if identity_loop(op) is not None else after.last_op
        assert closing is not None
        handed = closing.operands[1:] if isinstance(closing, scf.ConditionOp) else closing.operands
        for carried, value in zip(before.args, handed, strict=True):
            absorb(groups, value, carried, closing)
    for op in ops:
        if _IS_BRANCHING(type(op)):
            for inner in op.regions:
                block = inner.blocks.last
                assert block is not None and block.last_op is not None
                for result, handed in zip(op.results, block.last_op.operands, strict=True):
                    absorb(groups, handed, result, block.last_op)
    names: dict[SSAValue, str] = {}
    for value in groups.parent:
        root = groups.find(value)
        if root not in names:
            names[root] = f"{PREFIX}{len(names) + 1}"
        value.name_hint = names[root]


@register_pass
class Merge:
    name = "merge"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        merge(body_of(module))
