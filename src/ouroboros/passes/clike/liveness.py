"""Which variables are read again before they are set, after each statement that sets one, and
which some way to a statement leaves unset: a walk over the statements from the last to the
first.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence, Set

from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import decides, path
from ouroboros.passes.clike.expressions import number, variable
from ouroboros.passes.clike.statements import copied


class Unfollowed(Exception):
    """A statement the walk of what is read where does not follow."""


def followed(place: SSAValue, steps: bool = False) -> bool:
    """Whether a variable is only read and set by plain assignments, or with `steps` by any
    and by `x++`, so that a walk of its statements sees all it does."""
    owner = place.owner
    if not variable(place) or (isinstance(owner, clike.LocalOp) and owner.init.blocks):
        return False
    return all(
        isinstance(use.operation, clike.ReadOp)
        or (isinstance(use.operation, clike.AssignOp) and (steps or not use.operation.op.data))
        or (steps and isinstance(use.operation, clike.StepOp))
        for use in place.uses
    )


# What a set of variables is: those read before they are set again.
Live = frozenset[SSAValue]
NOTHING: Live = frozenset()
type Loop = clike.Loop
# Where `break` and `continue` go on, as what is read from there; None outside a loop.
Jumps = tuple[Live | None, Live | None]
# For each operation that sets a variable: the variable, those read after it before they
# are set again, and the variable it copies, if it is a plain copy of one.
Sets = dict[Operation, tuple[SSAValue, Live, SSAValue | None]]


class Lives:
    """What each setting of a variable leaves to be read later: walks back over statements
    from the last, for the variables in `places`, each loop starting from what the walk
    before found it needs at its start, until a walk finds no such need grown. Nothing is
    read after one of `ends`, the calls that never come back."""

    def __init__(self, places: Live, ends: Set[Operation] = frozenset()) -> None:
        self.places = places
        self.ends = ends
        self.sets: Sets = {}
        # What is read after each statement before it is set again.
        self.after: dict[Operation, Live] = {}
        # What is read from the start of each block on.
        self.before: dict[Block, Live] = {}
        # What is read from each label on, and after each block with a name.
        self.labels: dict[str, Live] = {}
        # What each loop needed at its start in the walk before, and whether this walk
        # found more.
        self.starts: dict[Operation, Live] = {}
        self.grown = False

    def walked(self, ops: Sequence[Operation], live: Live = NOTHING) -> Live:
        """What statements need at their start, where `live` is read after them, walked again
        until no loop needs more at its start than the walk before found. Each walk but
        the last finds a loop needing one more variable, so there is a last."""
        while True:
            self.grown = False
            start = self.run(ops, live, (None, None))
            if not self.grown:
                return start

    def run(self, ops: Iterable[Operation], live: Live, jumps: Jumps) -> Live:
        for op in reversed(list(ops)):
            self.after[op] = live
            live = self.statement(op, live, jumps)
        return live

    def block(self, block: Block, live: Live, jumps: Jumps) -> Live:
        self.before[block] = self.run(block.ops, live, jumps)
        return self.before[block]

    def statement(self, op: Operation, live: Live, jumps: Jumps) -> Live:
        if isinstance(op, clike.ReturnOp | clike.ThrowOp) or op in self.ends:
            return self.expression(op.regions[0], NOTHING)
        if isinstance(op, clike.ExprOp | clike.LocalOp):
            return self.expression(op.regions[0], live)
        if isinstance(op, clike.IfOp):
            then = self.block(op.then.block, live, jumps)
            return self.expression(op.cond, then, self.block(op.otherwise.block, live, jumps))
        if isinstance(op, clike.Loop):
            return self.loop(op, live)
        if isinstance(op, clike.SwitchOp):
            return self.switch(op, live, jumps[1])
        if isinstance(op, clike.LabelOp | clike.LabelledOp):
            self.labels[op.label.data] = live
            named = isinstance(op, clike.LabelledOp)
            return self.block(op.body.block, live, jumps) if named else live
        if isinstance(op, clike.Leave):
            return self.leave(op, jumps)
        if isinstance(op, clike.CommentOp | clike.ParamOp):
            return live
        raise Unfollowed

    def leave(self, op: clike.Leave, jumps: Jumps) -> Live:
        """What is read from where a jump goes to on."""
        label = op.label if isinstance(op, clike.BreakOp | clike.GotoOp) else None
        if label is not None:
            found = self.labels.get(label.data)
        else:
            found = jumps[isinstance(op, clike.ContinueOp)]
        if found is None:
            raise Unfollowed
        return found

    def expression(self, region: Region, live: Live, other: Live | None = None) -> Live:
        """What an expression needs, with `live` read after it, or `other` where it is a test
        that fails."""
        ops = list(region.block.ops) if region.blocks else []
        fails = live if other is None else other
        if any(isinstance(op, clike.AssignOp) and path(op)[1] for op in ops):
            whole = clike.expression_of(region)
            assert whole is not None
            return self.value(whole, live, fails)
        live |= fails
        for op in reversed(ops):
            live = self.done(op, live)
        return live

    def value(self, value: SSAValue, holds: Live, fails: Live) -> Live:
        """What it takes to work a value out, where `holds` is read next if it is not 0, and
        `fails` if it is. What the right side of a `&&` sets is set wherever the whole
        holds."""
        op = value.owner
        if not isinstance(op, Operation):
            return holds | fails
        if isinstance(op, clike.BinaryOp) and decides(op):
            right = self.value(op.rhs, holds, fails)
            ways = (right, fails) if op.op.data == "&&" else (holds, right)
            return self.value(op.lhs, *ways)
        if isinstance(op, clike.SelectOp):
            then, otherwise = (self.value(v, holds, fails) for v in (op.then, op.otherwise))
            return self.value(op.cond, then, otherwise)
        if isinstance(op, clike.UnaryOp) and op.op.data == "!":
            return self.value(op.operands[0], fails, holds)
        live = self.done(op, holds | fails)
        for operand in reversed(op.operands):
            live = self.value(operand, live, live)
        return live

    def done(self, op: Operation, live: Live) -> Live:
        """What is needed before one operation of an expression, with `live` read after it."""
        met = self.places.intersection(op.operands)
        if not met:
            return live
        if not isinstance(op, clike.AssignOp) or op.op.data:
            # What changes a variable by what it holds reads it too.
            return live | met
        self.sets[op] = (op.place, live, copied(op))
        return live - met

    def loop(self, op: Loop, live: Live) -> Live:
        """What a loop needs at its start, `live` being what is read after it and the
        next turn needing what the walk before found. A loop with no test, or whose test is
        a number other than 0, is left by `break` alone."""
        test = clike.expression_of(op.cond)
        out = NOTHING if test is None or number(test) not in (None, 0) else live
        start = self.starts.get(op, NOTHING)
        if isinstance(op, clike.DoOp):
            tested = self.expression(op.cond, start, out)
            found = self.block(op.body.block, tested, (live, tested))
        else:
            onward = self.expression(op.step, start) if isinstance(op, clike.ForOp) else start
            body = self.block(op.body.block, onward, (live, onward))
            found = self.expression(op.cond, body, out)
        if found != start:
            self.starts[op] = found
            self.grown = True
        return self.expression(op.init, found) if isinstance(op, clike.ForOp) else found

    def switch(self, op: clike.SwitchOp, live: Live, onward: Live | None) -> Live:
        """A case that does not end in `break` goes on into the next, and the last into
        the default, which C prints after them."""
        jumps = (live, onward)
        after = self.block(op.default.block, live, jumps) if op.default.blocks else live
        starts = after
        for case in reversed(tuple(op.cases)):
            after = self.block(case.block, after, jumps)
            starts |= after
        return self.expression(op.value, starts)


class Unset(Lives):
    """Which variables some way to a statement leaves unset: those the function would need
    at its start if all of them were read there, and none anywhere else."""

    def __init__(self, places: Live, at: Operation) -> None:
        super().__init__(places)
        self.at = at

    def statement(self, op: Operation, live: Live, jumps: Jumps) -> Live:
        start = super().statement(op, live, jumps)
        return self.places if op is self.at else start

    def expression(self, region: Region, live: Live, other: Live | None = None) -> Live:
        ops = region.block.ops if region.blocks else ()
        return (live | (other or NOTHING)).difference(
            op.place
            for op in ops
            if isinstance(op, clike.AssignOp) and not (op.op.data or path(op)[1])
        )


def unset_at(function: clike.FuncOp, at: Operation) -> Live:
    """The variables that are not set on every way to a statement."""
    body = function.body.block
    declared = (op.result for op in body.ops if isinstance(op, clike.LocalOp))
    places = frozenset(place for place in declared if variable(place))
    try:
        return Unset(places, at).walked(list(body.ops))
    except Unfollowed:
        return places


def lives_of(function: clike.FuncOp, steps: bool = False) -> Lives | None:
    """What `Lives` finds of a function, a parameter set where it starts; None where it
    has a statement the walk does not follow. `steps` is what `followed` takes."""
    body = function.body.block
    made = (op.results[0] for op in body.ops if op.results)
    lives = Lives(frozenset(place for place in made if followed(place, steps)))
    try:
        start = lives.walked(list(body.ops))
    except Unfollowed:
        return None
    for op in body.ops:
        if isinstance(op, clike.ParamOp) and op.result in lives.places:
            lives.sets[op] = (op.result, start, None)
    return lives


def read_later(place: SSAValue, loop: Operation) -> bool:
    """Whether a variable may be read after `loop` has run."""
    return any(
        not loop.is_ancestor(use.operation)
        and not (
            isinstance(use.operation, clike.AssignOp)
            and use.index == 0
            and not use.operation.op.data
        )
        and later(use.operation, loop)
        for use in place.uses
    )


def later(op: Operation, loop: Operation) -> bool:
    """Whether `op` may be worked out after `loop` has run: it is not where it comes first
    in a block that holds both, nor in the test or the other arm of an `if` that holds the
    loop, and no loop holds the two."""
    inner: Operation | None = loop
    while inner is not None and (block := inner.parent_block()) is not None:
        holder = block.find_ancestor_op_in_block(op)
        if holder is not None:
            done = (
                isinstance(holder, clike.IfOp)
                if holder is inner
                else holder.is_before_in_block(inner)
            )
            return not done or looped(inner)
        inner = block.parent_op()
    return True


def looped(op: Operation) -> bool:
    """Whether a loop holds `op`."""
    holder = op.parent_op()
    while holder is not None and not isinstance(holder, clike.Loop):
        holder = holder.parent_op()
    return holder is not None
