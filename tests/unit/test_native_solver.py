"""The compiled search must give what the Python gives: answer, values and steps."""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_solver import TESTS, random_expr

from ouroboros.solver import expr as E
from ouroboros.solver import native
from ouroboros.solver.blast import Blaster
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import check

BUDGET = 20_000


@pytest.fixture
def compiled(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The compiled search in use for one test, whatever the environment says."""
    monkeypatch.delenv("OURO_PURE", raising=False)
    native.library.cache_clear()
    if native.library() is None:
        native.library.cache_clear()
        pytest.skip("no compiled solver is built: uv run tools/build_native.py")
    yield
    native.library.cache_clear()


def python(conditions: list[Expr], budget: int) -> tuple[int, list[tuple[str, int]], int]:
    """What `PythonSolver.search` works out, and the steps it took."""
    blaster = Blaster()
    for condition in conditions:
        blaster.sat.add([blaster.bits(condition)[0]])
    found = blaster.sat.solve(budget)
    steps = blaster.sat.steps
    if found is None:
        return native.SPENT, [], steps
    if not isinstance(found, list):
        return native.NO, [], steps
    model = [
        (name, sum(1 << at for at, bit in enumerate(bits) if found[bit]))
        for name, bits in blaster.unknowns.items()
    ]
    return native.YES, model, steps


def rust(conditions: list[Expr], budget: int) -> tuple[int, list[tuple[str, int]], int]:
    got = native.search(conditions, budget)
    assert got is not None, conditions
    return got[0], list(got[1].items()), got[2]


def question(rng: random.Random, widths: tuple[int, ...], depth: int) -> list[Expr]:
    width = rng.choice(widths)
    return [
        rng.choice(TESTS)(random_expr(rng, width, depth), random_expr(rng, width, depth))
        for _ in range(rng.randint(1, 4))
    ]


@pytest.mark.usefixtures("compiled")
@pytest.mark.parametrize(
    ("widths", "depth", "cases"), [((1, 2, 5, 8, 13), 3, 300), ((32, 64, 70), 2, 12)]
)
def test_compiled_search_is_the_python_search(
    widths: tuple[int, ...], depth: int, cases: int
) -> None:
    rng = random.Random(20261214)
    answers = set()
    for _ in range(cases):
        conditions = question(rng, widths, depth)
        want = python(conditions, BUDGET)
        assert rust(conditions, BUDGET) == want, conditions
        answers.add(want[0])
        # The budget runs out at the same step in both.
        for budget in {want[2] - 1, want[2] // 2} - {-1}:
            assert rust(conditions, budget) == python(conditions, budget), (conditions, budget)
    assert answers >= {native.NO, native.YES}


@pytest.mark.usefixtures("compiled")
def test_answers_do_not_depend_on_the_build(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(7)
    questions = [question(rng, (1, 8, 16), 3) for _ in range(60)]
    with_it = [check(conditions, BUDGET, "python") for conditions in questions]
    monkeypatch.setenv("OURO_PURE", "1")
    native.library.cache_clear()
    assert [check(conditions, BUDGET, "python") for conditions in questions] == with_it


@pytest.mark.usefixtures("compiled")
def test_a_stale_build_is_not_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    edited = tmp_path / "sat.py"
    edited.write_text(native.SOURCES["sat.py"].read_text() + "# edited\n")
    monkeypatch.setitem(native.SOURCES, "sat.py", edited)
    native.library.cache_clear()
    assert native.library() is None


def test_pure_leaves_the_python_to_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OURO_PURE", "1")
    native.library.cache_clear()
    try:
        assert native.search([E.eq(E.var("x", 8), E.const(3, 8))], BUDGET) is None
    finally:
        native.library.cache_clear()
