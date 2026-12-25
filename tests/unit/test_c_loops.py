"""Loops left right before what only the next turn reads: the test comes last where nothing
could tell, and stays where something could."""

from __future__ import annotations

from collections.abc import Callable

from tests.unit.test_c_passes import U32, Built, jumping
from xdsl.ir import SSAValue

from ouroboros.dialects import c
from ouroboros.dialects.c import NameOp

Made = Callable[["Turn"], SSAValue]


class Turn(Built):
    """`while (1) { s(x); y = t(); if (y == 7) break; x = ...; } return ...;`."""

    def __init__(self) -> None:
        super().__init__(returns=U32)
        self.x, self.y = self.local("x"), self.local("y")

    def named(self) -> SSAValue:
        """What the program keeps in `g`."""
        properties = {"text": c.StringAttr("g")}
        return self.read(self.add(NameOp(properties=properties, result_types=[c.LValueType(U32)])))

    def step(self, place: SSAValue, op: str = "-") -> SSAValue:
        return self.assign(place, self.const(1), op)

    def text(self, *last: Made, test: Made | None = None, after: Made | None = None) -> str:
        with self.loop(self.const(1)):
            self.statement(self.call("s", self.read(self.x)))
            self.statement(self.assign(self.y, self.call("t")))
            asked = self.binary("==", self.read(self.y), self.const(7)) if not test else test(self)
            with self.branch(asked):
                self.jump(c.BreakOp)
            for each in last:
                self.statement(each(self))
        self.returning(after(self) if after else self.const(0))
        printed = self.printed("c_operators", "c_loops")
        return " ".join(printed.split()).partition("uint32_t y; ")[2]


STAYS = "while (1) { s(x); y = t(); if ("


def test_what_only_the_next_turn_reads_is_set_before_the_test() -> None:
    number = Turn().text(lambda f: f.assign(f.x, f.const(5)))
    assert number == "do { s(x); y = t(); x = 5; } while (y != 7); return 0; }"
    assert "x = g; } while (y != 7);" in Turn().text(lambda f: f.assign(f.x, f.named()))
    both = Turn().text(
        lambda f: f.assign(f.x, f.binary("+", f.read(f.y), f.const(3))), lambda f: f.step(f.x)
    )
    assert both.startswith(STAYS)  # one variable set twice


def test_a_test_of_a_counter_asks_of_what_it_is_next() -> None:
    def asks(symbol: str, last: int) -> Made:
        return lambda f: f.binary(symbol, f.read(f.x), f.const(last))

    down = Turn().text(lambda f: f.step(f.x), test=asks("==", 1))
    assert down == "do { s(x); y = t(); x--; } while (x != 0); return 0; }"
    # One less than nothing is the largest number there is.
    assert "while (x != 0xffffffff)" in Turn().text(lambda f: f.step(f.x), test=asks("==", 0))
    assert "while (x != 0)" in Turn().text(lambda f: f.step(f.x, "+"), test=asks("==", 2**32 - 1))
    # What is next is not less than a number whenever it is not less now,
    assert Turn().text(lambda f: f.step(f.x), test=asks("<", 1)).startswith(STAYS)
    # and what it is set to says nothing of what it was.
    set_anew = Turn().text(lambda f: f.assign(f.x, f.const(5)), test=asks("==", 1))
    assert set_anew.startswith(STAYS)


def test_what_something_else_could_tell_is_set_after_the_test() -> None:
    def five(f: Turn) -> SSAValue:
        return f.assign(f.x, f.const(5))

    # The value it holds when the loop is left is read.
    assert Turn().text(five, after=lambda f: f.read(f.x)).startswith(STAYS)
    # A division by nothing, a pointer that leads nowhere or a call may only come after it.
    for made in (
        lambda f: f.binary("/", f.const(9), f.read(f.y)),
        lambda f: f.read(f.deref(f.y)),
        lambda f: f.call("u"),
    ):
        assert Turn().text(lambda f, made=made: f.assign(f.x, made(f))).startswith(STAYS)
    # The test itself does something, which may change what is read.
    assert Turn().text(five, test=lambda f: f.call("v")).startswith(STAYS)


def test_a_loop_that_begins_with_its_test_has_one_already() -> None:
    f = Turn()
    with f.loop(f.const(1)):
        jumping(f, f.y, c.BreakOp)
        jumping(f, f.y, c.BreakOp)
        f.statement(f.assign(f.x, f.const(5)))
    assert "while (!y) { if (y) break; x = 5; }" in " ".join(f.printed("c_loops").split())
