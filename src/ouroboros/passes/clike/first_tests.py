"""A `do ... while (t)` as the `while (t)` it was, where its first test is known to hold.

A compiler that turns a loop round leaves the first test before it, as an `if`, or leaves it
out where it sees how the loop starts. The `if` goes, and the loop asks at its top again.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial

from xdsl.ir import Operation, Region, SSAValue
from xdsl.rewriter import Rewriter

from ouroboros.dialects import clike
from ouroboros.dialects.clike import OPPOSITE
from ouroboros.passes.clike.effects import always_works, effects
from ouroboros.passes.clike.expressions import bits, expression, number, same, variable
from ouroboros.passes.clike.for_loops import start_of, started
from ouroboros.passes.clike.liveness import Lives, lives_of
from ouroboros.passes.clike.numbers import COMPARE, fit
from ouroboros.passes.clike.operators import MIRRORED
from ouroboros.passes.clike.statements import (
    assignment,
    away,
    jumps,
    statements_before,
    sunk,
    target,
    untouched,
    work_of,
)

# Places, each by the place that is read in its stead.
Alias = Mapping[SSAValue, SSAValue]


def copied(loop: clike.DoOp) -> Alias:
    """The place a `do` ends by copying another to, by that other, where nothing goes on
    to the test past the copy. Only a variable is one value in every expression, and
    reads of two types are never alike, so only a variable copied to one of its own type
    ever makes two tests alike."""
    last = loop.body.block.last_op
    assign = expression(last.value) if isinstance(last, clike.ExprOp) else None
    if not isinstance(assign, clike.AssignOp) or assign.op.data or jumps(loop, clike.ContinueOp):
        return {}
    read = assign.value.owner
    return {read.place: assign.place} if isinstance(read, clike.ReadOp) else {}


def read_as(loop: clike.DoOp, asks: Callable[[Alias], bool]) -> Alias | None:
    """The alias under which the test of a loop asks what `asks` wants: none, where it does as
    it stands, or the one of what the loop ends by copying."""
    return next((alias for alias in ({}, copied(loop)) if asks(alias)), None)


def opposite(test: SSAValue, tested: SSAValue, alias: Alias) -> bool:
    """Whether `test` asks the opposite of what `tested` asks, of the same values."""
    t, g = test.owner, tested.owner
    if (
        not isinstance(t, clike.BinaryOp)
        or not isinstance(g, clike.BinaryOp)
        or t.floating
        or g.floating
    ):
        return False
    sides = same(t.lhs, g.lhs, alias) and same(t.rhs, g.rhs, alias)
    return sides and OPPOSITE.get(g.op.data) == t.op.data


def given_back(
    late: clike.ReturnOp, early: clike.ReturnOp, starts: dict[SSAValue, clike.AssignOp]
) -> bool:
    """Whether `late` gives back what `early` does once each variable `starts` sets
    holds its number."""
    value, wanted = clike.expression_of(late.value), clike.expression_of(early.value)
    if value is None or wanted is None:
        return value is None and wanted is None
    read = value.owner
    if isinstance(read, clike.ReadOp) and read.place in starts:
        return number(wanted) == number(starts[read.place].value)
    kept = not any(isinstance(op, clike.ReadOp) and op.place in starts for op in late.value.walk())
    return kept and same(value, wanted)


def uninverted(loop: clike.DoOp) -> None:
    """`if (!t) return v; x = k; ... do { ... } while (t); return w;` as
    `x = k; ... while (t) { ... } return w;`: the `while` a compiler tests once before
    it goes in, where `w`, with each such `x` at its `k`, is `v`."""
    starts: dict[SSAValue, clike.AssignOp] = {}
    guard = loop.prev_op
    while guard is not None and (start := started(guard)) is not None:
        starts.setdefault(start.place, start)
        guard = guard.prev_op
    if not isinstance(guard, clike.IfOp) or guard.otherwise.block.first_op is not None:
        return
    early, late = clike.lone(guard.then.block), loop.next_op
    if not isinstance(early, clike.ReturnOp) or not isinstance(late, clike.ReturnOp):
        return
    test, tested = clike.expression_of(loop.cond), clike.expression_of(guard.cond)
    if test is None or tested is None:
        return
    alias = read_as(loop, partial(opposite, test, tested))
    if alias is None:
        return
    read = {
        alias.get(op.place, op.place) for op in loop.cond.walk() if isinstance(op, clike.ReadOp)
    }
    if read & starts.keys():
        return
    if given_back(late, early, starts):
        Rewriter.erase_op(guard)
        as_while(loop, alias)


def alike(a: SSAValue, b: SSAValue, alias: Alias) -> bool:
    """Whether two tests ask the same of the same values, `y < x` the same as `x > y`."""
    if same(a, b, alias):
        return True
    x, y = a.owner, b.owner
    if (
        not isinstance(x, clike.BinaryOp)
        or not isinstance(y, clike.BinaryOp)
        or x.floating
        or y.floating
    ):
        return False
    turned = MIRRORED.get(x.op.data) == y.op.data
    return turned and same(x.lhs, y.rhs, alias) and same(x.rhs, y.lhs, alias)


def rested(loop: clike.DoOp, lives: Lives | None) -> None:
    """`if (t) { x = e; do { ... } while (t); }` as `x = e; while (t) { ... }`, where `e`
    can be worked out whether or not it is needed, and nothing else reads `x`."""
    block = loop.parent_block()
    guard = None if block is None else block.parent_op()
    if block is None or not isinstance(guard, clike.IfOp) or guard.then.block is not block:
        return
    if lives is None or loop.next_op is not None or guard.otherwise.block.first_op is not None:
        return
    before = statements_before(loop)
    made = {assign.place: assign for op in before if (assign := assignment(op)) is not None}
    if len(made) != len(before) or not all(always_works(work_of(op)) for op in made.values()):
        return
    test, tested = clike.expression_of(loop.cond), clike.expression_of(guard.cond)
    if test is None or tested is None or effects(guard.cond.walk()):
        return
    if any(isinstance(op, clike.ReadOp) and op.place in made for op in guard.cond.walk()):
        return
    if not made.keys() <= lives.places - lives.after.get(guard, lives.places):
        return
    alias = read_as(loop, partial(alike, test, tested))
    if alias is not None:
        for op in [*before, loop]:
            op.detach()
        holder = guard.parent_block()
        assert holder is not None
        holder.insert_ops_before([*before, loop], guard)
        Rewriter.erase_op(guard)
        as_while(loop, alias)


def entered(loop: clike.DoOp) -> None:
    """`x = 0; do { ... } while (x != 7);` as `x = 0; while (x != 7) { ... }`, as the test
    holds of the number the loop starts with."""
    test = expression(loop.cond)
    if not isinstance(test, clike.BinaryOp) or test.op.data not in COMPARE:
        return
    counter, last = test.lhs.owner, number(test.rhs)
    if not isinstance(counter, clike.ReadOp) or not variable(counter.place) or last is None:
        return
    start = start_of(loop, counter.place)
    made = None if start is None else started(start)
    first = None if made is None else number(made.value)
    whole = clike.bare(test.rhs.type)
    if first is None or test.lhs.type != test.rhs.type or not isinstance(whole, clike.IntType):
        return
    kind = whole.bits.data, bool(whole.signed.data), 0
    if COMPARE[test.op.data](fit(first, kind), fit(last, kind)):
        sunk(as_while(loop, {}))


def kept_bits(value: SSAValue) -> tuple[SSAValue, int]:
    """What a whole number is cast from, and how many of its low bits the casts keep: it is
    0 where those are."""
    kept = bits(value)
    while (
        isinstance(made := value.owner, clike.CastOp) and min(bits(value), bits(made.operand)) > 1
    ):
        value = made.operand
        kept = min(kept, bits(value))
    return value, kept


def zero_or_not(test: SSAValue | None, symbol: str) -> tuple[SSAValue, int] | None:
    """The `kept_bits` of what a test compares with 0 by `symbol`."""
    op = None if test is None else test.owner
    if not isinstance(op, clike.BinaryOp) or op.op.data != symbol or number(op.rhs) != 0:
        return None
    value, kept = kept_bits(op.lhs)
    return (value, kept) if kept > 1 else None


def ends_with(outer: Operation | None, loop: Operation) -> bool:
    """Whether a turn of `outer` ends where `loop` does."""
    at: Operation | None = loop
    while at is not None and at is not outer and at.next_op is None:
        at = at.parent_op()
        if at is not outer and not isinstance(at, clike.IfOp):
            return False
    return at is outer and at is not None


def asked_before(setting: Operation, loop: clike.DoOp, kept: int) -> clike.IfOp | None:
    """The `if (v == 0) continue;` right before a `x = v;`, where that goes on past `loop`,
    the last of its turn, and asks for as many bits of `v` as `kept` and `x` hold."""
    guard, assign = setting.prev_op, assignment(setting)
    if assign is None or not isinstance(guard, clike.IfOp) or guard.otherwise.block.first_op:
        return None
    leave = clike.lone(guard.then.block)
    if not isinstance(leave, clike.ContinueOp) or not ends_with(target(leave), loop):
        return None
    asked = zero_or_not(clike.expression_of(guard.cond), "==")
    value, held = kept_bits(assign.value)
    if asked is None or not same(asked[0], value):
        return None
    return guard if asked[1] == min(held, kept, bits(assign.place)) else None


def ways_in(
    last: Operation | None, counter: SSAValue, after: list[Operation]
) -> list[Operation] | None:
    """The statements that set a variable last on each way through `last` and what comes
    before it, or None where a way has none. What comes after one of them goes to `after`."""
    while last is not None and untouched([last], counter):
        after.append(last)
        last = last.prev_op
    assign = assignment(last)
    if last is not None and assign is not None and assign.place is counter:
        return [last]
    if not isinstance(last, clike.IfOp):
        return None
    ends = [arm.block.last_op for arm in (last.then, last.otherwise)]
    each = [ways_in(end, counter, after) for end in ends if not away(end, frozenset())]
    if any(found is None for found in each):
        return None
    return [setting for found in each for setting in found or ()]


def spare(statements: list[Operation], loop: Operation, function: clike.FuncOp) -> bool:
    """Whether statements only set variables that nothing reads after `loop`, and may be done
    where they were not."""
    lives = lives_of(function, steps=True)
    if lives is None:
        return False
    late = lives.after.get(loop, lives.places)
    made = [assign for op in statements if (assign := assignment(op)) is not None]
    return len(made) == len(statements) and all(
        assign.place in lives.places - late and always_works(work_of(assign)) for assign in made
    )


def sure(loop: clike.DoOp, function: clike.FuncOp) -> None:
    """`if (t) { ...; if (v == 0) continue; x = v; } else { ...; x = 7; } do { ... } while
    (x != 0);` as `if (t) { ...; x = v; } else { ...; x = 7; } while (x != 0) { ... }`, where
    the turn of the loop around it ends there: each way in asks what the test does, or is
    sure of its answer."""
    asked = zero_or_not(clike.expression_of(loop.cond), "!=")
    read = None if asked is None else asked[0].owner
    if asked is None or not isinstance(read, clike.ReadOp):
        return
    after: list[Operation] = []
    settled = ways_in(loop.prev_op, read.place, after) if variable(read.place) else None
    if not settled:
        return
    guards = {}
    for setting in settled:
        assign = assignment(setting)
        known = None if assign is None else number(assign.value)
        if (known or 0) % (1 << min(asked[1], bits(read.place))):
            continue
        guard = asked_before(setting, loop, asked[1])
        if guard is None:
            return
        guards[setting] = guard
    if guards and not spare([*after, *guards], loop, function):
        return
    for guard in guards.values():
        Rewriter.erase_op(guard)
    sunk(as_while(loop, {}))


def as_while(loop: clike.DoOp, alias: Alias) -> clike.WhileOp:
    """Makes `loop` a `while`, whose test reads each place `alias` maps as the place it maps
    to."""
    for op in list(loop.cond.walk()):
        if isinstance(op, clike.ReadOp) and op.place in alias:
            op.set_operands([alias[op.place]])
    cond, body = Region(), Region()
    loop.cond.move_blocks(cond)
    loop.body.move_blocks(body)
    made = clike.WhileOp(regions=[cond, body])
    Rewriter.replace_op(loop, made)
    return made
