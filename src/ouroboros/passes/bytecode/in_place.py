"""Which values of a stack machine are written where they are read.

A compiler goes over an expression from the left: the code of each part leaves a value on the
stack, and what joins the parts takes those on top. Written back in the place of what takes
them, the values are worked out in the order their instructions are, as a language does that
works out an expression from the left. A value has a variable of its own where that does not
hold: it is read twice, or in another block, or not in the order the stack has, or something is
done while it waits that may not change places with it.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
from dataclasses import dataclass

from xdsl.dialects import cf
from xdsl.ir import Block, Operation, SSAValue

# All that is not a variable of the function's own: what a call may read and change. What may
# throw reads it too, as nothing that others can see may be done before it is.
WORLD = "world"


@dataclass(frozen=True, slots=True)
class Touch:
    """What working something out reads and changes: variables by their keys, and `WORLD`."""

    reads: frozenset[Hashable] = frozenset()
    writes: frozenset[Hashable] = frozenset()

    def __or__(self, other: Touch) -> Touch:
        return Touch(self.reads | other.reads, self.writes | other.writes)

    def clashes(self, other: Touch) -> bool:
        """Whether the two tell in which order they are done."""
        return not (
            self.writes.isdisjoint(other.reads | other.writes)
            and self.reads.isdisjoint(other.writes)
        )


class InPlace:
    """Goes over the blocks of one function and finds the values written `inline`. `touch`
    says what an operation reads and changes by itself, and `free` which are always written
    where they are read, however often, such as constants."""

    def __init__(
        self, touch: Callable[[Operation], Touch], free: Callable[[Operation], bool]
    ) -> None:
        self.touch, self.free = touch, free
        self.inline: set[SSAValue] = set()
        # What each value waiting to be read does when it is worked out, first made first.
        self.waiting: dict[SSAValue, Touch] = {}
        # The same of each that is worked out again at every place it is read.
        self.again: dict[SSAValue, Touch] = {}

    def block(self, block: Block) -> None:
        for op in block.ops:
            if isinstance(op, cf.BranchOp | cf.ConditionalBranchOp | cf.SwitchOp):
                self.leave(op)
                return
            done = self.taken(op)
            if not op.results:
                self.settle(done)
            elif self.free(op) or self.steady(op):
                self.inline.add(op.results[0])
                self.again[op.results[0]] = done
            elif [use.operation.parent for use in op.results[0].uses] == [block]:
                self.waiting[op.results[0]] = done
            else:
                self.settle(done)

    def taken(self, op: Operation) -> Touch:
        """What an operation does, with what is worked out in its place."""
        done = self.touch(op)
        reads = [value for value in op.operands if value in self.waiting]
        order = list(self.waiting)
        if reads and reads != order[-len(reads) :]:
            # They are not those on top, or not in order.
            for value in reversed(order[min(map(order.index, reads)) :]):
                self.work_out(value)
        for value in op.operands:
            if value in self.waiting:
                self.inline.add(value)
                done |= self.waiting.pop(value)
            done |= self.again.get(value, Touch())
        return done

    def steady(self, op: Operation) -> bool:
        """Whether an operation only reads a variable, which nothing sets before the last use
        of what it gives in the same block."""
        own = self.touch(op)
        if op.operands or own.writes or not own.reads or WORLD in own.reads:
            return False
        left = {use.operation for use in op.results[0].uses}
        after = op.next_op
        while left and after is not None:
            left.discard(after)
            if left and not own.reads.isdisjoint(self.touch(after).writes):
                return False
            after = after.next_op
        return not left

    def settle(self, done: Touch, before: int | None = None) -> None:
        """Something is done now: work out first, of the values waiting or the first `before`
        of them, those that may not change places with it."""
        for value in reversed(list(self.waiting)[:before]):
            if value in self.waiting and self.waiting[value].clashes(done):
                self.work_out(value)

    def work_out(self, value: SSAValue) -> None:
        """Have a value worked out where its instruction stands, into a variable."""
        if value in self.waiting:  # it may have gone before one that came after it
            at = list(self.waiting).index(value)
            self.settle(self.waiting.pop(value), at)

    def leave(self, op: Operation) -> None:
        """The branch that ends a block: what it goes by is worked out first, then each value
        that the next block is handed."""
        asked = op.operands[0] if isinstance(op, cf.ConditionalBranchOp | cf.SwitchOp) else None
        first = Touch() if asked is None else self.waiting.get(asked, Touch())
        for value in reversed(list(self.waiting)):
            touch = self.waiting.get(value)
            if touch and value is not asked and (touch.writes or touch.clashes(first)):
                self.work_out(value)
        self.inline.update(self.waiting)
        self.waiting.clear()
