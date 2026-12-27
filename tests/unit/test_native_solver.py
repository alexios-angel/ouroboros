"""The compiled solver must give what the Python gives: answer, values and steps."""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_solver import TESTS, random_expr

from ouroboros.core.bits import mask
from ouroboros.solver import expr as E
from ouroboros.solver import native, solve
from ouroboros.solver.blast import Blaster
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import SAT, UNSAT, check

BUDGET = 20_000
# The widest value the compiled cheap layers take; a wider one goes to the Python.
WORD = 128


@pytest.fixture
def compiled(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The compiled solver in use for one test, whatever the environment says."""
    monkeypatch.delenv("OURO_PURE", raising=False)
    native.library.cache_clear()
    if native.library() is None:
        native.library.cache_clear()
        pytest.skip("no compiled solver is built: uv run tools/build_native.py")
    yield
    native.library.cache_clear()


def pure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the rest of a test to the Python."""
    monkeypatch.setenv("OURO_PURE", "1")
    native.library.cache_clear()


def python(conditions: list[Expr], budget: int) -> tuple[int, dict[str, int], int]:
    """What `PythonSolver.search` works out, and the steps it took."""
    blaster = Blaster()
    for condition in conditions:
        blaster.sat.add([blaster.bits(condition)[0]])
    found = blaster.sat.solve(budget)
    steps = blaster.sat.steps
    if found is None:
        return native.SPENT, {}, steps
    if not isinstance(found, list):
        return native.NO, {}, steps
    model = {
        name: sum(1 << at for at, bit in enumerate(bits) if found[bit])
        for name, bits in blaster.unknowns.items()
    }
    return native.YES, model, steps


def rust(conditions: list[Expr], budget: int) -> tuple[int, dict[str, int], int]:
    got = native.search(conditions, budget)
    assert got is not None, conditions
    return got


def question(rng: random.Random, widths: tuple[int, ...], depth: int) -> list[Expr]:
    width = rng.choice(widths)
    return [
        rng.choice(TESTS)(random_expr(rng, width, depth), random_expr(rng, width, depth))
        for _ in range(rng.randint(1, 4))
    ]


def single_bits(rng: random.Random, widths: tuple[int, ...], depth: int) -> list[list[Expr]]:
    """Two questions about one bit of a random expression: can it be one, can it be zero."""
    tree = random_expr(rng, rng.choice(widths), depth)
    bit = E.extract(tree, rng.randrange(tree.width), 1)
    return [[bit], [E.not_(bit)]]


def ruled_out() -> list[list[Expr]]:
    """Questions that single bits decide, one for each rule `known_bits` has."""
    x, y = E.var("x", 8), E.var("y", 8)
    one, high = E.const(1, 8), E.const(0xF0, 8)
    even_x, even_y = E.and_(x, high), E.and_(y, high)
    return [
        [E.eq(even_x, one)],
        [E.eq(E.or_(x, E.const(0x0F, 8)), high)],
        [E.eq(E.xor(even_x, E.const(0x0F, 8)), E.const(0, 8))],
        [E.eq(E.not_(even_x), E.const(0, 8))],
        [E.eq(E.shl(x, E.const(4, 8)), one)],
        [E.eq(E.lshr(x, E.const(4, 8)), E.const(0x80, 8))],
        [E.eq(E.add(even_x, even_y), one)],
        [E.eq(E.sub(even_x, even_y), one)],
        [E.eq(E.mul(even_x, even_y), one)],
        [E.eq(E.ite(E.ult(x, y), even_x, even_y), one)],
        [E.eq(E.extract(even_x, 0, 4), E.const(1, 4))],
        [E.eq(E.concat(x, even_y), E.const(1, 16))],
        [E.eq(E.zext(x, 16), E.const(0x100, 16))],
    ]


def twins() -> list[Expr]:
    """Two unknowns of one name and two widths, which only the Python tells apart."""
    return [E.eq(E.zext(E.var("x", 8), 16), E.var("x", 16)), E.ult(E.var("x", 8), E.const(9, 8))]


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
    questions += [question(rng, (64, 128), 2) for _ in range(6)]
    for _ in range(60):
        questions += single_bits(rng, (4, 8, 33), 3)
    for _ in range(8):
        questions += single_bits(rng, (64, 100, 128, 130), 2)
    questions += [*ruled_out(), twins()]
    with_it = [check(conditions, BUDGET, "python") for conditions in questions]
    pure(monkeypatch)
    blasted = []
    monkeypatch.setattr(solve, "Blaster", lambda: blasted.append(1) or Blaster())
    without = [check(conditions, BUDGET, "python") for conditions in questions]
    assert with_it == without
    # The second round was worked out by the Python, not remembered from the first.
    assert blasted
    # Every layer answered some of them, so every layer was compared.
    assert {answer.by for answer in without} >= {"guess", "bits", "python"}
    assert {answer.status for answer in without} >= {SAT, UNSAT}
    assert {answer.by for answer in without[-14:-1]} == {"bits"}


@pytest.mark.usefixtures("compiled")
@pytest.mark.parametrize(
    ("widths", "depth", "cases"), [((1, 2, 5, 8, 13), 3, 300), ((32, 61, 63, 100, 128), 2, 80)]
)
def test_values_are_weighed_as_the_python_weighs_them(
    widths: tuple[int, ...], depth: int, cases: int
) -> None:
    rng = random.Random(11)
    seen = set()
    for _ in range(cases):
        conditions = question(rng, widths, depth)
        asked = native.question(conditions)
        assert asked is not None
        full = {name: mask(width) for name, width in asked.names.items()}
        some = {name: rng.getrandbits(width) for name, width in asked.names.items()}
        for model in (dict.fromkeys(asked.names, 0), full, some):
            fits = asked.fits(model)
            if fits is None:
                assert max(node.width for node in E.post_order(conditions)) > WORD
            else:
                assert fits == all(E.evaluate(conditions, model)), (conditions, model)
            seen.add(fits)
    assert seen >= {True, False}


@pytest.mark.usefixtures("compiled")
def test_unknowns_of_one_name_go_to_the_python() -> None:
    asked = native.question(twins())
    assert asked is not None
    assert asked.cheap() is None and asked.search(BUDGET) is None and asked.fits({"x": 3}) is None


@pytest.mark.usefixtures("compiled")
def test_emptying_the_library_changes_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(3)
    questions = [question(rng, (8, 16), 3) for _ in range(80)]
    kept = [native.search(conditions, BUDGET) for conditions in questions]
    monkeypatch.setattr(native, "LIMIT", 40)
    assert [native.search(conditions, BUDGET) for conditions in questions] == kept


@pytest.mark.usefixtures("compiled")
def test_a_question_from_before_an_emptying_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    x = E.var("x", 8)
    first = native.question([E.eq(x, E.const(3, 8))])
    assert first is not None and first.cheap() == native.NOTHING
    monkeypatch.setattr(native, "LIMIT", 0)
    assert native.question([E.ult(x, E.const(9, 8))]) is not None
    assert first.cheap() is None and first.search(BUDGET) is None and first.fits({"x": 3}) is None


@pytest.mark.usefixtures("compiled")
def test_a_stale_build_is_not_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    edited = tmp_path / "sat.py"
    edited.write_text(native.SOURCES["sat.py"].read_text() + "# edited\n")
    monkeypatch.setitem(native.SOURCES, "sat.py", edited)
    native.library.cache_clear()
    assert native.library() is None


@pytest.mark.usefixtures("compiled")
def test_a_build_from_other_rust_is_not_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest = json.loads((native.BUILT / "manifest.json").read_text())
    (tmp_path / manifest["library"]).symlink_to(native.BUILT / manifest["library"])
    monkeypatch.setattr(native, "BUILT", tmp_path)

    def loads() -> bool:
        (tmp_path / "manifest.json").write_text(json.dumps(manifest))
        native.library.cache_clear()
        return native.library() is not None

    assert loads()
    edited = next(iter(manifest["rust"]))
    manifest["rust"][edited] = "0" * 64
    assert not loads()


def test_pure_leaves_the_python_to_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    pure(monkeypatch)
    try:
        assert native.search([E.eq(E.var("x", 8), E.const(3, 8))], BUDGET) is None
    finally:
        native.library.cache_clear()
