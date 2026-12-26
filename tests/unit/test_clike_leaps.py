"""Jumps past tests that would fail anyway, on functions built by hand."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext

import pytest
from tests.unit.test_clike_passes import Built
from xdsl.ir import SSAValue

Work = Callable[["Leap"], None]


class Leap(Built):
    """`if (x == 1) { ...; if (y) goto L; s(); } if (x == 2) { r(); } L:`, or with other
    statements in the place of the last `if`."""

    def __init__(self) -> None:
        super().__init__()
        self.x, self.y = self.local("x"), self.local("y")

    def asks(self, symbol: str, number: int) -> SSAValue:
        return self.binary(symbol, self.read(self.x), self.const(number))

    def does(self, callee: str) -> None:
        self.statement(self.call(callee))

    def tested(self, symbol: str = "==", number: int = 2) -> None:
        with self.branch(self.asks(symbol, number)):
            self.does("r")

    def first(self, before: Work) -> None:
        with self.branch(self.asks("==", 1)):
            before(self)
            with self.branch(self.read(self.y)):
                self.leap("L")
            self.does("s")

    def text(self, between: Work, before: Work = lambda f: None, deeper: bool = False) -> str:
        with self.branch(self.read(self.y)) if deeper else nullcontext():
            self.first(before)
            between(self)
        self.label("L")
        self.does("t")
        return " ".join(self.printed("branches").split())


def both_sides(f: Leap) -> None:
    f.tested()
    f.block.last_op.otherwise.block.add_op(f.block.first_op.clone())


def another(f: Leap) -> None:
    with f.branch(f.binary("==", f.read(f.y), f.const(2))):
        f.does("r")


def set_first(place: str) -> Work:
    return lambda f: f.statement(f.assign(getattr(f, place), f.const(5)))


TESTED: Work = Leap.tested


@pytest.mark.parametrize(
    ("between", "before", "deeper"),
    [
        (TESTED, lambda f: None, False),
        (TESTED, lambda f: None, True),
        (lambda f: (f.tested(), f.tested(number=3)), lambda f: None, False),
        (TESTED, set_first("y"), False),
    ],
    ids=["one test", "out of an arm", "two tests", "after another variable is set"],
)
def test_a_jump_past_what_would_do_nothing_goes(between: Work, before: Work, deeper: bool) -> None:
    text = Leap().text(between, before, deeper)
    assert "goto" not in text and "L:" not in text
    assert ") { s(); }" in text and "x == 2" in text


@pytest.mark.parametrize(
    ("between", "before"),
    [
        (lambda f: f.tested(number=1), lambda f: None),
        (lambda f: f.tested("!=", 2), lambda f: None),
        (another, lambda f: None),
        (lambda f: f.does("r"), lambda f: None),
        (both_sides, lambda f: None),
        (TESTED, set_first("x")),
        (TESTED, lambda f: f.does("u")),
        (TESTED, lambda f: f.statement(f.assign(f.y, f.call("u")))),
    ],
    ids=[
        "the same",
        "another question",
        "another value",
        "no test",
        "an else",
        "it is set",
        "a call",
        "its result",
    ],
)
def test_a_jump_past_what_may_do_something_stays(between: Work, before: Work) -> None:
    assert "goto L;" in Leap().text(between, before)


def test_what_holds_more_branches_is_not_put_one_deeper() -> None:
    f = Leap()
    with f.branch(f.asks("==", 1)):
        with f.branch(f.read(f.y)):
            f.leap("L")
        f.does("s")
        f.tested(number=1)
    f.tested()
    f.label("L")
    assert "goto L;" in f.printed("branches")


def test_a_label_others_jump_to_stays() -> None:
    f = Leap()
    with f.branch(f.read(f.y)):
        f.leap("L")
    text = f.text(TESTED)
    assert text.count("goto L;") == 1 and "L:" in text
