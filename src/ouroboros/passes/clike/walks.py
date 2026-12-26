"""What a loop that walks an array, or counts down, does: which variables it adds a number to
once a time round, how it ends, how many times it goes round, and which of its reads a count
of the times round could be worked out for.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from xdsl.ir import Block, Operation, SSAValue

from ouroboros.dialects import clike
from ouroboros.passes.clike.effects import invariant, sets
from ouroboros.passes.clike.expressions import expression, number, same, tree, variable
from ouroboros.passes.clike.liveness import read_later
from ouroboros.passes.clike.runs_once import entered, positive
from ouroboros.passes.clike.statements import assignment, jumps

# A variable a loop adds a number to once a time round: the number, and which of the
# loop's statements adds it.
Steps = dict[SSAValue, tuple[int, int]]
# The variable `q` of `q = v + k;` that a loop sets such a `v` to: `v`, and which of the
# loop's statements sets `q`.
Temps = dict[SSAValue, tuple[SSAValue, int]]
# The test that ends a loop once its two sides are equal, which of the loop's statements
# it is worked out before, and the statements only it needs.
Exit = tuple[clike.BinaryOp, int, list[Operation]]


class Walk(NamedTuple):
    """What a loop that `walked` writes as a `for` does."""

    # How many times it goes round: a value in its test, or a variable it counts down.
    count: SSAValue
    # Its statements that only test whether it ends or step a variable.
    gone: list[Operation]
    # Each read that stays of a variable it steps, or of a `q` set to one a step on: the
    # variable, how many steps more than the index counts it has taken there, and the
    # number a step adds.
    reads: list[tuple[clike.ReadOp, SSAValue, int, int]]
    # Each variable it steps that is read after it: the number a step adds, and 1 where
    # the step comes after its test, which the last time round does not reach.
    last: list[tuple[SSAValue, int, int]]
    # The variables it steps.
    stepped: list[SSAValue]


def walk_of(loop: clike.WhileOp | clike.DoOp) -> Walk | None:
    """What `loop` does, where it goes round as often as a count says, what it steps is
    read in it only where the steps taken there can be said, and every statement after a
    test in the middle of it only steps a variable."""
    statements = list(loop.body.block.ops)
    steps, temps = steps_of(loop, statements)
    found = ended(loop, statements, steps, temps)
    if found is None:
        return None
    count, at, test = found
    gone = [*test, *(statements[s] for _, s in steps.values())]
    gone += [statements[w] for _, w in temps.values()]
    reads = reads_of(loop, statements, gone, steps, temps)
    if reads is None or any(read_later(q, loop) for q in temps):
        return None
    if isinstance(loop, clike.WhileOp) and not set(statements[at + 1 :]) <= set(gone):
        return None
    last = [
        (v, by, int(isinstance(loop, clike.WhileOp) and s > at))
        for v, (by, s) in steps.items()
        if read_later(v, loop)
    ]
    return Walk(count, gone, reads, last, list(steps))


def ended(
    loop: clike.WhileOp | clike.DoOp, statements: Sequence[Operation], steps: Steps, temps: Temps
) -> tuple[SSAValue, int, list[Operation]] | None:
    """How many times round `loop` goes, a whole number that the code before it shows is at
    least 1 or, where the loop tests before it runs, that is unsigned; which of its
    statements its test is worked out before; and the statements only the test needs."""
    found = exit_of(loop, statements)
    if found is None:
        return None
    # What a statement of the loop sets is not what a test before the first of them reads.
    first = isinstance(loop, clike.WhileOp) and found[1] == len(statements)
    count = count_of(found[0], found[1], loop, steps, {} if first else temps)
    kind = None if count is None else clike.bare(clike.held(positive(count)))
    if count is None or not isinstance(kind, clike.IntType):
        return None
    if (not first or kind.signed.data) and not entered(loop, count):
        return None
    # A count narrower than a pointer would wrap `i * k` where the pointer it stands for
    # does not. ponytail: 64 stands for the width of a pointer, which the pass is not
    # told, so on a 32-bit target such a loop keeps its shape.
    narrow = isinstance(count.type, clike.LValueType) and kind.bits.data < 64
    if narrow and any(abs(by) != 1 for by, _ in steps.values()):
        return None
    return count, found[1], found[2]


def added(value: SSAValue, place: SSAValue) -> int | None:
    """`k` where `value` is `place` read with the number `k` added, or taken away as -k."""
    sum_ = value.owner
    if not isinstance(sum_, clike.BinaryOp) or sum_.op.data not in ("+", "-"):
        return None
    read, k = sum_.lhs.owner, number(sum_.rhs)
    if k is None or not isinstance(read, clike.ReadOp) or read.place is not place:
        return None
    return k if sum_.op.data == "+" else -k


def stepping(statement: Operation) -> tuple[SSAValue, int | SSAValue] | None:
    """The variable a statement sets, and the number it adds: `v++;`, `v -= k;`, `v = v +
    k;`; or for `v = q;` the variable `q` in place of the number."""
    made = expression(statement.value) if isinstance(statement, clike.ExprOp) else None
    if isinstance(made, clike.StepOp):
        return made.place, 1 if made.op.data == "+" else -1
    if not isinstance(made, clike.AssignOp):
        return None
    if made.op.data:
        k = number(made.value) if made.op.data in ("+", "-") else None
        return None if k is None else (made.place, k if made.op.data == "+" else -k)
    k = added(made.value, made.place)
    read = made.value.owner
    if k is None:
        return (made.place, read.place) if isinstance(read, clike.ReadOp) else None
    return made.place, k


def set_at(place: SSAValue, loop: Operation, statements: Sequence[Operation]) -> int | None:
    """Which of the loop's statements is the one plain `place = e;` that sets `place` in
    the loop."""
    made = sets(place, loop)
    holder = made[0].parent_op() if len(made) == 1 else None
    at = next((at for at, op in enumerate(statements) if op is holder), None)
    return at if at is not None and assignment(holder) is made[0] else None


def steps_of(loop: Operation, statements: Sequence[Operation]) -> tuple[Steps, Temps]:
    """The variables the loop adds a number to once a time round, each by one of its own
    statements, and the variables of `q = v + k;` it sets such a `v` to."""
    steps: Steps = {}
    temps: Temps = {}
    for at, statement in enumerate(statements):
        found = stepping(statement)
        if found is None or not variable(found[0]) or len(sets(found[0], loop)) != 1:
            continue
        place, by = found
        temp = through(by, place, at, loop, statements) if isinstance(by, SSAValue) else None
        if isinstance(by, SSAValue) and temp is not None:
            temps[by] = (place, temp[0])
        k = by if temp is None else temp[1]
        if isinstance(k, int) and k:
            steps[place] = (k, at)
    return steps, {q: temp for q, temp in temps.items() if temp[0] in steps}


def through(
    q: SSAValue, place: SSAValue, at: int, loop: Operation, statements: Sequence[Operation]
) -> tuple[int, int] | None:
    """For the loop's statement `at`, `v = q;`: which statement before it is the one that
    sets `q = v + k;`, and `k`."""
    w = set_at(q, loop, statements) if variable(q) else None
    made = None if w is None or w >= at else assignment(statements[w])
    k = None if made is None else added(made.value, place)
    return None if w is None or k is None else (w, k)


def exit_of(loop: Operation, statements: Sequence[Operation]) -> Exit | None:
    """How the loop ends: a `while (1)` by `if (a == b) break;`, a `do` or a `while` by
    `while (a != b)`, or a `do` by a variable set once in it to `a != b` and read only
    there. The test of a `while` is worked out before the next time round, as a `do`'s is,
    after each of its statements."""
    if jumps(loop, clike.ContinueOp) or any(
        isinstance(op, clike.GotoOp | clike.LabelOp) for op in loop.walk()
    ):
        return None
    broken = jumps(loop, clike.BreakOp)
    if isinstance(loop, clike.WhileOp) and broken:
        return guarded(loop, statements)
    if not isinstance(loop, clike.DoOp | clike.WhileOp) or broken:
        return None
    test = expression(loop.cond)
    at, gone = len(statements), []
    if (
        isinstance(loop, clike.DoOp)
        and isinstance(test, clike.ReadOp)
        and len(list(test.place.uses)) == 2
    ):
        w = set_at(test.place, loop, statements)
        made = None if w is None else assignment(statements[w])
        if w is None or made is None:
            return None
        test, at, gone = made.value.owner, w, [statements[w]]
    if not isinstance(test, clike.BinaryOp) or test.op.data != "!=":
        return None
    return test, at, gone


def guarded(loop: clike.WhileOp, statements: Sequence[Operation]) -> Exit | None:
    """The test of `while (1) { ...; if (a == b) break; ... }`, its one way out."""
    forever = expression(loop.cond)
    breaks = jumps(loop, clike.BreakOp)
    if not isinstance(forever, clike.ConstOp) or not forever.value.data or len(breaks) != 1:
        return None
    guard = breaks[0].parent_op()
    at = next((at for at, op in enumerate(statements) if op is guard), None)
    if (
        not isinstance(guard, clike.IfOp)
        or at is None
        or clike.lone(guard.then.block) is not breaks[0]
    ):
        return None
    test = expression(guard.cond)
    if guard.otherwise.block.first_op is not None or not isinstance(test, clike.BinaryOp):
        return None
    return (test, at, [guard]) if test.op.data == "==" else None


def offset(
    op: Operation | Block, at: int, steps: Steps, temps: Temps
) -> tuple[SSAValue, int] | None:
    """For a read of a stepped variable, or of the `q` it is set to, before the loop's
    statement `at`: the variable, and how many more steps it has taken than the index
    counts."""
    if not isinstance(op, clike.ReadOp):
        return None
    place = op.place
    if place in steps:
        return place, int(at > steps[place][1])
    if place in temps:
        # `through` found the `q = v + k;` before the step `v = q;`, so `q` is a step on.
        v, w = temps[place]
        return (v, 1) if at > w else None
    return None


def start(loop: Operation, place: SSAValue) -> clike.AssignOp | None:
    """The `v = e;` that gives `place` what it holds as the loop starts: a statement
    before it in its block, with only statements between that set neither `place` nor
    what `e` reads, and `e` worked out of numbers and of variables the loop does not
    set."""
    passed: list[Operation] = []
    statement = loop.prev_op
    while isinstance(statement, clike.ExprOp):
        made = assignment(statement)
        if made is not None and made.place is place:
            read = {op.place for op in tree(made.value) if isinstance(op, clike.ReadOp)}
            moved = any(sets(p, s) for p in read for s in passed)
            return None if moved or not invariant(made.value, loop) else made
        if sets(place, statement):
            return None
        passed.append(statement)
        statement = statement.prev_op
    return None


def times(value: SSAValue, by: int) -> SSAValue | None:
    """`n` where `value` is `n * by`, `n << s` for `by` 2 to the `s`, or `n` for `by` 1."""
    if by == 1:
        return value
    product = value.owner
    k = number(product.rhs) if isinstance(product, clike.BinaryOp) else None
    if k is None or not isinstance(product, clike.BinaryOp):
        return None
    shifted = product.op.data == "<<" and 0 <= k < 64 and 1 << k == by
    return product.lhs if shifted or (product.op.data == "*" and k == by) else None


def count_of(
    test: clike.BinaryOp, at: int, loop: Operation, steps: Steps, temps: Temps
) -> SSAValue | None:
    """How many times round the loop goes, where it ends once `test`'s sides are equal: a
    variable started at `b` and stepped by `k`, tested after its step against `b + n *
    k`, goes round `n` times; one that counts down by 1, tested against 1 before its step
    or 0 after it, as many times as it starts at, its place given for a read of it."""
    for side, end in ((test.lhs, test.rhs), (test.rhs, test.lhs)):
        found = offset(side.owner, at, steps, temps)
        if found is None or not invariant(end, loop):
            continue
        place, steps_past = found
        by = steps[place][0]
        if by == -1 and number(end) == 1 - steps_past:
            return place
        n = ends_at(end, start(loop, place), by) if steps_past == 1 else None
        if n is not None:
            return n
    return None


def ends_at(end: SSAValue, began: clike.AssignOp | None, by: int) -> SSAValue | None:
    """`n` where `end` is `b + n * by`, for `b` what `began` starts a variable at, and
    `end` of the variable's type, so that `n * by` counts what a step of it counts. In a
    whole number narrower than a pointer it may wrap, and the loop end after fewer than
    `n` times, unless `by` is 1."""
    sum_ = end.owner
    if began is None or not isinstance(sum_, clike.BinaryOp) or sum_.op.data != "+":
        return None
    kind = clike.bare(clike.held(began.place))
    if clike.bare(end.type) != kind:
        return None
    # ponytail: a number of 64 bits is taken for an address, which wraps in no array.
    if isinstance(kind, clike.IntType) and kind.bits.data < 64 and by != 1:
        return None
    for base, rest in ((sum_.lhs, sum_.rhs), (sum_.rhs, sum_.lhs)):
        if same(base, began.value) and (n := times(rest, by)) is not None:
            return n
    return None


def reads_of(
    loop: clike.WhileOp | clike.DoOp,
    statements: Sequence[Operation],
    gone: Sequence[Operation],
    steps: Steps,
    temps: Temps,
) -> list[tuple[clike.ReadOp, SSAValue, int, int]] | None:
    """Each read of a stepped variable, or of a `q` set to one a step on, in a statement of
    the loop that stays: the variable, the steps it has taken there beyond the index's
    count, and the number a step adds. None where one is not a read whose steps `offset`
    can say."""
    found = []
    uses = [use.operation for place in [*steps, *temps] for use in place.uses]
    for op in uses:
        holder = loop.body.block.find_ancestor_op_in_block(op)
        if holder is None or holder in gone:
            continue
        ahead = offset(op, statements.index(holder), steps, temps)
        if ahead is None or not isinstance(op, clike.ReadOp):
            return None
        found.append((op, ahead[0], ahead[1], steps[ahead[0]][0]))
    return found
