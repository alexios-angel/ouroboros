"""Which variables a statement needs that sets one in a part of its test it may not come to."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from tests.unit.test_clike_passes import Built
from xdsl.ir import SSAValue

from ouroboros.dialects import clike
from ouroboros.passes.clike.variables import Lives

Test = Callable[["Asking"], SSAValue]


class Asking(Built):
    """`if (...) { s(x); } else { s(x); }`, or with one arm that does not read `x`."""

    def __init__(self) -> None:
        super().__init__()
        self.x, self.y = self.local("x"), self.local("y")

    def both(self, symbol: str, right: SSAValue | None = None) -> SSAValue:
        """`y && (x = 1)`, or with another operator or right side."""
        return self.binary(symbol, self.read(self.y), right or self.set())

    def set(self) -> SSAValue:
        return self.assign(self.x, self.const(1))

    def denied(self, value: SSAValue) -> SSAValue:
        properties = {"op": clike.StringAttr("!")}
        return self.add(
            clike.UnaryOp(operands=[value], properties=properties, result_types=[clike.BOOL])
        )

    def needs(self, test: Test, reads: str) -> bool:
        """Whether `x` is needed before the `if`, whose arms in `reads` read it."""
        with self.branch(test(self)):
            if "then" in reads:
                self.statement(self.call("s", self.read(self.x)))
        branch = self.block.last_op
        assert isinstance(branch, clike.IfOp)
        if "else" in reads:
            with self.inside(branch.otherwise.block):
                self.statement(self.call("s", self.read(self.x)))
        return self.x in Lives(frozenset({self.x, self.y})).walked([branch])


@pytest.mark.parametrize(
    ("test", "then", "otherwise"),
    [
        (lambda f: f.both("&&"), False, True),
        (lambda f: f.both("||"), True, False),
        (lambda f: f.denied(f.both("&&")), True, False),
        (lambda f: f.both("&&", f.binary("||", f.read(f.y), f.set())), True, True),
        (lambda f: f.binary("==", f.both("&&"), f.const(0)), True, True),
        (lambda f: f.set(), False, False),
    ],
    ids=["and", "or", "not", "or in and", "compared", "always"],
)
def test_an_arm_needs_what_its_way_through_the_test_may_leave_unset(
    test: Test, then: bool, otherwise: bool
) -> None:
    assert Asking().needs(test, "then") == then
    assert Asking().needs(test, "else") == otherwise


@pytest.mark.parametrize(("symbol", "needed"), [("&&", False), ("||", True)])
def test_what_is_asked_next_reads_what_was_set_before(symbol: str, needed: bool) -> None:
    """`y && (x = 1) && x` asks for `x` only where it was set, `y && (x = 1) || x` not."""

    def test(f: Asking) -> SSAValue:
        return f.binary(symbol, f.both("&&"), f.read(f.x))

    assert Asking().needs(test, "") == needed


def test_one_side_of_a_choice_sets_for_that_side_alone() -> None:
    def chosen(f: Asking, other: SSAValue) -> SSAValue:
        return f.select(f.read(f.y), f.set(), other)

    assert Asking().needs(lambda f: chosen(f, f.const(0)), "then")
    assert not Asking().needs(lambda f: chosen(f, f.set()), "then")


def test_the_turns_of_a_loop_and_what_follows_it_are_two_ways() -> None:
    """`while (y && (x = 1)) s(x);` does not need `x`, and `s(x)` after it does."""
    f = Asking()
    with f.loop(f.both("&&")):
        f.statement(f.call("s", f.read(f.x)))
    f.statement(f.call("s", f.read(f.x)))
    loop, last = list(f.block.ops)[-2:]
    places = frozenset({f.x, f.y})
    assert f.x not in Lives(places).walked([loop])
    assert f.x in Lives(places).walked([loop, last])
