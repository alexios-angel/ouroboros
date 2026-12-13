"""Asks what one function gives back, without running it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import SAT, Answer, check
from ouroboros.symbolic.engine import Engine
from ouroboros.symbolic.explore import RETURNED, Manager, loop_bound
from ouroboros.symbolic.state import State
from ouroboros.symbolic.summaries import Summaries

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis


def call(
    analysis: Analysis, entry: int, arguments: Sequence[Expr | int] = (), loops: int = 16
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
    manager = Manager(engine, start, [loop_bound(loops)]).run()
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
