"""Decides whether bit-vector conditions can hold together.

The cheap answers come first: conditions that folded to a constant, then a
few guessed values, then what is known of single bits. Only then is a solver
asked: [Zorn](https://github.com/alexios-angel/zorn), which is built in.
Every answer is one of three: they can hold (with values that make them
hold), they cannot, or the step budget ran out. The last is never taken for
either of the others.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from ouroboros.core.bits import mask
from ouroboros.core.registry import register_solver, registry
from ouroboros.solver import expr as E
from ouroboros.solver.expr import Expr

SAT: Final = "sat"
UNSAT: Final = "unsat"
UNKNOWN: Final = "unknown"
# Steps as Zorn counts them. So many take about a third of a second.
BUDGET: Final = 10_000_000


@dataclass(frozen=True, slots=True)
class Answer:
    status: str
    # A value for every unknown in the question, when the status is `sat`.
    model: dict[str, int] = field(default_factory=dict)
    # What answered: "fold", "guess" or "bits" for the cheap layers, else the solver's name.
    by: str = ""

    def __bool__(self) -> bool:
        raise TypeError("compare the status: an unknown answer is neither yes nor no")


# What was answered, by the question: the solver, its budget and the numbers of the
# conditions. Asked again, a question would be worked out the same way, so it is given
# the answer it got.
_ANSWERED: dict[tuple[object, ...], Answer] = {}
ANSWERS_KEPT: Final = 4096


def check(conditions: Sequence[Expr], budget: int = BUDGET, solver: str | None = None) -> Answer:
    """Whether the one-bit `conditions` can all be true at once.

    `solver` names the one plugin to search with when the cheap layers do not
    answer. With none named Zorn goes first, and what it gives up on is asked
    of `second()`.
    """
    assert all(condition.width == 1 for condition in conditions)
    live = [condition for condition in dict.fromkeys(conditions) if condition is not E.TRUE]
    if any(condition is E.FALSE for condition in live):
        return Answer(UNSAT, by="fold")
    if not live:
        return Answer(SAT, {}, "fold")
    if solver not in (None, ZornSolver.name):
        return _answer(live, budget, solver)
    kept = _kept(live, budget, ZornSolver.name)
    other = second() if solver is None and kept.status == UNKNOWN else None
    if other is not None:
        kept = _kept(live, budget, other)
    # Each asker gets values of its own, to change as it likes.
    return Answer(kept.status, dict(kept.model), kept.by)


def _kept(live: list[Expr], budget: int, solver: str) -> Answer:
    """What `solver` answers, worked out the first time the question is asked."""
    key = (solver, budget, *(condition.number for condition in live))
    kept = _ANSWERED.get(key)
    if kept is None:
        if len(_ANSWERED) >= ANSWERS_KEPT:
            _ANSWERED.clear()
        kept = _answer(live, budget, solver)
        _ANSWERED[key] = kept
    return kept


def _answer(live: list[Expr], budget: int, solver: str) -> Answer:
    """What `check` gives for conditions that are neither settled nor empty."""
    guess = E.guess(live)
    if guess is not None:
        return Answer(SAT, guess, "guess")
    if E.is_ruled_out(live):
        return Answer(UNSAT, by="bits")
    chosen = registry.get("solvers", solver)
    answer: Answer = chosen.search(live, budget)
    if answer.status == SAT:
        # Whoever searched, the values are checked here before anyone trusts them.
        widths = E.unknowns(live)
        model = {name: answer.model.get(name, 0) & mask(widths[name]) for name in widths}
        assert all(E.evaluate(live, model)), f"{chosen.name} gave values that do not fit"
        return Answer(SAT, model, chosen.name)
    return answer


def second() -> str | None:
    """The solver asked what Zorn gives up on: Z3, when it is installed."""
    z3 = registry.get("solvers", "z3")
    return z3.name if z3.available() else None


@register_solver
class ZornSolver:
    """The solver that is built in. Always present."""

    name = "zorn"

    def available(self) -> bool:
        return True

    def search(self, conditions: Sequence[Expr], budget: int) -> Answer:
        status, model = E.search(conditions, budget)
        return Answer(status, model, self.name)


def same(a: Expr, b: Expr, budget: int = BUDGET, solver: str | None = None) -> Answer:
    """Asks whether `a` and `b` can differ: `unsat` means they are equal for every input."""
    return check([E.ne(a, b)], budget, solver)
