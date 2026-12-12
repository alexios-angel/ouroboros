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

from dataclasses import dataclass

from xdsl.dialects import arith, scf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.core.registry import register_pass
from ouroboros.passes.context import FunctionContext, body_of

Branching = scf.IfOp | scf.IndexSwitchOp
PREFIX = "m"


class _Groups:
    """Sets of values that are one variable."""

    def __init__(self) -> None:
        self.parent: dict[SSAValue, SSAValue] = {}

    def find(self, value: SSAValue) -> SSAValue:
        while self.parent.setdefault(value, value) is not value:
            self.parent[value] = self.parent[self.parent[value]]
            value = self.parent[value]
        return value

    def join(self, a: SSAValue, b: SSAValue) -> None:
        self.parent[self.find(a)] = self.find(b)

    def members(self, value: SSAValue) -> list[SSAValue]:
        root = self.find(value)
        return [other for other in self.parent if self.find(other) is root]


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


@dataclass(slots=True)
class LoopShape:
    """A loop that tests before it works: `while (test) { work }`.

    Lifting writes every loop as do-while. One whose last step is a branch on
    the very condition the loop goes round on is a loop that tests first: one
    arm of the branch is the work, the other is what happens on the way out.
    """

    branch: scf.IfOp
    going: Region
    leaving: Region
    # Results that are only read after the loop and are handed the value some
    # carried place had at the start of the turn: on the way out that place
    # still has it. By position, the place.
    alias: dict[int, int]
    # Results only read after the loop that are handed a value worked out
    # before the branch.
    early: list[int]
    # Places handed what another place held at the start of the turn, and not
    # read after the loop: plain copies at the end of the work.
    late: list[int]


def loop_shape(op: scf.WhileOp) -> LoopShape | None:
    found = identity_loop(op)
    if found is None:
        return None
    before, condition = found
    branch = condition.prev_op
    if not isinstance(branch, scf.IfOp):
        return None
    flag = condition.operands[0]
    if flag is branch.cond:
        going, leaving = branch.true_region, branch.false_region
    elif isinstance(flag.owner, arith.XOrIOp) and flag.owner.operands[0] is branch.cond:
        going, leaving = branch.false_region, branch.true_region
    else:
        return None
    alias: dict[int, int] = {}
    early: list[int] = []
    late: list[int] = []
    carried: list[SSAValue] = list(before.args)
    for index, handed in enumerate(condition.operands[1:]):
        if handed.owner is branch or handed is carried[index]:
            continue
        if carried[index].uses:
            if handed not in carried or op.results[index].uses:
                return None
            late.append(index)
        elif handed in carried:
            alias[index] = carried.index(handed)
        elif isinstance(handed.owner, Operation) and branch.is_ancestor(handed.owner):
            return None
        else:
            early.append(index)
    return LoopShape(branch, going, leaving, alias, early, late)


def _reads(op: Operation, values: set[SSAValue]) -> bool:
    return any(operand in values for inner in op.walk() for operand in inner.operands)


def _derived(groups: _Groups, target: SSAValue) -> set[SSAValue]:
    """The variable's values and everything worked out from them."""
    found: set[SSAValue] = set()
    work = groups.members(target)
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
    last: bool = False,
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
    # `last` says the copy is the end of the matter: what else the consumer
    # reads has been dealt with before the branch.
    if not last and any(operand in stale for operand in consumer.operands):
        return
    groups.join(source, target)
    position = made.results.index(source)
    for region in made.regions:
        block = region.blocks.last
        assert block is not None and block.last_op is not None
        absorb(groups, block.last_op.operands[position], target, block.last_op)


def merge(region: Region) -> None:
    groups = _Groups()
    loops = [op for op in region.walk() if isinstance(op, scf.WhileOp)]
    for op in loops:
        if identity_loop(op) is None:
            continue
        before, after = op.before_region.blocks.first, op.after_region.blocks.first
        assert before is not None and after is not None
        shape = loop_shape(op)
        alias = shape.alias if shape is not None else {}
        for index, (carried, back) in enumerate(zip(before.args, after.args, strict=True)):
            groups.join(op.results[index], before.args[alias.get(index, index)])
            groups.join(back, carried)
    for op in loops:
        found = identity_loop(op)
        if found is not None:
            before, condition = found
            shape = loop_shape(op)
            # With late copies still to make, what the branch hands on cannot
            # be written to its place early.
            last = shape is not None and not shape.late
            for carried, handed in zip(before.args, condition.operands[1:], strict=True):
                absorb(groups, handed, carried, condition, last=last)
    for op in region.walk():
        if isinstance(op, Branching):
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
