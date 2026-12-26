"""Loops that test after a turn whose test is known to hold before it, on functions built by
hand."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

import pytest
from tests.unit.test_clike_passes import U32, Built, either
from xdsl.ir import Attribute, SSAValue

from ouroboros.dialects import clike

U8, S8 = clike.IntType.of(8), clike.IntType.of(8, True)
Work = Callable[["Written"], None]


class Written(Built):
    """`while (1) { if (a()) { v = g(); if (v == 0) continue; x = v; } else { x = 7; } do {
    s(x); x = h(); } while (x != 0); }`, or with something else in it."""

    def __init__(self, held: Attribute = U32) -> None:
        super().__init__(returns=U32)
        self.x, self.y, self.v = self.local("x"), self.local("y"), self.local("v", held)
        self.p = self.local("p", clike.PointerType(U32))

    def cast(self, value: SSAValue, kind: Attribute) -> SSAValue:
        return self.add(clike.CastOp(operands=[value], result_types=[kind]))

    def zero(self, symbol: str, place: SSAValue, kind: Attribute | None) -> SSAValue:
        value = self.read(place) if kind is None else self.cast(self.read(place), kind)
        return self.binary(symbol, value, self.const(0, value.type))

    def guard(self) -> None:
        with self.branch(self.zero("==", self.v, None)):
            self.jump(clike.ContinueOp)

    def value(self) -> SSAValue:
        value = self.read(self.v)
        return value if value.type == U32 else self.cast(value, U32)

    def first(self, guard: Work, after: Work) -> None:
        self.statement(self.assign(self.v, self.call("g")))
        guard(self)
        self.statement(self.assign(self.x, self.value()))
        after(self)

    def text(
        self,
        number: int = 7,
        kind: Attribute | None = None,
        guard: Work = guard,
        after: Work = lambda f: None,
        last: Work = lambda f: None,
        begins: Work = lambda f: None,
    ) -> str:
        with self.loop(self.const(1)):
            begins(self)
            either(
                self,
                self.call("a"),
                partial(self.first, guard, after),
                lambda: self.statement(self.assign(self.x, self.const(number))),
            )
            with self.repeat(self.zero("!=", self.x, kind)):
                self.statement(self.call("s", self.read(self.x)))
                self.statement(self.assign(self.x, self.call("h")))
            last(self)
        return " ".join(self.printed("c_loops").split()).partition("p; ")[2]


def test_a_loop_each_way_into_which_asks_its_test_is_a_while() -> None:
    assert Written().text() == (
        "while (1) { if (a()) { v = g(); x = v; } else { x = 7; } while (x != 0) { s(x); x = h();"
        " } } }"
    )


def set_after(f: Written) -> None:
    f.statement(f.assign(f.y, f.const(3)))


def read_next(f: Written) -> None:
    f.statement(f.call("r", f.read(f.y)))


def left(f: Written) -> None:
    with f.branch(f.zero("==", f.v, None)):
        f.jump(clike.BreakOp)


def another(f: Written) -> None:
    with f.branch(f.zero("==", f.y, None)):
        f.jump(clike.ContinueOp)


def busy(f: Written) -> None:
    f.statement(f.call("r"))


def test_what_is_set_past_the_question_may_be_set_without_it() -> None:
    text = Written().text(after=set_after)
    assert "x = v; y = 3; }" in text and "while (x != 0) {" in text and "continue" not in text


@pytest.mark.parametrize(
    ("held", "kind", "whiles"),
    [(S8, U8, True), (S8, None, True), (U32, U8, False), (clike.IntType.of(16), U8, False)],
    ids=["as many bits", "all of a small number", "fewer bits", "fewer of a small number"],
)
def test_both_have_to_ask_for_as_many_bits(
    held: Attribute, kind: Attribute | None, whiles: bool
) -> None:
    assert ("continue" not in Written(held).text(kind=kind)) == whiles


@pytest.mark.parametrize(
    "changes",
    [
        {"number": 0},
        {"held": S8, "number": 256, "kind": U8},
        {"guard": lambda f: None},
        {"guard": left},
        {"guard": another},
        {"after": busy},
        {"last": busy},
        {"after": set_after, "begins": read_next},
        {"after": lambda f: f.statement(f.assign(f.y, f.read(f.deref(f.p))))},
    ],
    ids=[
        "begins with 0", "with 0 in its low bits", "nothing is asked", "leaves the outer loop",
        "of another variable", "more is done", "the turn goes on", "read in the next turn",
        "an address is followed",
    ],
)  # fmt: skip
def test_a_loop_whose_first_test_may_fail_tests_last(changes: dict[str, Any]) -> None:
    f = Written(changes.pop("held", U32))
    assert "do { s(x); x = h(); } while (" in f.text(**changes)
