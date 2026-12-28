"""Zorn against answers recorded from the solver it took the place of.

That one was written in Python, and is last there in commit 419502eec3f7.
`tests/recorded/solver.txt` has a line for each question: what it answered,
by what means, what each condition comes to when every other bit of the
unknowns is one, and the conditions as text.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_solver import TESTS, random_expr

from ouroboros.core.bits import mask
from ouroboros.solver import expr as E
from ouroboros.solver import solve
from ouroboros.solver.expr import Expr
from ouroboros.solver.solve import SAT, UNKNOWN, UNSAT, check

RECORDED = Path(__file__).parents[1] / "recorded/solver.txt"

# Operands that may change places stand in the order in which they were first
# built, so no other test may build one with these unknowns before.
NAMES = "XYZ"


def question(rng: random.Random, widths: tuple[int, ...], depth: int) -> list[Expr]:
    width = rng.choice(widths)

    def side() -> Expr:
        return random_expr(rng, width, depth, NAMES)

    return [rng.choice(TESTS)(side(), side()) for _ in range(rng.randint(1, 4))]


def single_bits(rng: random.Random, widths: tuple[int, ...], depth: int) -> list[list[Expr]]:
    """Two questions about one bit of a random expression: can it be one, can it be zero."""
    tree = random_expr(rng, rng.choice(widths), depth, NAMES)
    bit = E.extract(tree, rng.randrange(tree.width), 1)
    return [[bit], [E.not_(bit)]]


def ruled_out() -> list[list[Expr]]:
    """Questions that single bits decide, one for each rule `known_bits` has."""
    x, y = E.var("X8", 8), E.var("Y8", 8)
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


def questions() -> Iterator[list[Expr]]:
    rng = random.Random(20261214)
    for _ in range(150):
        yield question(rng, (1, 2, 5, 8, 13), 3)
    for _ in range(12):
        yield question(rng, (32, 64, 70, 128), 2)
    for _ in range(40):
        yield from single_bits(rng, (4, 8, 33), 3)
    for _ in range(8):
        yield from single_bits(rng, (64, 100, 128, 130), 2)
    yield from ruled_out()


def described(conditions: list[Expr]) -> str:
    """What each condition comes to when every other bit is one, and their text."""
    every_other = {name: mask(200) // 3 for condition in conditions for name in condition.names}
    values = "".join(map(str, E.evaluate(conditions, every_other)))
    return f"{values} {'; '.join(map(repr, conditions))}"


def test_answers_are_those_that_were_recorded() -> None:
    lines = [line.split(" ", 2) for line in RECORDED.read_text().splitlines()]
    seen = set()
    for (status, by, text), conditions in zip(lines, questions(), strict=True):
        assert described(conditions) == text
        answer = check(conditions, solver="zorn")
        # Zorn also answers what the other gave up on.
        assert answer.status == status or status == UNKNOWN, text
        assert answer.status != UNKNOWN and answer.by == by.replace("python", "zorn"), text
        seen.add((answer.status, answer.by))
    # Every way of answering answered some of them.
    assert seen >= {(SAT, "guess"), (UNSAT, "bits"), (SAT, "zorn"), (UNSAT, "zorn")}


def test_what_was_asked_before_changes_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = list(questions())
    first = [check(conditions, solver="zorn") for conditions in asked]
    monkeypatch.setattr(solve, "_ANSWERED", {})
    again = [check(conditions, solver="zorn") for conditions in reversed(asked)]
    assert again[::-1] == first
