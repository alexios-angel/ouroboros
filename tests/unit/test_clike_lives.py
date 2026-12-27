"""Which variables a statement needs: one that sets one in a part of its test it may not come to,
and one that goes elsewhere."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from tests.unit.test_clike_passes import Built
from xdsl.dialects.builtin import ArrayAttr, IntAttr, StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.dialects import clike
from ouroboros.passes.clike.build import TreeBuilder
from ouroboros.passes.clike.liveness import Lives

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


@pytest.mark.parametrize("sets", [True, False])
def test_a_sum_is_not_turned_round_where_its_left_side_sets_the_right(sets: bool) -> None:
    """`x = (x = 1) + x` is not `x += x = 1`, which reads the `x` of before."""
    f = Asking()
    left = f.set() if sets else f.assign(f.y, f.const(1))
    f.statement(f.assign(f.x, f.binary("+", left, f.read(f.x))))
    assert ("x += " in f.printed("operators")) is not sets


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


L = {"label": StringAttr("L")}


def body(*ops: Operation) -> Region:
    return Region(Block(ops))


def asked(place: SSAValue | None = None) -> Region:
    """The expression that reads a variable, or a number."""
    f = Built()
    return TreeBuilder.region(f.expression, f.const(1) if place is None else f.read(place))


def returned(place: SSAValue) -> clike.ReturnOp:
    return clike.ReturnOp(regions=[asked(place)])


# One of each statement there is.
EVERY: dict[type[Operation], Callable[[], Operation]] = {
    clike.ExprOp: lambda: clike.ExprOp(regions=[asked()]),
    clike.ReturnOp: lambda: clike.ReturnOp(regions=[asked()]),
    clike.ThrowOp: lambda: clike.ThrowOp(regions=[asked()]),
    clike.IfOp: lambda: clike.IfOp(regions=[asked(), body(), body()]),
    clike.WhileOp: lambda: clike.WhileOp(regions=[asked(), body(clike.BreakOp())]),
    clike.DoOp: lambda: clike.DoOp(regions=[body(clike.ContinueOp()), asked()]),
    clike.ForOp: lambda: clike.ForOp(regions=[body(), Region(), Region(), body()]),
    clike.SwitchOp: lambda: clike.SwitchOp(
        properties={"values": ArrayAttr([IntAttr(1)])}, regions=[asked(), body(), [body()]]
    ),
    clike.BreakOp: lambda: clike.LabelledOp(
        properties=L, regions=[body(clike.BreakOp(properties=L))]
    ),
    clike.ContinueOp: lambda: clike.WhileOp(regions=[asked(), body(clike.ContinueOp())]),
    clike.LabelledOp: lambda: clike.LabelledOp(properties=L, regions=[body()]),
    clike.LabelOp: lambda: clike.LabelOp(properties=L),
    clike.GotoOp: lambda: clike.LabelledOp(
        properties=L, regions=[body(clike.GotoOp(properties=L, regions=[Region()]))]
    ),
    clike.CommentOp: lambda: clike.CommentOp(properties={"text": StringAttr("a")}),
}


def test_every_statement_there_is_is_followed() -> None:
    assert EVERY.keys() == {op for op in clike.CLike.operations if issubclass(op, clike.Statement)}
    for made in EVERY.values():
        Lives(frozenset()).walked([made()])


def test_what_follows_a_throw_is_not_come_to() -> None:
    """`if (y) { throw y; } return x;` needs both, and what it throws, `y` alone."""
    f = Asking()
    thrown = clike.ThrowOp(regions=[asked(f.y)])
    lives = Lives(frozenset({f.x, f.y}))
    branch = clike.IfOp(regions=[asked(f.y), body(thrown), body()])
    assert lives.walked([branch, returned(f.x)]) == {f.x, f.y}
    assert lives.before[branch.then.block] == {f.y}


def test_a_break_with_a_name_goes_on_after_the_block_of_that_name() -> None:
    """`L: { while (1) { break L; } return y; } return x;` does not come to the `y`."""
    f = Asking()
    loop = clike.WhileOp(regions=[asked(), body(clike.BreakOp(properties=L))])
    named = clike.LabelledOp(properties=L, regions=[body(loop, returned(f.y))])
    assert Lives(frozenset({f.x, f.y})).walked([named, returned(f.x)]) == {f.x}


@pytest.mark.parametrize("before", [False, True], ids=["read after", "read before"])
def test_what_sets_a_variable_is_not_moved_past_what_reads_it(before: bool) -> None:
    """`x = (y = 7); g(y, x);` is not `g(y, y = 7)`, which passes the `y` of before, nor is
    `x = y; g(y = 7, x);` a `g(y = 7, y)`."""
    f = Asking()
    f.statement(f.assign(f.y, f.const(1)))
    f.statement(f.assign(f.x, f.read(f.y) if before else f.assign(f.y, f.const(7))))
    first = f.assign(f.y, f.const(7)) if before else f.read(f.y)
    f.statement(f.call("g", first, f.read(f.x)))
    called = "g(y = 7, x);" if before else "g(y, x);"
    assert called in f.printed("copies")
