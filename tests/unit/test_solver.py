"""Bit-vector expressions and the solver."""

from __future__ import annotations

import builtins
import random
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from ouroboros._ouro import Exprs
from ouroboros.core.bits import mask
from ouroboros.solver import expr as E
from ouroboros.solver import solve
from ouroboros.solver.solve import SAT, UNKNOWN, UNSAT, Answer, check, same

BINARY = (E.add, E.sub, E.mul, E.and_, E.or_, E.xor, E.shl, E.lshr, E.ashr, E.udiv, E.urem)
TESTS = (E.eq, E.ult, E.slt, E.ule, E.sle, E.ne)


def random_expr(rng: random.Random, width: int, depth: int, names: str = "xyz") -> E.Expr:
    def smaller() -> E.Expr:
        return random_expr(rng, width, depth - 1, names)

    if depth == 0 or rng.random() < 0.2:
        if rng.random() < 0.3:
            return E.const(rng.getrandbits(width), width)
        return E.var(rng.choice(names) + str(width), width)
    pick = rng.randrange(8)
    if pick < 5:
        return rng.choice(BINARY)(smaller(), smaller())
    if pick == 5:
        return E.not_(smaller())
    if pick == 6:
        return E.ite(rng.choice(TESTS)(smaller(), smaller()), smaller(), smaller())
    wide = E.concat(smaller(), smaller())
    grown = rng.choice((E.zext, E.sext))(wide, 2 * width + 1)
    return E.extract(grown, rng.randrange(width + 1), width)


def test_same_expression_is_the_same_object() -> None:
    x, y = E.var("x", 32), E.var("y", 32)
    assert E.add(x, y) is E.add(y, x)
    assert E.add(E.add(x, E.const(1, 32)), E.const(2, 32)) is E.add(x, E.const(3, 32))
    assert E.xor(x, x) is E.const(0, 32) and E.and_(x, E.const(0xFFFFFFFF, 32)) is x
    assert E.add(x, y).names == {"x", "y"}


def test_an_expression_says_what_it_is_made_of() -> None:
    x, low = E.var("x", 32), E.const(-1, 200)
    part = E.extract(x, 8, 16)
    assert (part.op, part.width, part.args, part.value) == ("extract", 16, (x,), 8)
    assert (x.op, x.value, x.args, x.is_const) == (E.VAR, "x", (), False)
    assert (low.op, low.value, low.const, low.is_const) == (E.CONST, mask(200), mask(200), True)
    assert part.args[0] is x and E.not_(part).value is None
    assert repr(E.concat(part, E.const(0x1F, 8))) == "concat(extract(x:32, 8), 0x1f:8)"


@pytest.mark.parametrize(
    "build",
    [
        lambda x, y: E.add(x, y),
        lambda x, y: E.ite(x, y, y),
        lambda x, y: E.ite(E.eq(x, x), x, y),
        lambda x, y: E.extract(x, 4, 5),
        lambda x, y: E.extract(x, 0xFFFFFFFF, 1),
        lambda x, y: E.extract(x, 4, 0),
        lambda x, y: E.zext(y, 8),
        lambda x, y: E.sext(y, 8),
        lambda x, y: E.var("z", 0),
        lambda x, y: E.const(1, 0),
        lambda x, y: x.const,
        # Of another table, where the same number is another expression.
        lambda x, y: E.add(x, Exprs().var("x", 8)),
        lambda x, y: E.evaluate([Exprs().var("x", 8)], {}),
    ],
)
def test_what_does_not_fit_is_refused(build: Callable[[E.Expr, E.Expr], object]) -> None:
    with pytest.raises(ValueError):
        build(E.var("x", 8), E.var("y", 16))


def test_unknowns_of_one_name_are_one_number() -> None:
    narrow, wide = E.var("x", 8), E.var("x", 16)
    answer = check([E.eq(E.zext(narrow, 16), wide), E.eq(narrow, E.const(0x34, 8))])
    assert (answer.status, answer.model, answer.by) == (SAT, {"x": 0x34}, "zorn")
    # The narrower one has the low bits of the wider.
    assert check([E.ne(E.extract(wide, 0, 8), narrow)]).status == UNSAT


def test_an_answer_is_not_a_truth_value() -> None:
    with pytest.raises(TypeError):
        bool(Answer(UNKNOWN))


@pytest.mark.parametrize("width", [1, 3, 4, 5])
def test_search_agrees_with_trying_every_value(width: int) -> None:
    # Whatever the expression, "can it equal this number" has the answer brute force gives.
    rng = random.Random(width)
    for _ in range(60):
        tree = random_expr(rng, width, 3)
        target = E.const(rng.getrandbits(width), width)
        names = sorted(tree.names)
        reachable = False
        for packed in range(1 << (width * len(names))):
            model = {n: packed >> (width * i) & mask(width) for i, n in enumerate(names)}
            if E.evaluate([tree], model)[0] == target.const:
                reachable = True
                break
        answer = check([E.eq(tree, target)])
        assert answer.status == (SAT if reachable else UNSAT), tree
        if reachable:
            assert E.evaluate([tree], answer.model)[0] == target.const, tree


def test_identities_are_proved_and_a_wrong_one_gets_a_witness() -> None:
    x, y = E.var("x", 32), E.var("y", 32)
    # Two ways to write a sum, with and without carries.
    mixed = E.add(E.xor(x, y), E.shl(E.and_(x, y), E.const(1, 32)))
    assert same(mixed, E.add(x, y)).status == UNSAT
    assert same(E.sub(E.or_(x, y), E.and_(x, y)), E.xor(x, y)).status == UNSAT
    wrong = same(E.or_(x, y), E.add(x, y))
    assert wrong.status == SAT
    a, b = wrong.model["x"], wrong.model["y"]
    assert (a | b) != (a + b) & 0xFFFFFFFF


def test_division_and_shifts_at_the_edges() -> None:
    x, y = E.var("x", 8), E.var("y", 8)
    # x = (x / y) * y + x % y whenever y is not zero.
    whole = E.add(E.mul(E.udiv(x, y), y), E.urem(x, y))
    assert check([E.ne(y, E.const(0, 8)), E.ne(whole, x)]).status == UNSAT
    assert check([E.eq(y, E.const(0, 8)), E.ne(E.udiv(x, y), E.const(0xFF, 8))]).status == UNSAT
    # A shift by the width or more leaves nothing, or the sign.
    assert check([E.ule(E.const(8, 8), y), E.ne(E.shl(x, y), E.const(0, 8))]).status == UNSAT
    filled = E.ite(E.slt(x, E.const(0, 8)), E.const(0xFF, 8), E.const(0, 8))
    assert check([E.ule(E.const(8, 8), y), E.ne(E.ashr(x, y), filled)]).status == UNSAT


def test_budget_gives_unknown_not_a_guess() -> None:
    x, y = E.var("x", 32), E.var("y", 32)
    hard = [E.eq(E.mul(x, y), E.const(0x7FFFFFFF, 32)), E.ult(E.const(1, 32), x), E.ult(x, y)]
    assert check(hard, budget=50).status == UNKNOWN


def test_same_question_same_model() -> None:
    x, y = E.var("x", 16), E.var("y", 16)
    question = [E.eq(E.add(E.mul(x, E.const(3, 16)), y), E.const(1000, 16)), E.ult(y, x)]
    first = check(question)
    # Worked out a second time, not remembered from the first.
    solve._ANSWERED.clear()
    assert first.status == SAT and first == check(question)


def test_a_question_asked_again_is_not_searched_again(monkeypatch: pytest.MonkeyPatch) -> None:
    searches = []
    search = solve.ZornSolver.search

    def counted(self: solve.ZornSolver, conditions: list[E.Expr], budget: int) -> Answer:
        searches.append(budget)
        return search(self, conditions, budget)

    monkeypatch.setattr(solve.ZornSolver, "search", counted)
    x, y = E.var("x", 16), E.var("y", 16)
    question = [E.eq(E.add(E.mul(x, E.const(5, 16)), y), E.const(1234, 16)), E.ult(y, x)]
    first = check(question, solver="zorn")
    values = dict(first.model)
    assert first.status == SAT and first.by == "zorn" and searches == [solve.BUDGET]
    # An asker may change the values it was given; the next one still gets what was found.
    first.model.clear()
    again = check(question, solver="zorn")
    assert (again.status, again.model, again.by) == (SAT, values, "zorn")
    assert searches == [solve.BUDGET]
    # Another budget is another question.
    assert check(question, 50, "zorn").status == UNKNOWN and searches == [solve.BUDGET, 50]


def test_what_the_search_gives_up_on_is_asked_of_a_second_solver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, y = E.var("x", 16), E.var("y", 16)
    question = [E.eq(E.add(E.mul(x, E.const(5, 16)), y), E.const(1234, 16)), E.ult(y, x)]
    values = {"x": 246, "y": 4}
    asked = []

    class Other:
        name = "other"

        def available(self) -> bool:
            return True

        def search(self, conditions: list[E.Expr], budget: int) -> Answer:
            asked.append(budget)
            return Answer(SAT, dict(values), self.name)

    solve.registry.discover("solvers")
    monkeypatch.setitem(solve.registry._plugins["solvers"], "other", Other())
    monkeypatch.setattr(solve, "_ANSWERED", {})
    # With no second solver, what the search gives up on stays unknown.
    monkeypatch.setattr(solve, "second", lambda: None)
    assert check(question, 50).status == UNKNOWN and asked == []
    monkeypatch.setattr(solve, "second", lambda: "other")
    answer = check(question, 50)
    assert (answer.status, answer.model, answer.by) == (SAT, values, "other")
    # Asked again it is not searched again, and a solver that is named is asked alone.
    assert check(question, 50).by == "other" and asked == [50]
    assert check(question, 50, "zorn").status == UNKNOWN
    # What the search answers itself is never passed on.
    assert check(question).by == "zorn" and asked == [50]


def test_z3_is_told_where_its_library_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On its own it begins in the current folder. A stand-in for it says what it was told."""
    (tmp_path / "z3.py").write_text("import builtins\nraise ImportError(builtins.Z3_LIB_DIRS)\n")
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "z3", raising=False)
    monkeypatch.delattr(builtins, "Z3_LIB_DIRS", raising=False)
    with pytest.raises(ImportError) as said:
        solve.registry.get("solvers", "z3").search([], 1)
    assert all(Path(folder).is_absolute() for folder in said.value.args[0])
    assert not hasattr(builtins, "Z3_LIB_DIRS"), "what this process imports later is not ours"


def test_z3_and_zorn_agree() -> None:
    # Runs only where the optional package is installed. `./check` runs this file with it.
    pytest.importorskip("z3")
    rng = random.Random(11)
    x, y = E.var("x", 32), E.var("y", 32)
    mixed = E.add(E.xor(x, y), E.shl(E.and_(x, y), E.const(1, 32)))
    assert same(mixed, E.add(x, y), solver="z3").status == UNSAT
    for _ in range(40):
        tree = random_expr(rng, 5, 3)
        question = [E.eq(tree, E.const(rng.getrandbits(5), 5))]
        assert check(question, solver="z3").status == check(question, solver="zorn").status


def test_known_bits_answer_without_a_search() -> None:
    x = E.var("x", 8)
    odd = E.or_(E.shl(x, E.const(1, 8)), E.const(1, 8))
    assert E.known_bits(odd) == (0, 1)
    answer = check([E.eq(odd, E.const(4, 8))])
    assert answer.status == UNSAT and answer.by == "bits"
