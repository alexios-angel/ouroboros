"""Loops that walk an array by pointers, or count down to 1, written as a `for` over an
index from 0.

A compiler makes the index of `for (i = 0; i < n; i++) ... p[i] ...` into what is
cheaper to step: a pointer that moves along the array, tested against where the array
ends, or a count of the times left, tested against 1. Each variable such a loop adds a
number to once a time round is worked out again from the index, `v + i * k`, and the
loop is written as the `for` it was: `for (i = 0; i < n; i++) total += strlen(p[i * 2 +
1]);`. A `do` runs once before it tests, so the loop is only written so where the code
before it shows `n` is at least 1, as a compiler's test before a loop it turned round
does. A `while` and a `for` may run no times at all, so there it is enough that `n` is
unsigned.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple, cast

from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.passes.clike.expressions import (
    bits,
    drop,
    expression,
    number,
    reads,
    same,
    tree,
    variable,
)
from ouroboros.passes.clike.loops import as_for, invariant, more, sets, setting
from ouroboros.passes.clike.numbers import fit
from ouroboros.passes.clike.statements import LOOPS, assignment, jumps, untouched

# Names an index takes: the first one the function does not use. ponytail: a fourth loop
# in one function keeps its shape; loops that follow one another could share a name.
INDEXES = ("i", "j", "k")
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


def walks(function: clike.FuncOp) -> list[clike.ForOp]:
    """Each loop of the function that `walked` writes as a `for`, the outermost first, so
    that an outer loop's index takes the first name."""
    found = [walked(op, function) for op in list(function.walk())]
    return [loop for loop in found if loop is not None]


def walked(loop: Operation, function: clike.FuncOp) -> clike.ForOp | None:
    """`loop` written as `for (i = 0; i < n; i++)`, where `walk_of` finds what it does and
    the function leaves the index a name."""
    if isinstance(loop, clike.ForOp):
        return for_walked(loop, function)
    if not isinstance(loop, clike.WhileOp | clike.DoOp):
        return None
    walk = walk_of(loop)
    name = free(function)
    if walk is None or name is None:
        return None
    if not alike([read[1] for read in walk.reads], clike.held(walk.count)):
        return None
    bounds: list[Operation] = []
    n = bound(walk.count, bounds)
    index = declared(function, name, n.type)
    for found in walk.reads:
        stepped(*found, index)
    places = erased(walk.gone)
    made = for_of(index, bounds, n, loop.body)
    Rewriter.replace_op(loop, made)
    for place in places:
        if not place.uses and isinstance(place.owner, clike.LocalOp):
            Rewriter.erase_op(place.owner)
    settled(made, walk)
    return made


def for_walked(loop: clike.ForOp, function: clike.FuncOp) -> clike.ForOp | None:
    """`for (x = a; t; x++) { ... }` looked at by `walked` as `x = a; while (t) { ...; x++;
    }`, and left as it was where that is no walk, or a part of the `for` is left out."""
    if not all(part.blocks for part in (loop.init, loop.cond, loop.step)):
        return None
    start, step, cond, body = Region(), Region(), Region(), Region()
    loop.init.move_blocks(start)
    loop.step.move_blocks(step)
    loop.cond.move_blocks(cond)
    loop.body.move_blocks(body)
    first, last = clike.ExprOp(regions=[start]), clike.ExprOp(regions=[step])
    body.block.add_op(last)
    put([first], loop)
    opened = clike.WhileOp(regions=[cond, body])
    Rewriter.replace_op(loop, opened)
    made = walked(opened, function)
    if made is None:
        as_for(first, opened, last)
    return made


def alike(read: Sequence[SSAValue], kind: Attribute) -> bool:
    """Whether each whole number of `read`, variables the loop steps and reads, is of the
    index's type `kind`, so that what the index works out for it is worked out as the loop
    worked it out."""
    held = [clike.bare(clike.held(v)) for v in read]
    return all(not isinstance(t, clike.IntType) or t == clike.bare(kind) for t in held)


def settled(loop: clike.ForOp, walk: Walk) -> None:
    """Right after the loop, each variable it stepped that is read later given the value
    its steps left it; each read of one written as the value it starts with, where `given`
    can; and what is added to a pointer in the loop written as its index."""
    # Each goes right after the loop, before those already there. What counted the turns down
    # goes first, to end up after all that read it.
    for v, by, less in sorted(walk.last, key=lambda one: one[0] is not walk.count):
        finished(loop, v, 0 if v is walk.count else by, less)
    for v in walk.stepped:
        given(v, loop)
        added_up(v, loop)
    for op in [op for op in loop.body.walk() if isinstance(op, clike.DerefOp | clike.SubscriptOp)]:
        flattened(op)


def added_up(v: SSAValue, loop: Operation) -> None:
    """`v = 3; v++;` after a loop as `v = 4;`."""
    first = loop.next_op
    while isinstance(first, clike.ExprOp) and untouched([first], v):
        first = first.next_op
    made, step = assignment(first), None
    if made is not None and first is not None and first.next_op is not None:
        step = setting(first.next_op)
    known, wide = None if made is None else number(made.value), bits(v)
    if made is None or known is None or step is None or not made.place is step.place is v:
        return
    by = more(step, None, wide) if wide and bits(made.value) == wide else None
    if by is not None:
        number_op = cast(clike.ConstOp, made.value.owner)
        number_op.properties["value"] = IntAttr((known + by) % (1 << wide))
        Rewriter.erase_op(cast(Operation, step.parent_op()))


# What a loop does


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
    while holder is not None and not isinstance(holder, LOOPS):
        holder = holder.parent_op()
    return holder is not None


# Whether the loop runs at least once


def positive(value: SSAValue) -> SSAValue:
    """`value` without the casts around it that keep every number above 0."""
    while isinstance(cast := value.owner, clike.CastOp):
        kind, given = clike.bare(cast.result.type), clike.bare(cast.operand.type)
        if not isinstance(kind, clike.IntType) or not isinstance(given, clike.IntType):
            break
        if given.bits.data - given.signed.data > kind.bits.data - kind.signed.data:
            break
        value = cast.operand
    return value


def source(value: SSAValue) -> SSAValue:
    """The variable a count is read from, through casts that keep every number above 0,
    or the count itself."""
    read = positive(value).owner
    return read.place if isinstance(read, clike.ReadOp) else value


def entered(loop: Operation, count: SSAValue) -> bool:
    """Whether the code before `loop` shows `count` is at least 1 as the loop starts: the
    function is left where the variable it is read from is below 1, or the loop is in the
    branch taken where that variable is above 0. A variable set to another on the way is
    followed to that one."""
    place = source(count)
    statement = loop
    while variable(place):
        before = statement.prev_op
        if before is None:
            return within(statement, place)
        if left(before, place):
            return True
        made = assignment(before)
        if made is not None and made.place is place:
            place = source(made.value)
        elif isinstance(before, clike.LabelOp) or sets(place, before):
            return False
        statement = before
    return False


def left(statement: Operation, place: SSAValue) -> bool:
    """Whether a statement is `if (x <= 0) return ...;`, `if (x < 1)` or, for an unsigned
    `x`, `if (x == 0)`, for `place` the variable `x`."""
    return (
        isinstance(statement, clike.IfOp)
        and isinstance(clike.lone(statement.then.block), clike.ReturnOp)
        and statement.otherwise.block.first_op is None
        and tested(statement, place, {("<=", 0), ("<", 1), ("==", 0)})
    )


def within(first: Operation, place: SSAValue) -> bool:
    """Whether `first` begins the branch an `if (x > 0)`, `if (x >= 1)` or, for an unsigned
    `x`, `if (x != 0)` takes, for `place` the variable `x`."""
    branch = first.parent_op()
    return (
        isinstance(branch, clike.IfOp)
        and first.parent_region() is branch.then
        and tested(branch, place, {(">", 0), (">=", 1), ("!=", 0)})
    )


def tested(branch: clike.IfOp, place: SSAValue, tests: set[tuple[str, int | None]]) -> bool:
    """Whether a branch tests a variable by one of `tests` against a number of its own
    type: by `==` or `!=` only where the type is unsigned, as a signed number other than
    0 may still be below 1."""
    test = expression(branch.cond)
    kind = clike.bare(clike.held(place))
    if not isinstance(test, clike.BinaryOp) or not isinstance(kind, clike.IntType):
        return False
    equal = test.op.data in ("==", "!=")
    return (
        reads(test.lhs, place)
        and clike.bare(test.rhs.type) == kind
        and (test.op.data, number(test.rhs)) in tests
        and not (equal and kind.signed.data)
    )


# Writing the loop as a `for`


def free(function: clike.FuncOp) -> str | None:
    """The first of `INDEXES` that no text the function holds is, so that an index of
    that name hides no variable, global or function."""
    used = {
        attr.data
        for op in function.walk()
        for attr in op.properties.values()
        if isinstance(attr, StringAttr)
    }
    return next((name for name in INDEXES if name not in used), None)


def bound(count: SSAValue, into: list[Operation]) -> SSAValue:
    """What the index is tested against, of the type the index takes: a read of the
    variable that counts down, or a copy of the count without the casts that keep every
    number above 0, which the code before the loop shows it is, converted back to the type
    the loop's end is worked out in, so that no `i * k` overflows where that end does
    not."""
    if isinstance(count.type, clike.LValueType):
        return load(count, into)
    n = copy_of(positive(count), into)
    if n.type == count.type:
        return n
    widened = clike.CastOp(
        operands=[n], properties={"implicit": IntAttr(1)}, result_types=[count.type]
    )
    into.append(widened)
    return widened.result


def declared(function: clike.FuncOp, name: str, kind: Attribute) -> SSAValue:
    """A new local variable, put after the function's parameters and other variables."""
    local = clike.LocalOp(
        properties={"sym_name": StringAttr(name)},
        regions=[Region()],
        result_types=[clike.LValueType(kind)],
    )
    block = function.body.block
    first = next(op for op in block.ops if not isinstance(op, clike.LocalOp | clike.ParamOp))
    block.insert_op_before(local, first)
    return local.result


def copy_of(value: SSAValue, into: list[Operation]) -> SSAValue:
    """A copy of the expression that works out `value`, its operations added to `into`."""
    owner = value.owner
    if not isinstance(owner, Operation) or isinstance(owner, clike.LocalOp | clike.ParamOp):
        return value
    mapping = {old: copy_of(old, into) for old in dict.fromkeys(owner.operands)}
    made = owner.clone(value_mapper=mapping)
    into.append(made)
    return made.results[0]


def load(place: SSAValue, into: list[Operation]) -> SSAValue:
    """A read of `place`, added to `into`."""
    read = clike.ReadOp(operands=[place], result_types=[clike.held(place)])
    into.append(read)
    return read.result


def binary(symbol: str, lhs: SSAValue, rhs: SSAValue | int, into: list[Operation]) -> SSAValue:
    """`lhs symbol rhs`, added to `into`. A number given as an int is one of the type of
    `lhs`; two whole numbers are worked out in the wider type, the unsigned one where both
    are as wide, as C works out numbers as wide as an `int` or wider."""
    if isinstance(rhs, int):
        constant = clike.ConstOp(properties={"value": IntAttr(rhs)}, result_types=[lhs.type])
        into.append(constant)
        rhs = constant.result
    kind = lhs.type
    if isinstance(kind, clike.IntType) and isinstance(rhs.type, clike.IntType):
        kind = max(kind, rhs.type, key=lambda t: (t.bits.data, not t.signed.data))
    properties = {"op": StringAttr(symbol)}
    op = clike.BinaryOp(operands=[lhs, rhs], properties=properties, result_types=[kind])
    into.append(op)
    return op.result


def put(ops: Sequence[Operation], before: Operation) -> None:
    """`ops` put right before `before`, in its block."""
    block = before.parent_block()
    assert block is not None
    block.insert_ops_before(ops, before)


def stepped(read: clike.ReadOp, v: SSAValue, ahead: int, by: int, index: SSAValue) -> None:
    """`read` made a read of `v` with the steps it has taken there added: as many as the
    index counts and `ahead` more, each adding `by`."""
    ops: list[Operation] = []
    taken = load(index, ops)
    if ahead:
        taken = binary("+", taken, ahead, ops)
    if abs(by) != 1:
        taken = binary("*", taken, abs(by), ops)
    value = binary("+" if by > 0 else "-", load(v, ops), taken, ops)
    put(ops, read)
    read.result.replace_all_uses_with(value)
    Rewriter.erase_op(read)


def erased(statements: Sequence[Operation]) -> list[SSAValue]:
    """The statements taken away; and the variables they set, for one only they set to
    go with them."""
    places = [made.place for statement in statements if (made := assignment(statement))]
    for statement in dict.fromkeys(statements):
        Rewriter.erase_op(statement)
    return list(dict.fromkeys(places))


def for_of(index: SSAValue, bounds: list[Operation], n: SSAValue, body: Region) -> clike.ForOp:
    """`for (i = 0; i < n; i++)` over the statements of `body`, with `bounds` what works
    out `n`."""
    kind = clike.held(index)
    zero = clike.ConstOp(properties={"value": IntAttr(0)}, result_types=[kind])
    plain = {"op": StringAttr("")}
    begin = clike.AssignOp(operands=[index, zero.result], properties=plain, result_types=[kind])
    read = clike.ReadOp(operands=[index], result_types=[kind])
    less = {"op": StringAttr("<")}
    test = clike.BinaryOp(operands=[read.result, n], properties=less, result_types=[clike.BOOL])
    up = {"op": StringAttr("+"), "post": IntAttr(1)}
    step = clike.StepOp(operands=[index], properties=up, result_types=[kind])
    regions = [
        Region(Block([zero, begin, clike.YieldOp(operands=[begin.result])])),
        Region(Block([read, *bounds, test, clike.YieldOp(operands=[test.result])])),
        Region(Block([step, clike.YieldOp(operands=[step.result])])),
        Region(),
    ]
    body.move_blocks(regions[3])
    return clike.ForOp(regions=regions)


def finished(loop: clike.ForOp, v: SSAValue, by: int, less: int) -> None:
    """`v += n * by;` right after the loop, for a variable it stepped that is read after
    it: `n - 1` times where its step comes after the test, which the last time round does
    not reach. The variable that counted the turns down, given with a `by` of 0, is set to
    the 0 or 1 it ends at."""
    test = expression(loop.cond)
    assert isinstance(test, clike.BinaryOp)
    ops: list[Operation] = []
    if by:
        n = copy_of(test.rhs, ops)
        if less:
            n = binary("-", n, less, ops)
        if abs(by) != 1:
            n = binary("*", n, abs(by), ops)
    else:
        ops.append(clike.ConstOp(properties={"value": IntAttr(less)}, result_types=[clike.held(v)]))
        n = ops[0].results[0]
    symbol = {"op": StringAttr("" if not by else "+" if by > 0 else "-")}
    add = clike.AssignOp(operands=[v, n], properties=symbol, result_types=[clike.held(v)])
    statement = clike.ExprOp(
        regions=[Region(Block([*ops, add, clike.YieldOp(operands=[add.result])]))]
    )
    block = loop.parent_block()
    assert block is not None
    block.insert_op_after(statement, loop)


def given(place: SSAValue, loop: clike.ForOp) -> None:
    """A local variable the loop no longer steps written as the value it starts with, and
    taken away, where it is set to that before the loop and is otherwise only read: once,
    or as a copy of another variable. A read before the set reads what C gives no meaning,
    and one after the loop would meet the step `finished` wrote there, which is no read."""
    began = start(loop, place)
    if (
        began is None
        or not isinstance(place.owner, clike.LocalOp)
        or began.value.type != clike.held(place)
    ):
        return
    found = [use.operation for use in place.uses if use.operation is not began]
    if not all(isinstance(op, clike.ReadOp) for op in found):
        return
    if len(found) > 1 and not isinstance(began.value.owner, clike.ReadOp):
        return
    for read in found:
        ops: list[Operation] = []
        value = copy_of(began.value, ops)
        put(ops, read)
        read.results[0].replace_all_uses_with(value)
        Rewriter.erase_op(read)
    statement = began.parent_op()
    assert statement is not None
    Rewriter.erase_op(statement)
    Rewriter.erase_op(place.owner)


# A pointer with whole numbers added to it, as an index


def flattened(op: clike.DerefOp | clike.SubscriptOp) -> None:
    """`*(p + a - 1)` as `p[a - 1]` and `(p + a)[k]` as `p[a + k]`: what is added to a
    pointer written as its index, the numbers last."""
    pointer = op.pointer if isinstance(op, clike.DerefOp) else op.base
    base, terms = summed(pointer)
    if isinstance(op, clike.SubscriptOp):
        terms.append(("+", op.index))
    ops: list[Operation] = []
    index = None if base is pointer else index_of(terms, ops)
    if index is None:
        return
    put(ops, op)
    old = list(op.operands)
    Rewriter.replace_op(
        op, clike.SubscriptOp(operands=[base, index], result_types=[op.result.type])
    )
    for value in old:
        drop(value)


def summed(value: SSAValue) -> tuple[SSAValue, list[tuple[str, SSAValue]]]:
    """The pointer of `p + a - b` and what is added to it and taken from it, in order."""
    terms: list[tuple[str, SSAValue]] = []
    while (
        isinstance(sum_ := value.owner, clike.BinaryOp)
        and sum_.op.data in ("+", "-")
        and isinstance(clike.bare(sum_.lhs.type), clike.PointerType)
        and isinstance(clike.bare(sum_.rhs.type), clike.IntType)
    ):
        terms.insert(0, (sum_.op.data, sum_.rhs))
        value = sum_.lhs
    return value, terms


def index_of(terms: list[tuple[str, SSAValue]], into: list[Operation]) -> SSAValue | None:
    """The index `a - b + 3` of what `+ a`, `+ 1`, `- b`, `+ 2` add to a pointer: what is
    not a number in its order, then the sum of the numbers. None where the first that is
    not a number is taken away, or there is none, or where two are added up in a type
    narrower than a pointer, which wraps where the pointer does not."""
    rest = [(symbol, term) for symbol, term in terms if number(term) is None]
    if not rest or rest[0][0] != "+":
        return None
    if len(terms) > 1 and any(bits(term) < 64 for _, term in rest):
        return None
    numbers = [
        (n if symbol == "+" else -n) for symbol, term in terms if (n := number(term)) is not None
    ]
    value = rest[0][1]
    for symbol, term in rest[1:]:
        value = binary(symbol, value, term, into)
    if total := sum(numbers):
        value = binary("+" if total > 0 else "-", value, abs(total), into)
    return value


def numbers_read(function: clike.FuncOp) -> None:
    """Read the number a variable is given once and for all where the variable is read: how
    often a loop goes round, whose count nothing steps once the loop has an index."""
    for local in [op for op in function.walk() if isinstance(op, clike.LocalOp)]:
        users = [use.operation for use in local.result.uses]
        sets = [op for op in users if not isinstance(op, clike.ReadOp)]
        given = given_once(sets[0]) if len(sets) == 1 else None
        if given is None or given.result.type != clike.held(local.result):
            continue
        for read in [op for op in users if isinstance(op, clike.ReadOp)]:
            reader = next(iter(read.result.uses)).operation
            Rewriter.replace_op(read, given.clone())
            multiplied(reader)
        statement = sets[0].parent_op()
        assert statement is not None
        Rewriter.erase_op(statement)
        Rewriter.erase_op(local)


def given_once(op: Operation) -> clike.ConstOp | None:
    """The number a statement gives a variable, and does nothing else."""
    assign = assignment(op.parent_op())
    if assign is not op or not isinstance(assign, clike.AssignOp) or assign.op.data:
        return None
    given = assign.value.owner
    return given if isinstance(given, clike.ConstOp) else None


def multiplied(op: Operation) -> None:
    """Work out a product of two numbers."""
    if isinstance(op, clike.BinaryOp) and op.op.data == "*":
        sides = number(op.lhs), number(op.rhs)
        kind = clike.bare(op.result.type)
        if sides[0] is not None and sides[1] is not None and isinstance(kind, clike.IntType):
            whole = fit(sides[0] * sides[1], (kind.bits.data, bool(kind.signed.data), 0))
            value = {"value": IntAttr(whole)}
            Rewriter.replace_op(op, clike.ConstOp(properties=value, result_types=[op.result.type]))
