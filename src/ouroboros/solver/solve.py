"""Decides whether bit-vector conditions can hold together.

The cheap answers come first: conditions that folded to a constant, then a
few guessed values, then what is known of single bits. Only then are the
conditions turned into clauses and searched. Every answer is one of three:
they can hold (with values that make them hold), they cannot, or the step
budget ran out. The last is never taken for either of the others.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from ouroboros.core.bits import mask
from ouroboros.core.registry import register_solver, registry
from ouroboros.solver import expr as E
from ouroboros.solver import native
from ouroboros.solver.blast import Blaster
from ouroboros.solver.expr import Expr

SAT: Final = "sat"
UNSAT: Final = "unsat"
UNKNOWN: Final = "unknown"
BUDGET: Final = 2_000_000


@dataclass(frozen=True, slots=True)
class Answer:
    status: str
    # A value for every unknown in the question, when the status is `sat`.
    model: dict[str, int] = field(default_factory=dict)
    # What answered: "fold", "guess" or "bits" for the cheap layers, else the solver's name.
    by: str = ""

    def __bool__(self) -> bool:
        raise TypeError("compare the status: an unknown answer is neither yes nor no")


def known_bits(root: Expr) -> tuple[int, int]:
    """Masks of the bits of `root` that are surely zero and surely one."""
    known: dict[int, tuple[int, int]] = {}
    for node in E.post_order([root]):
        full = mask(node.width)
        got = [known[arg.number] for arg in node.args]
        zeros = 0
        ones = 0
        op = node.op
        if op == E.CONST:
            zeros, ones = ~node.const & full, node.const
        elif op == "and":
            zeros, ones = got[0][0] | got[1][0], got[0][1] & got[1][1]
        elif op == "or":
            zeros, ones = got[0][0] & got[1][0], got[0][1] | got[1][1]
        elif op == "xor":
            zeros = (got[0][0] & got[1][0]) | (got[0][1] & got[1][1])
            ones = (got[0][0] & got[1][1]) | (got[0][1] & got[1][0])
        elif op == "not":
            zeros, ones = got[0][1], got[0][0]
        elif op in ("shl", "lshr") and node.args[1].is_const:
            by = node.args[1].const
            if op == "shl":
                zeros, ones = (got[0][0] << by | mask(by)) & full, got[0][1] << by & full
            else:
                zeros, ones = got[0][0] >> by | (full & ~(full >> by)), got[0][1] >> by
        elif op in ("add", "sub", "mul"):
            # The low bits that are zero in both stay zero.
            low = 0
            while (got[0][0] >> low) & (got[1][0] >> low) & 1 and low < node.width:
                low += 1
            zeros = mask(low)
        elif op == "ite":
            zeros, ones = got[1][0] & got[2][0], got[1][1] & got[2][1]
        elif op == "extract":
            assert isinstance(node.value, int)
            zeros, ones = got[0][0] >> node.value & full, got[0][1] >> node.value & full
        elif op == "concat":
            low_width = node.args[1].width
            zeros, ones = got[0][0] << low_width | got[1][0], got[0][1] << low_width | got[1][1]
        elif op == "zext":
            zeros, ones = got[0][0] | (full & ~mask(node.args[0].width)), got[0][1]
        elif op == "eq":
            a, b = got
            if (a[0] & b[1]) | (a[1] & b[0]):
                zeros = 1
        known[node.number] = (zeros & full, ones & full)
    return known[root.number]


def _guesses(names: dict[str, int]) -> list[dict[str, int]]:
    ordered = sorted(names)
    return [
        {name: 0 for name in ordered},
        {name: mask(names[name]) for name in ordered},
        {name: 1 for name in ordered},
        {name: (index + 2) & mask(names[name]) for index, name in enumerate(ordered)},
    ]


def widths(roots: Sequence[Expr]) -> dict[str, int]:
    """The width of every unknown under `roots`."""
    return {str(node.value): node.width for node in E.post_order(list(roots)) if node.op == E.VAR}


# What the search written here answered, by the question: its budget and the numbers of
# its conditions, which are never handed out twice. Asked again, a question would be
# worked out the same way, so it is given the answer it got. Whether the compiled search
# is in use is part of the question, so that neither build ever answers for the other.
# What a second solver answered is kept beside it, under that solver's name.
_ANSWERED: dict[tuple[object, ...], Answer] = {}
ANSWERS_KEPT: Final = 4096


def check(conditions: Sequence[Expr], budget: int = BUDGET, solver: str | None = None) -> Answer:
    """Whether the one-bit `conditions` can all be true at once.

    `solver` names the one plugin to search with when the cheap layers do not
    answer. With none named the search written here goes first, and what it
    gives up on is asked of `second()`.
    """
    assert all(condition.width == 1 for condition in conditions)
    live = [condition for condition in dict.fromkeys(conditions) if condition is not E.TRUE]
    if any(condition is E.FALSE for condition in live):
        return Answer(UNSAT, by="fold")
    if not live:
        return Answer(SAT, {}, "fold")
    if solver not in (None, PythonSolver.name):
        return _answer(live, budget, solver)
    numbers = tuple(condition.number for condition in live)
    here = (native.library() is None, budget, *numbers)
    kept = _kept(here, live, budget, PythonSolver.name)
    other = second() if solver is None and kept.status == UNKNOWN else None
    if other is not None:
        kept = _kept((other, budget, *numbers), live, budget, other)
    # Each asker gets values of its own, to change as it likes.
    return Answer(kept.status, dict(kept.model), kept.by)


def _kept(key: tuple[object, ...], live: list[Expr], budget: int, solver: str) -> Answer:
    """What `solver` answers, worked out the first time the question is asked."""
    kept = _ANSWERED.get(key)
    if kept is None:
        if len(_ANSWERED) >= ANSWERS_KEPT:
            _ANSWERED.clear()
        kept = _answer(live, budget, solver)
        _ANSWERED[key] = kept
    return kept


def _answer(live: list[Expr], budget: int, solver: str) -> Answer:
    """What `check` gives for conditions that are neither settled nor empty."""
    # The compiled layers, where they are built and take the question, give what these lines give.
    asked = native.question(live)
    cheap = None if asked is None else asked.cheap()
    if asked is None or cheap is None:
        names = widths(live)
        for guess in _guesses(names):
            if all(E.evaluate(live, guess)):
                return Answer(SAT, guess, "guess")
        if any(known_bits(condition)[0] & 1 for condition in live):
            return Answer(UNSAT, by="bits")
    else:
        names = asked.names
        if cheap == native.BITS:
            return Answer(UNSAT, by="bits")
        if cheap != native.NOTHING:
            return Answer(SAT, _guesses(names)[cheap - 1], "guess")
    chosen = registry.get("solvers", solver)
    answer: Answer = chosen.search(live, budget)
    if answer.status == SAT:
        # Whoever searched, the values are checked here before anyone trusts them.
        model = {name: answer.model.get(name, 0) & mask(names[name]) for name in sorted(names)}
        fits = None if asked is None else asked.fits(model)
        if fits is None:
            fits = all(E.evaluate(live, model))
        assert fits, f"{chosen.name} gave values that do not fit"
        return Answer(SAT, model, chosen.name)
    return answer


def second() -> str | None:
    """The solver asked what the search here gives up on: Z3, when it is installed.

    Asked first, Z3 took many times longer over the questions an analysis asks;
    asked second, it answers most of what the search leaves.
    """
    z3 = registry.get("solvers", "z3")
    return z3.name if z3.available() else None


@register_solver
class PythonSolver:
    """Turns the conditions into clauses and searches them. Always present."""

    name = "python"

    def available(self) -> bool:
        return True

    def search(self, conditions: Sequence[Expr], budget: int) -> Answer:
        # The compiled search, when one is built, gives what the lines after it give.
        compiled = native.search(conditions, budget)
        if compiled is not None:
            return Answer((UNSAT, SAT, UNKNOWN)[compiled[0]], compiled[1], self.name)
        blaster = Blaster()
        for condition in conditions:
            blaster.sat.add([blaster.bits(condition)[0]])
        found = blaster.sat.solve(budget)
        if found is None:
            return Answer(UNKNOWN, by=self.name)
        if not isinstance(found, list):
            return Answer(UNSAT, by=self.name)
        model = {
            name: sum(1 << at for at, bit in enumerate(bits) if found[bit])
            for name, bits in blaster.unknowns.items()
        }
        return Answer(SAT, model, self.name)


def same(a: Expr, b: Expr, budget: int = BUDGET, solver: str | None = None) -> Answer:
    """Asks whether `a` and `b` can differ: `unsat` means they are equal for every input."""
    return check([E.ne(a, b)], budget, solver)
