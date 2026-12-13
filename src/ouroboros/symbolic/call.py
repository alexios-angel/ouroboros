"""Asks what one function gives back, without running it."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import SAT, Answer, check
from ouroboros.symbolic.cost import Profile
from ouroboros.symbolic.engine import Engine, values_of
from ouroboros.symbolic.explore import RETURNED, Manager, loop_bound
from ouroboros.symbolic.state import State
from ouroboros.symbolic.summaries import Summaries

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis


def call(
    analysis: Analysis,
    entry: int,
    arguments: Sequence[Expr | int] = (),
    loops: int = 16,
    steps: int = 10_000,
    profile: Profile | None = None,
) -> list[tuple[State, Expr]]:
    """Every way the function at `entry` returns: the state there and the value it gives back.

    Arguments not given are unknowns named after their registers. A state
    carries the conditions under which its path is taken.
    """
    convention = analysis.conventions.default
    start = State(analysis)
    start.pc = entry
    for name, value in zip(convention.integer_arguments, arguments, strict=False):
        start.set_register(name, value)
    engine = Engine()
    engine.on_call = Summaries()
    engine.profile = profile
    manager = Manager(engine, start, [loop_bound(loops)]).run(steps)
    result = convention.integer_result
    assert result is not None, "the calling convention names no result register"
    return [(state, state.get_register(result)) for state in manager.stashes[RETURNED]]


def inputs_for(
    analysis: Analysis, entry: int, wanted: int, width: int = 32
) -> tuple[Answer, list[str]] | None:
    """Arguments that make the function at `entry` give back `wanted`, if some path allows it.

    Gives the first path's answer that is `sat`, with the names of the things
    on that path nothing modelled: when that list is not empty the answer
    rests on them and is not a proof. None when no path can give `wanted`.
    """
    for state, result in call(analysis, entry):
        question = [*state.path, E.eq(E.extract(result, 0, width), E.const(wanted, width))]
        answer = check(question)
        if answer.status == SAT:
            return answer, sorted(set(state.loose) & set(answer.model))
    return None


def jump_targets(
    analysis: Analysis, entry: int, address: int, blocks: int = 200, most: int = 256
) -> list[int] | None:
    """Every address the computed jump at `address` can go to, found by walking the
    function at `entry` with unknown arguments.

    None unless every path that reaches the jump gives a complete list.
    """
    program = analysis.program
    engine = Engine(budget=20_000)
    engine.on_call = Summaries()
    start = State(analysis)
    start.pc = entry
    active, found, reached = [start], set[int](), False
    bound = loop_bound(2)
    for _ in range(blocks):
        if not active:
            break
        state = active.pop()
        if bound(state) is not None:
            continue
        row = program.execute("SELECT stop FROM blocks WHERE start = ?", (state.pc,)).fetchone()
        here = row is not None and state.pc <= address < row[0]
        after = engine.step(state)
        if not here:
            active.extend(reversed(after.sat))
            continue
        reached = True
        found.update(going.pc for going in after.sat)
        for stuck, where in after.unconstrained:
            # A register nothing bounds can be anything: two samples show it
            # before hundreds of questions are asked.
            sample, _ = values_of(where, stuck.path, 2)
            if not all((at := program.segment_at(v)) is not None and at.executable for v in sample):
                return None
            values, complete = values_of(where, stuck.path, most)
            if not complete:
                return None
            found.update(values)
    else:
        # Paths were left unwalked: the list may be short.
        return None
    return sorted(found) if reached else None


def deciders(analysis: Analysis, entry: int, asked: Iterable[str]) -> list[str]:
    """Which of the library functions `asked` decide the path the function at `entry` takes.

    A function is named when a condition on some path rests on what a call of
    it gave back. The walk is short, so a long function may name fewer.
    """
    wanted = set(asked)
    found: set[str] = set()
    for state, _ in call(analysis, entry, loops=2, steps=200):
        for condition in state.path:
            for unknown in condition.names:
                # An unknown from a call is named after the callee and the place.
                name = unknown.rsplit("_", 2)[0]
                if name in wanted:
                    found.add(name)
    return sorted(found)
