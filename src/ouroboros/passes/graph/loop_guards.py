"""Turns each lifted loop back into a `while` whose body is the guarded part.

Lifting writes a loop as a do-while: the header runs an `scf.if` that yields 1 or 0,
and the loop repeats while that flag, truncated to `i1`, is set. Here the flag is
replaced by the `scf.if`'s own condition, and then MLIR's `scf.while`
canonicalization patterns move the guarded body into the loop's second region and
drop the values nothing reads any more.

Port of `recoverLoopGuards` in lib/CTJS/Lowering/LiftToSCF.cpp, of the `scf.while`
patterns in mlir/lib/Dialect/SCF/IR/SCF.cpp and
mlir/lib/Interfaces/ControlFlowInterfaces.cpp, and of the worklist in
mlir/lib/Transforms/Utils/GreedyPatternRewriteDriver.cpp. xDSL's
`PatternRewriteWalker` is not used because its worklist differs from MLIR's (no
ancestors, no dead-op removal), and the order patterns fire in decides the output.

Copied from ctcompile (compile-time-browser,
ctcompile/python/ctcompile/passes/lift_to_scf/loop_guards.py); only the imports changed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence

from xdsl.dialects import arith, scf
from xdsl.dialects.builtin import IntegerAttr, i1
from xdsl.ir import Attribute, Block, BlockArgument, Operation, OpResult, Region, SSAValue

from ouroboros.passes.graph.cfg_to_scf import _erase, _located, _location_of
from ouroboros.passes.graph.simplify_regions import (
    erase_unreachable_blocks,
    is_trivially_dead,
    post_order,
)

# MLIR's default: a rewrite that still changes the IR after this many sweeps failed.
_MAX_SWEEPS = 10


def _condition(loop: scf.WhileOp) -> scf.ConditionOp:
    terminator = loop.before_region.block.last_op
    assert isinstance(terminator, scf.ConditionOp)
    return terminator


def _region_of(value: SSAValue) -> Region | None:
    """The region a value is defined directly in."""
    owner = value.owner
    block = owner if isinstance(owner, Block) else owner.parent
    return None if block is None else block.parent


def _inside(region: Region, op: Operation) -> bool:
    """Whether `op` is anywhere within `region`."""
    current = op.parent_region()
    while current is not None:
        if current is region:
            return True
        parent = current.parent
        current = None if parent is None else parent.parent_region()
    return False


def _then_yield(branch: scf.IfOp) -> Operation:
    terminator = branch.true_region.block.last_op
    assert terminator is not None
    return terminator


def _else_yield(branch: scf.IfOp) -> Operation:
    terminator = branch.false_region.block.last_op
    assert terminator is not None
    return terminator


def _set_tail(op: Operation, keep: int, tail: Sequence[SSAValue]) -> None:
    """Replaces the operands of `op` after its first `keep`."""
    op.set_operands([*op.operands[:keep], *tail])


class _Rewriter:
    """MLIR's greedy driver: a stack of operations to revisit, fed by every change."""

    def __init__(self, scope: Region) -> None:
        self._scope = scope
        self._stack: list[Operation | None] = []
        self._position: dict[Operation, int] = {}

    def touch(self, op: Operation) -> None:
        """Queues `op` and the operations around it, when it is inside the scope."""
        chain = [op]
        while (region := chain[-1].parent_region()) is not self._scope:
            if region is None or region.parent is None:
                return
            chain.append(region.parent)
        for each in chain:
            if each not in self._position:
                self._position[each] = len(self._stack)
                self._stack.append(each)

    def _pop(self) -> Operation:
        while (op := self._stack.pop()) is None:
            pass
        del self._position[op]
        return op

    def _touch_definers(self, op: Operation) -> None:
        """Queues what made the operands of a dying `op`, unless three or more
        operations read the operand: one or two readers are the ones a pattern is
        likely waiting on."""
        for operand in op.operands:
            definer = operand.owner
            if not isinstance(definer, Operation):
                continue
            other: Operation | None = None
            for use in operand.uses:
                user = use.operation
                if user is op or user is other:
                    continue
                if other is not None:
                    break
                other = user
            else:
                self.touch(definer)

    def erase(self, op: Operation) -> None:
        for region in reversed(op.regions):
            if (first := region.first_block) is not None:
                for block in tuple(post_order(first)):
                    for inner in reversed(tuple(block.ops)):
                        self.erase(inner)
        self._touch_definers(op)
        if (index := self._position.pop(op, None)) is not None:
            self._stack[index] = None
        _erase(op)

    def replace_uses(
        self, old: SSAValue, new: SSAValue, only: Callable[[Operation], bool] | None = None
    ) -> None:
        for use in tuple(old.uses):
            if only is None or only(use.operation):
                use.operation.operands[use.index] = new
                self.touch(use.operation)

    def replace(self, op: Operation, values: Sequence[SSAValue | None]) -> None:
        for result, value in zip(op.results, values, strict=True):
            if value is not None:
                self.replace_uses(result, value)
        self.erase(op)

    def insert_before(self, op: Operation, anchor: Operation) -> None:
        block = anchor.parent
        assert block is not None
        block.insert_op_before(op, anchor)
        self.touch(op)

    def inline_block(
        self, source: Block, into: Block, anchor: Operation | None, values: Sequence[SSAValue]
    ) -> None:
        """Moves the ops of `source` before `anchor` in `into` (to its end when there
        is no anchor), with `values` standing in for the arguments of `source`."""
        for argument, value in zip(source.args, values, strict=True):
            self.replace_uses(argument, value)
        for op in tuple(source.ops):
            op.detach()
            if anchor is None:
                into.add_op(op)
            else:
                into.insert_op_before(op, anchor)
            self.touch(op)
        if (region := source.parent) is not None:
            region.detach_block(source)

    def run(self, patterns: Sequence[Callable[[_Rewriter, scf.WhileOp], bool]]) -> None:
        for _ in range(_MAX_SWEEPS):
            self._stack.clear()
            self._position.clear()
            for op in self._scope.walk(region_first=True):
                self.touch(op)
            changed = erase_unreachable_blocks((self._scope,))
            while self._position:
                op = self._pop()
                if is_trivially_dead(op):
                    self.erase(op)
                    changed = True
                elif isinstance(op, scf.WhileOp) and safe_while_inputs(op):
                    changed |= any(pattern(self, op) for pattern in patterns)
            if not changed:
                return
        raise RuntimeError(f"scf.while rewriting still changes after {_MAX_SWEEPS} sweeps")


def _retyped(loop: scf.WhileOp, result_types: Sequence[Attribute]) -> scf.WhileOp:
    """A loop with these result types placed before `loop`, which gives up its
    bodies to it."""
    bodies = [loop.before_region.block, loop.after_region.block]
    for region, block in zip(loop.regions, bodies, strict=True):
        region.detach_block(block)
    made = scf.WhileOp(loop.arguments, result_types, Region(bodies[0]), Region(bodies[1]))
    made.attributes.update(loop.attributes)
    block = loop.parent
    assert block is not None
    block.insert_op_before(_located(made, loop.location), loop)
    return made


def _condition_truth(rewriter: _Rewriter, loop: scf.WhileOp) -> bool:
    """Inside the body the loop's condition held, so a copy of it passed along is
    `true` there."""
    condition = _condition(loop)
    true: arith.ConstantOp | None = None
    arguments = loop.after_region.block.args
    for yielded, argument in zip(condition.args, arguments, strict=True):
        if yielded is condition.condition and argument.uses:
            if true is None:
                true = _located(arith.ConstantOp(IntegerAttr(1, i1)), loop.location)
                rewriter.insert_before(true, loop)
            rewriter.replace_uses(argument, true.result)
    return true is not None


def _align_before_arguments(rewriter: _Rewriter, loop: scf.WhileOp) -> bool:
    """When the header passes its own arguments on in another order, reorders the
    results and body arguments so that it passes them on unchanged."""
    old_before = loop.before_region.block
    old_after = loop.after_region.block
    condition = _condition(loop)
    passed = tuple(condition.args)
    if passed == old_before.args or len(set(passed)) != len(passed):
        return False
    if len(passed) != len(old_before.args) or not set(passed) <= set(old_before.args):
        return False
    # Result `index` of the old loop is result `position[index]` of the new one.
    position = [old_before.args.index(value) for value in passed]

    aligned = _located(scf.ConditionOp(condition.condition, *old_before.args), condition.location)
    rewriter.insert_before(aligned, condition)
    rewriter.replace(condition, ())

    kinds: list[Attribute] = [loop.res[0].type] * len(position)
    for index, moved in enumerate(position):
        kinds[moved] = loop.res[index].type
    before = Block(arg_types=[value.type for value in loop.arguments])
    for argument, value in zip(before.args, loop.arguments, strict=True):
        argument.location = _location_of(value)
    after = Block(arg_types=kinds)
    for argument in after.args:
        argument.location = loop.location
    made = _located(scf.WhileOp(loop.arguments, kinds, [before], [after]), loop.location)
    rewriter.insert_before(made, loop)
    rewriter.inline_block(old_before, before, None, before.args)
    rewriter.inline_block(old_after, after, None, [after.args[moved] for moved in position])
    rewriter.replace(loop, [made.res[moved] for moved in position])
    return True


def _values_from(region: Region, home: Region) -> list[SSAValue]:
    """The values defined directly in `home` that ops inside `region` read, in the
    order they are first read."""
    found: dict[SSAValue, None] = {}
    for op in region.walk(region_first=True):
        for operand in op.operands:
            if _region_of(operand) is home:
                found.setdefault(operand)
    return list(found)


def _move_if_down(rewriter: _Rewriter, loop: scf.WhileOp) -> bool:
    """A header ending in `if (c) {...}` then `condition(c)` runs the guarded part
    exactly when the loop goes round again, so that part becomes the body."""
    condition = _condition(loop)
    branch = condition.prev_op
    if not isinstance(branch, scf.IfOp) or branch.cond is not condition.condition:
        return False
    if branch.false_region.blocks and branch.false_region.block.first_op is not _else_yield(branch):
        return False
    after = loop.after_region.block
    for index in range(len(condition.args)):
        value = condition.args[index]
        if isinstance(value, OpResult) and value.owner is branch:
            taken = _then_yield(branch).operands[value.index]
            skipped = _else_yield(branch).operands[value.index]
            rewriter.replace_uses(value, skipped)
            rewriter.replace_uses(after.args[index], taken)

    # What the guarded part reads from the header has to be handed to the body.
    captured = _values_from(branch.true_region, loop.before_region)
    kinds = [value.type for value in captured]
    made = _retyped(loop, [*loop.result_types, *kinds])
    rewriter.touch(made)
    handed = [after.insert_arg(kind, len(after.args), loop.location) for kind in kinds]
    rewriter.touch(made)
    _set_tail(condition, 1, [*condition.args, *captured])
    rewriter.touch(condition)
    guarded = branch.true_region
    for value, argument in zip(captured, handed, strict=True):
        rewriter.replace_uses(value, argument, lambda user: _inside(guarded, user))
    rewriter.erase(_then_yield(branch))
    rewriter.inline_block(guarded.block, after, after.first_op, ())
    rewriter.erase(branch)
    rewriter.replace(loop, made.res[: len(loop.res)])
    return True


type _Source = tuple[Operation, int]


def _sources(loop: scf.WhileOp) -> dict[SSAValue, list[_Source]]:
    """For each value the loop hands over (a header argument, a body argument or a
    result), the operands it can come from."""
    condition = _condition(loop)
    back = loop.after_region.block.last_op
    assert back is not None
    sources: dict[SSAValue, list[_Source]] = {}
    for index, argument in enumerate(loop.before_region.block.args):
        sources[argument] = [(loop, index), (back, index)]
    for group in (loop.after_region.block.args, loop.res):
        for index, value in enumerate(group):
            sources[value] = [(condition, index + 1)]
    return sources


def _only_source(value: SSAValue, sources: dict[SSAValue, list[_Source]]) -> SSAValue | None:
    """The one value from outside the hand-overs that `value` always is, if any."""
    reached: set[SSAValue] = set()
    seen: set[SSAValue] = set()
    pending = [value]
    while pending:
        current = pending.pop()
        if current not in sources:
            reached.add(current)
            if len(reached) > 1:
                return None
            continue
        for op, index in sources[current]:
            if (operand := op.operands[index]) not in seen:
                seen.add(operand)
                pending.append(operand)
    return next(iter(reached), None)


def _defined_before(loop: scf.WhileOp, value: SSAValue, target: SSAValue) -> bool:
    region = _region_of(value)
    if region is None or region.parent is not loop:
        return True
    return (
        isinstance(target, BlockArgument)
        and isinstance(value, BlockArgument)
        and value.block is target.block
    )


def _forward_only_sources(rewriter: _Rewriter, loop: scf.WhileOp) -> bool:
    """A handed-over value that is always the same outside value is that value."""
    sources = _sources(loop)
    changed = False
    # ponytail: MLIR visits these in pointer-hash order; any order gives the same IR.
    for value in sources:
        if not value.uses:
            continue
        only = _only_source(value, sources)
        if only is None or not _defined_before(loop, only, value):
            continue
        rewriter.replace_uses(value, only)
        changed = True
    return changed


def _merge_duplicates(rewriter: _Rewriter, loop: scf.WhileOp) -> bool:
    """Two values handed over from the very same operands are one value."""
    sources = _sources(loop)
    first: dict[tuple[object, ...], SSAValue] = {}
    changed = False
    for value in sorted(sources, key=lambda each: each.index):  # pyright: ignore  # ty: ignore[missing-attribute]
        signature = tuple(sorted((id(op), id(op.operands[index])) for op, index in sources[value]))
        owner = value.owner
        canonical = first.setdefault((signature, id(owner)), value)
        if canonical is not value and value.uses:
            rewriter.replace_uses(value, canonical)
            changed = True
    return changed


def _without(values: Sequence[SSAValue], dropped: Sequence[int]) -> list[SSAValue]:
    return [value for index, value in enumerate(values) if index not in dropped]


def _drop_dead(rewriter: _Rewriter, loop: scf.WhileOp) -> bool:
    """Stops handing over values nothing reads."""
    before = loop.before_region.block
    after = loop.after_region.block
    condition = _condition(loop)
    back = after.last_op
    assert back is not None
    carried = [index for index, argument in enumerate(before.args) if not argument.uses]
    passed = [
        index
        for index, (argument, result) in enumerate(zip(after.args, loop.res, strict=True))
        if not argument.uses and not result.uses
    ]
    if not carried and not passed:
        return False
    if carried:
        loop.set_operands(_without(loop.operands, carried))
        rewriter.touch(loop)
        back.set_operands(_without(back.operands, carried))
        rewriter.touch(back)
    if passed:
        _set_tail(condition, 1, _without(condition.args, passed))
        rewriter.touch(condition)
    for index in reversed(carried):
        before.erase_arg(before.args[index])
    if carried:
        rewriter.touch(loop)
    for index in reversed(passed):
        after.erase_arg(after.args[index])
    if passed:
        rewriter.touch(loop)
        kept = _without(loop.res, passed)
        made = _retyped(loop, [result.type for result in kept])
        rewriter.touch(made)
        results: Iterator[SSAValue] = iter(made.res)
        rewriter.replace(
            loop, [None if index in passed else next(results) for index in range(len(loop.res))]
        )
    return True


def _inline_never_repeated(rewriter: _Rewriter, loop: scf.WhileOp) -> bool:
    """A loop whose condition is the constant false runs its header once."""
    condition = _condition(loop)
    definer = condition.condition.owner
    if not isinstance(definer, arith.ConstantOp) or not isinstance(definer.value, IntegerAttr):
        return False
    if definer.value.value.data != 0:
        return False
    block = loop.parent
    assert block is not None
    rewriter.inline_block(loop.before_region.block, block, loop, loop.arguments)
    results = tuple(condition.args)
    rewriter.erase(condition)
    rewriter.replace(loop, results)
    return True


# In the order MLIR tries them. Its `WhileCmpCond` is left out: it needs a condition
# made by `arith.cmpi`, and nothing before this pass makes one.
_PATTERNS = (
    _condition_truth,
    _align_before_arguments,
    _move_if_down,
    _forward_only_sources,
    _merge_duplicates,
    _drop_dead,
    _inline_never_repeated,
)


def _escaping_capture(
    loop: scf.WhileOp, branch: scf.IfOp, value: SSAValue, index: int
) -> SSAValue | None:
    """`_move_if_down` puts what the guarded part yields straight into the body. A
    value made in the header cannot be read there, so this returns the one the
    `scf.if` yields for condition argument `index` when it is such a value and the
    body reads it."""
    assert isinstance(value, OpResult)
    yielded = _then_yield(branch).operands[value.index]
    read = bool(loop.after_region.block.args[index].uses)
    return yielded if read and _region_of(yielded) is loop.before_region else None


def safe_while_inputs(loop: scf.WhileOp) -> bool:
    """Whether MLIR's patterns are sound on this loop: `_move_if_down` loses the
    second of two uses of one `scf.if` result, and lets header values escape."""
    forwarded: set[SSAValue] = set()
    for index, value in enumerate(_condition(loop).args):
        branch = value.owner
        if not isinstance(branch, scf.IfOp):
            continue
        if value in forwarded or _escaping_capture(loop, branch, value, index) is not None:
            return False
        forwarded.add(value)
    return True


def _forward_header_captures(loop: scf.WhileOp, branch: scf.IfOp) -> scf.WhileOp:
    """Hands each escaping header value to the body as an argument of its own, so
    that `_move_if_down` finds nothing in the body reading the old one."""
    forwarded: set[SSAValue] = set()
    captures: list[tuple[int, SSAValue]] = []
    for index, value in enumerate(_condition(loop).args):
        if isinstance(value.owner, scf.IfOp) and value.owner is not branch:
            return loop
        if value.owner is not branch:
            continue
        if value in forwarded:
            return loop
        forwarded.add(value)
        if (yielded := _escaping_capture(loop, branch, value, index)) is not None:
            captures.append((index, yielded))
    if not captures:
        return loop
    made = _retyped(loop, [*loop.result_types, *(value.type for _, value in captures)])
    after = made.after_region.block
    condition = _condition(made)
    for index, value in captures:
        argument = after.insert_arg(value.type, len(after.args), loop.location)
        _set_tail(condition, 1, [*condition.args, value])
        after.args[index].replace_all_uses_with(argument)
    for old, new in zip(loop.res, made.res, strict=False):
        old.replace_all_uses_with(new)
    _erase(loop)
    return made


def _is_flag(terminator: Operation, index: int, expected: int) -> bool:
    constant = terminator.operands[index].owner
    return (
        isinstance(constant, arith.ConstantOp)
        and isinstance(constant.value, IntegerAttr)
        and constant.value.value.data == expected
    )


def _recover(loop: scf.WhileOp) -> bool:
    condition = _condition(loop)
    truncate = condition.condition.owner
    if not isinstance(truncate, arith.TruncIOp) or truncate.result.type != i1:
        return False
    flag = truncate.input
    branch = flag.owner
    if not isinstance(flag, OpResult) or not isinstance(branch, scf.IfOp):
        return False
    if not truncate.result.has_one_use() or truncate.next_op is not condition:
        return False
    if branch.next_op is not truncate or not branch.false_region.blocks:
        return False
    users = (use.operation for result in branch.results for use in result.uses)
    if not all(user is truncate or user is condition for user in users):
        return False
    if not _is_flag(_then_yield(branch), flag.index, 1):
        return False
    if not _is_flag(_else_yield(branch), flag.index, 0):
        return False
    if not safe_while_inputs(_forward_header_captures(loop, branch)):
        return False
    truncate.result.replace_all_uses_with(branch.cond)
    _erase(truncate)
    return True


def recover_loop_guards(body: Region) -> bool:
    """Rewrites the loops of a lifted function body. Returns whether any changed."""
    loops = [op for op in body.walk(region_first=True) if isinstance(op, scf.WhileOp)]
    # A list, not any(): every loop has to be tried.
    if not any([_recover(loop) for loop in loops]):
        return False
    _Rewriter(body).run(_PATTERNS)
    return True
