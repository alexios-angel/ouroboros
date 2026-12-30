"""Loops left right before what only the next turn reads: the test comes last where nothing
could tell, and stays where something could."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from tests.unit.test_c_source import needs_clang
from tests.unit.test_clike_passes import U32, Built, jumping
from tests.unit.test_to_clike import high
from xdsl.ir import SSAValue

from ouroboros.dialects import clike
from ouroboros.dialects.clike import NameOp
from ouroboros.passes.clike.expressions import same

Made = Callable[["Turn"], SSAValue]


class Turn(Built):
    """`while (1) { s(x); y = t(); if (y == 7) break; x = ...; } return ...;`."""

    def __init__(self) -> None:
        super().__init__(returns=U32)
        self.x, self.y = self.local("x"), self.local("y")

    def named(self) -> SSAValue:
        """What the program keeps in `g`."""
        properties = {"text": clike.StringAttr("g")}
        return self.read(
            self.add(NameOp(properties=properties, result_types=[clike.LValueType(U32)]))
        )

    def step(self, place: SSAValue, op: str = "-") -> SSAValue:
        return self.assign(place, self.const(1), op)

    def text(self, *last: Made, test: Made | None = None, after: Made | None = None) -> str:
        with self.loop(self.const(1)):
            self.statement(self.call("s", self.read(self.x)))
            self.statement(self.assign(self.y, self.call("t")))
            asked = self.binary("==", self.read(self.y), self.const(7)) if not test else test(self)
            with self.branch(asked):
                self.jump(clike.BreakOp)
            for each in last:
                self.statement(each(self))
        self.returning(after(self) if after else self.const(0))
        printed = self.printed("operators", "c_casts", "loops")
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
    # What is next is not less than a number whenever it is not less now, so that the test
    # takes the step once it has asked.
    assert "while (x-- >= 1)" in Turn().text(lambda f: f.step(f.x), test=asks("<", 1))
    # What it is set to says nothing of what it was.
    set_anew = Turn().text(lambda f: f.assign(f.x, f.const(5)), test=asks("==", 1))
    assert set_anew.startswith(STAYS)


def test_a_test_of_a_sum_asks_of_what_its_counter_is_next() -> None:
    def left(value: Made, *last: Made) -> str:
        text = Turn().text(*last, test=lambda f: f.binary(">", value(f), f.const(90)))
        return text.partition(" = t(); ")[2].partition(" return")[0]

    def more(value: SSAValue, f: Turn, by: int, times: int = 1) -> SSAValue:
        value = value if times == 1 else f.binary("*", value, f.const(times))
        return f.binary("+", value, f.const(by))

    def x(f: Turn) -> SSAValue:
        return f.read(f.x)

    def up(f: Turn) -> SSAValue:
        return f.step(f.x, "+")

    assert left(lambda f: more(x(f), f, 1), up) == "x++; } while (x <= 90);"
    assert left(lambda f: more(x(f), f, 3), up) == "x++; } while (x + 2 <= 90);"
    assert left(lambda f: more(x(f), f, 6, 6), up) == "x++; } while (x * 6 <= 90);"
    assert left(lambda f: more(x(f), f, 1), lambda f: f.step(f.x)) == (
        "x--; } while (x + 2 <= 90);"
    )
    by_four = left(lambda f: more(x(f), f, 4), lambda f: f.assign(f.x, f.const(4), "+"))
    assert by_four == "x += 4; } while (x <= 90);"

    less = left(lambda f: more(x(f), f, 2**32 - 1), lambda f: f.step(f.x))
    assert less == "x--; } while (x <= 90);"
    # A sum that is less than the step would be a difference.
    by_two = left(lambda f: more(x(f), f, 1), lambda f: f.assign(f.x, f.const(2), "+"))
    assert by_two.startswith("if (x + 1 > 90) break;")

    # Bits that are cut off are cut off either way, those that are added are not.
    def low(f: Turn) -> SSAValue:
        return f.add(clike.CastOp(operands=[x(f)], result_types=[clike.IntType.of(8)]))

    assert left(lambda f: more(low(f), f, 1), up) == "} while ((uint8_t)x++ + 1 <= 90);"
    # A difference is no sum.
    assert left(lambda f: f.binary("-", f.const(5), x(f)), up) == "} while (5 - x++ <= 90);"
    assert left(lambda f: f.binary("-", x(f), f.const(5)), up) == "} while (x++ - 5 <= 90);"


def test_a_test_takes_the_step_of_what_it_asks_for_alone() -> None:
    def item(f: Turn) -> SSAValue:
        return f.binary("==", f.read(f.deref(f.x)), f.const(7))

    def up(f: Turn) -> SSAValue:
        return f.step(f.x, "+")

    assert Turn().text(up, test=item).startswith("do { s(x); y = t(); } while (*x++ != 7);")
    # Where something else that is set reads it, it is set before that,
    also = Turn().text(up, lambda f: f.assign(f.y, f.read(f.x)), test=item)
    assert also.startswith(STAYS)
    # and a test that may not come to it does not take the step.
    maybe = Turn().text(up, test=lambda f: f.select(f.read(f.y), item(f), f.const(0)))
    assert maybe.startswith(STAYS)
    # A step by more than one has no such form.
    assert Turn().text(lambda f: f.assign(f.x, f.const(2), "+"), test=item).startswith(STAYS)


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


def also(f: Turn, made: Made | None) -> None:
    """One more statement, where one is wanted."""
    if made:
        f.statement(made(f))


def ahead(
    *late: Made,
    first: Made = lambda f: f.assign(f.y, f.call("t")),
    test: Made | None = None,
    leaving: Made | None = None,
    after: Made | None = None,
    again: bool = False,
) -> str:
    """`while (1) { y = t(); x = ...; if (y == 7) break; s(x); } return ...;`, with something
    else done `first` or before `leaving`, and with another way out before the call where it is
    left `again`."""
    f = Turn()
    with f.loop(f.const(1)):
        f.statement(first(f))
        for each in late:
            f.statement(each(f))
        with f.branch(test(f) if test else f.binary("==", f.read(f.y), f.const(7))):
            also(f, leaving)
            f.jump(clike.BreakOp)
        if again:
            jumping(f, f.x, clike.BreakOp)
        f.statement(f.call("s", f.read(f.x)))
    f.returning(after(f) if after else f.const(0))
    text = " ".join(f.printed("operators", "loops").split())
    return "while" + text.partition("while")[2]


def test_what_both_ways_begin_with_is_worked_out_on_each() -> None:
    def x(f: Turn) -> SSAValue:
        return f.read(f.x)

    def set_x(f: Turn) -> SSAValue:
        return f.assign(f.x, f.named())

    def long(f: Turn) -> SSAValue:
        total = f.named()
        for _ in range(12):
            total = f.binary("+", total, f.named())
        return f.assign(f.x, total)

    asked = "while (t() != 7) { x = g; s(x); }"
    assert ahead(set_x) == f"{asked} return 0; }}"
    assert ahead(set_x, after=x) == f"{asked} return g; }}"
    more = ahead(set_x, lambda f: f.step(f.x), after=x)
    assert more.startswith("while (1) {")  # a step is no plain assignment
    # What is only read there needs no second place, however long it is.
    assert ahead(long).startswith("while (t() != 7) {")
    # The other way out leaves with what it was before.
    stays = "while (1) { y = t(); x = "
    assert ahead(set_x, after=x, again=True).startswith(stays)
    assert ahead(long, after=x).startswith(stays)
    assert ahead(lambda f: f.assign(f.x, f.call("u"))).startswith(stays)
    assert ahead(set_x, test=lambda f: f.binary("==", f.read(f.y), x(f))).startswith(stays)
    assert ahead(set_x, test=lambda f: f.call("v", f.read(f.y))).startswith(stays)


def test_what_the_way_out_asks_for_is_worked_out_there_too() -> None:
    text = ahead(lambda f: f.assign(f.x, f.named()), leaving=lambda f: f.call("u", f.read(f.x)))
    assert text == "while (t() != 7) { x = g; s(x); } x = g; u(x); return 0; }"


def leaving(f: Turn, jump: Callable[[Turn], None]) -> None:
    """`if (x) { if (y) ...; u(); break; }`, with the jump given."""
    with f.branch(f.read(f.x)):
        with f.branch(f.read(f.y)):
            jump(f)
        f.statement(f.call("u"))
        f.jump(clike.BreakOp)


def way_out(jump: Callable[[Turn], None]) -> str:
    """`while (1) { if (x) { if (y) ...; u(); break; } s(); L:; v(); }`, after the loop pass
    and up to `s()`."""
    f = Turn()
    with f.loop(f.const(1)):
        leaving(f, jump)
        f.statement(f.call("s"))
        f.label("L")
        f.statement(f.call("v"))
    text = " ".join(f.printed("loops").split())
    return "while" + text.partition("while")[2].partition(" s();")[0]


def test_a_way_out_that_may_go_on_with_the_loop_stays_in_it() -> None:
    stays = "while (1) { if (x) { if (y) %s; u(); break; }"
    assert way_out(lambda f: f.jump(clike.ContinueOp)) == stays % "continue"
    assert way_out(lambda f: f.leap("L")) == stays % "goto L"
    # A jump to somewhere else does the same after the loop.
    assert way_out(lambda f: f.leap("M")) == "while (!x) {"


def test_a_test_asks_for_what_a_variable_becomes_and_not_for_what_changes_it() -> None:
    text = ahead(lambda f: f.assign(f.x, f.named()), first=lambda f: f.assign(f.y, f.const(3), "*"))
    assert text == "while ((y *= 3) != 7) { x = g; s(x); } return 0; }"


def test_a_loop_that_begins_with_its_test_has_one_already() -> None:
    f = Turn()
    with f.loop(f.const(1)):
        jumping(f, f.y, clike.BreakOp)
        jumping(f, f.y, clike.BreakOp)
        f.statement(f.assign(f.x, f.const(5)))
    assert "while (!y) { if (y) break; x = 5; }" in " ".join(f.printed("loops").split())


# A loop its own test guards, which needs no guard as a `while`, and those near it that do.
RESTED = {
    "if (a < 50) { int t = g; do { t = t * 3 + a; g = t; a++; } while (a < 50); } return a;": (
        "uint32_t local_1 = g; while (param_1 < 50) { local_1 = local_1 * 3 + param_1; g = "
        "local_1; param_1++; } return param_1;"
    ),
    "if (a < b) { int t = g; do { t = t * 3 + a; h = t; a++; } while (b > a); } return a;": (
        "uint32_t local_1 = g; while (param_1 < param_2) { local_1 = local_1 * 3 + param_1; h"
        " = local_1; param_1++; } return param_1;"
    ),
    "if (a < b) { int t = m[a & 3]; do { t = t * 3 + a; h = t; a++; } while (a < b); } return a;": (
        "if (param_1 >= param_2) return param_1; uint32_t local_1 = ((uint32_t *)m)[param_1 &"
        " 0x3]; do { local_1 = local_1 * 3 + param_1; h = local_1; param_1++; } while "
        "(param_1 < param_2); return param_1;"
    ),
    "if (a < b) { int t = g; h = 4; do { t = t * 3 + a; h = t; a++; } while (a < b); } return a;": (
        "if (param_1 >= param_2) return param_1; h = 4; uint32_t local_1 = g; do { local_1 = "
        "local_1 * 3 + param_1; h = local_1; param_1++; } while (param_1 < param_2); return "
        "param_1;"
    ),
    "if (a < b) { int t = g; do { t = t * 3 + a; h = t; a++; } while (a < b); } else h = 4; "
    "return a;": (
        "if (param_1 >= param_2) { h = 4; return param_1; } uint32_t local_1 = g; do { "
        "local_1 = local_1 * 3 + param_1; h = local_1; param_1++; } while (param_1 < "
        "param_2); return param_1;"
    ),
    "if (a < b) { int t = g; do { t = t * 3 + a; h = t; a++; } while (a < b); h = 4; } return a;": (
        "if (param_1 >= param_2) return param_1; uint32_t local_1 = g; do { local_1 = local_1"
        " * 3 + param_1; h = local_1; param_1++; } while (param_1 < param_2); h = 4; return "
        "param_1;"
    ),
    "if (a < b) { int t = g; do { t = t * 3 + a; h = t; a++; } while (a <= b); } return a;": (
        "if (param_1 >= param_2) return param_1; uint32_t local_1 = g; do { local_1 = local_1"
        " * 3 + param_1; h = local_1; param_1++; } while (param_1 <= param_2); return "
        "param_1;"
    ),
    "int t = 5; if (a < b) { t = b * 7; do { t = t * 3 + a; h = t; a++; } while (a < b); } "
    "return t;": (
        "int32_t local_1; if (param_1 >= param_2) { local_1 = 5; return local_1; } local_1 = "
        "param_2 * 7; do { local_1 = local_1 * 3 + param_1; h = local_1; param_1++; } while "
        "(param_1 < param_2); return local_1;"
    ),
    "if (a < b) { a = b - 3; do { h = a; a++; } while (a < b); } return b;": (
        "if (param_1 >= param_2) return param_2; int32_t local_1 = param_2 - 3; do { h = "
        "local_1; local_1++; } while (local_1 < param_2); return param_2;"
    ),
}


@needs_clang
def test_a_guard_that_asks_what_the_loop_does_goes(tmp_path: Path) -> None:
    assert high(tmp_path, RESTED) == RESTED


def guarded_loop(
    f: Turn, first: Made, after: str = "", last: Made | None = None, more: Made | None = None
) -> str:
    """`if (x < 9) { y = ...; do { s(y); x++; } while (x < 9); } return ...;`, with one thing
    `more` that the loop ends with."""
    x, y = f.x, f.y
    with f.branch(f.binary("<", f.read(x), f.const(9))):
        f.statement(first(f))
        with f.repeat(last(f) if last else f.binary("<", f.read(x), f.const(9))):
            f.statement(f.call("s", f.read(y)))
            f.statement(f.assign(x, f.const(1), "+"))
            also(f, more)
    f.returning(f.read(y) if after == "y" else f.const(0))
    return " ".join(f.printed("loops").split()).partition("uint32_t y; ")[2]


def test_a_guard_stays_where_what_it_guards_is_asked_for_elsewhere() -> None:
    def set_to_five(f: Turn) -> SSAValue:
        return f.assign(f.y, f.const(5))

    gone = "y = 5; while (x < 9) { s(y); x += 1; } return 0; }"
    assert guarded_loop(Turn(), set_to_five) == gone
    assert guarded_loop(Turn(), set_to_five, after="y").startswith("if (x < 9) {")
    # The loop starts with another `x` than the guard asked about.
    assert guarded_loop(Turn(), lambda f: f.call("u")).startswith("if (x < 9) {")
    moved = guarded_loop(Turn(), lambda f: f.assign(f.x, f.const(5)))
    assert "if (x < 9) {" in moved


def test_a_guard_asks_for_what_the_loop_copies_and_not_for_the_copy() -> None:
    """`y` is what `x` is where a turn ends, and something else where the first begins."""
    text = guarded_loop(
        Turn(), lambda f: f.assign(f.y, f.const(5)), more=lambda f: f.assign(f.y, f.read(f.x))
    )
    assert text == "y = 5; while (x < 9) { s(y); x += 1; y = x; } return 0; }"


def test_a_place_read_as_another_is_not_itself_any_more() -> None:
    f = Turn()

    def product(one: SSAValue, other: SSAValue) -> SSAValue:
        return f.binary("*", f.read(one), f.read(other))

    square = product(f.x, f.x)
    assert same(square, product(f.x, f.x))
    assert same(square, product(f.y, f.y), {f.x: f.y})
    assert not same(square, product(f.x, f.y), {f.x: f.y})


def test_a_test_turned_round_asks_the_same() -> None:
    def nine(symbol: str) -> str:
        test = guarded_loop(
            Turn(),
            lambda f: f.assign(f.y, f.const(5)),
            last=lambda f: f.binary(symbol, f.const(9), f.read(f.x)),
        )
        return test.partition(" s(y)")[0]

    assert nine(">") == "y = 5; while (9 > x) {"
    assert nine(">=").startswith("if (x < 9) {")


def twice(
    begins: Callable[[Turn], None], ends: Callable[[Turn], None], first: Made | None = None
) -> str:
    """`begins; while (1) { if (x) return 1; s(); ends; }`, printed after the loop pass."""
    f = Turn()
    begins(f)
    with f.loop(f.const(1)):
        with f.branch(first(f) if first else f.read(f.x)):
            f.returning(f.const(1))
        f.statement(f.call("s"))
        ends(f)
    return " ".join(f.printed("loops").split()).partition("uint32_t y; ")[2]


def reading(f: Turn) -> None:
    """`x = t(); while (1) { if (y) break; u(); }`, which ends in a loop of its own."""
    f.statement(f.assign(f.x, f.call("t")))
    with f.loop(f.const(1)):
        with f.branch(f.read(f.y)):
            f.jump(clike.BreakOp)
        f.statement(f.call("u"))


def left(*inside: Callable[[Turn], None]) -> str:
    """A `while (1)` of some statements, printed after the loop pass."""
    f = Turn()
    with f.loop(f.const(1)):
        for each in inside:
            each(f)
    text = " ".join(f.printed("loops").split()).partition("uint32_t y; ")[2]
    return text.rpartition("*/ ")[2]


def test_a_way_out_by_name_is_a_loops_test_too() -> None:
    def s(f: Turn) -> None:
        f.statement(f.call("s"))

    def perhaps(f: Turn) -> None:
        with f.branch(f.read(f.x)):
            s(f)

    def back(f: Turn) -> None:
        with f.branch(f.read(f.x)):
            f.returning(f.const(4))

    def leap(f: Turn) -> None:
        with f.branch(f.read(f.x)):
            f.leap("L")

    def out(f: Turn) -> None:
        jumping(f, f.x, clike.BreakOp)

    def label(f: Turn) -> None:
        f.block.add_op(clike.LabelOp(properties={"label": clike.StringAttr("L")}))

    assert left(back, s) == "while (!x) { s(); } return 4; }"
    assert left(leap, s) == "while (!x) { s(); } goto L; }"
    assert left(s, back) == "do { s(); } while (!x); return 4; }"
    assert left(perhaps, back) == "do { if (x) { s(); } } while (!x); return 4; }"
    assert left(back, leap, s) == "while (!x) { if (x) goto L; s(); } return 4; }"
    # The first way out is no test here, so it stays the jump it was.
    assert left(s, s, leap, s) == "while (1) { s(); s(); if (x) goto L; s(); } }"
    # What stands after the loop is come to already, or the jump stays inside.
    assert left(back, out, s).startswith("while (1) { if (x) return 4; if (x) break;")
    assert left(leap, s, label) == "while (1) { if (x) continue; s(); } }"


def test_what_a_loop_begins_with_is_written_once() -> None:
    once = twice(reading, reading)
    assert once.count("t()") == once.count("u()") == 1
    assert once.startswith("while (1) { x = t(); while (!y) { u(); } if (x) return 1; s(); }")


def test_what_two_types_tell_apart_is_not_written_once() -> None:
    def cast_to(kind: clike.IntType) -> Callable[[Turn], None]:
        def made(f: Turn) -> SSAValue:
            return f.add(clike.CastOp(operands=[f.call("t")], result_types=[kind]))

        return lambda f: f.statement(f.assign(f.y, made(f)))

    signed, unsigned = cast_to(clike.IntType.of(8, True)), cast_to(clike.IntType.of(8))
    assert twice(signed, signed).count("t()") == 1
    assert twice(signed, unsigned).count("t()") == 2


def test_a_loop_ahead_is_compared_as_it_was_written() -> None:
    """`x = t(); while (1) { if (y) break; x = t(); }` before a loop that ends with the
    `while` alone, which the one ahead is no longer once its own first line is in it."""

    def skipping(f: Turn) -> None:
        with f.loop(f.const(1)):
            with f.branch(f.read(f.y)):
                f.jump(clike.BreakOp)
            f.statement(f.assign(f.x, f.call("t")))

    def first(f: Turn) -> None:
        f.statement(f.assign(f.x, f.call("t")))
        skipping(f)

    text = twice(first, skipping)
    assert text.startswith("x = t(); while (1) { while (!y) { x = t(); }"), text


def test_only_what_stands_right_before_a_loop_and_ends_it_is_written_once() -> None:
    def other(f: Turn) -> None:
        f.statement(f.call("v"))

    def setting(f: Turn) -> None:
        f.statement(f.assign(f.y, f.const(3)))

    def more(f: Turn) -> None:
        other(f)
        setting(f)

    assert twice(setting, other).startswith("y = 3; while (!x) { s(); v(); }")
    assert twice(more, setting).startswith("v(); y = 3; while (!x) { s(); }")
    assert twice(more, lambda f: (setting(f), other(f))).startswith("v(); y = 3; while (!x) {")


def test_a_loop_that_goes_on_past_its_end_stays() -> None:

    def going_on(f: Turn) -> SSAValue:
        with f.branch(f.read(f.y)):
            f.jump(clike.ContinueOp)
        return f.read(f.x)

    assert twice(reading, reading, first=going_on).startswith("x = t();")


def test_a_way_out_is_not_written_once_for_two_loops() -> None:
    """Both read `if (x) break;`, and leave another loop each."""

    def leaving(f: Turn) -> None:
        f.statement(f.call("s"))
        with f.branch(f.read(f.x)):
            f.jump(clike.BreakOp)

    f = Turn()
    with f.loop(f.const(1)):
        leaving(f)
        with f.loop(f.const(1)):
            f.statement(f.call("u"))
            leaving(f)
    assert f.printed("loops").count("s()") == 2


def test_a_test_takes_in_what_sets_another_place_of_the_same_memory() -> None:
    """`while (1) { *(p + a) = x; if (*(p + a) == *(q + b)) break; s(); }`, whose first two
    statements are one where neither place reaches into the other."""

    def joined(a: int, b: int, other: bool = False) -> bool:
        f, wide = Turn(), clike.IntType.of(64)
        p, q = f.local("p", wide), f.local("q", wide)

        def slot(base: SSAValue, past: int) -> SSAValue:
            total = clike.BinaryOp(
                operands=[f.read(base), f.const(past % 2**64, wide)],
                properties={"op": clike.StringAttr("+")},
                result_types=[wide],
            )
            pointer = clike.CastOp(operands=[f.add(total)], result_types=[clike.PointerType(U32)])
            place = clike.DerefOp(operands=[f.add(pointer)], result_types=[clike.LValueType(U32)])
            return f.add(place)

        with f.loop(f.const(1)):
            f.statement(f.assign(slot(p, a), f.read(f.x)))
            asked = f.read(slot(p, a))
            with f.branch(f.binary("==", asked, f.read(slot(q if other else p, b)))):
                f.jump(clike.BreakOp)
            f.statement(f.call("s"))
        return "while (1)" not in f.printed("operators", "loops")

    assert joined(8, 12) and joined(8, 4) and joined(0, -4)
    assert not (joined(8, 10) or joined(8, 5) or joined(0, -2) or joined(8, 12, other=True))


def test_a_test_takes_in_nothing_that_sets_what_it_asks_for_beside_it() -> None:
    """`while (1) { x = y = t(); if (x == ...) break; s(); }`."""

    def asked(beside: Made) -> str:
        def both(f: Turn) -> None:
            f.statement(f.assign(f.x, f.assign(f.y, f.call("t"))))
            with f.branch(f.binary("==", f.read(f.x), beside(f))):
                f.jump(clike.BreakOp)
            f.statement(f.call("s"))

        return left(both)

    assert asked(lambda f: f.const(7)) == "while ((x = y = t()) != 7) { s(); } }"
    # C leaves open which side of a `==` is worked out first.
    assert asked(lambda f: f.read(f.y)).startswith("while (1) { x = y = t(); if (x == y) break;")


U64 = clike.IntType.of(64)


class Count(Turn):
    """`while (1) { s(x); y = ...; if (x == ...) break; x = ...; } return 0;`, for an `x`
    of 64 bits where it is `wide`."""

    def __init__(self, wide: bool = False) -> None:
        super().__init__()
        if wide:
            self.x = self.local("w", U64)

    def cast(self, value: SSAValue, kind: clike.IntType) -> SSAValue:
        return self.add(clike.CastOp(operands=[value], result_types=[kind]))

    def more(self, by: int, op: str = "+") -> SSAValue:
        return self.binary(op, self.read(self.x), self.const(by))

    def loop_of(self, *made: Made, last: Made, test: Made, after: Made | None = None) -> str:
        with self.loop(self.const(1)):
            self.statement(self.call("s", self.read(self.x)))
            for each in made:
                self.statement(each(self))
            with self.branch(test(self)):
                self.jump(clike.BreakOp)
            self.statement(last(self))
        self.returning(after(self) if after else self.const(0))
        text = " ".join(self.printed("operators", "c_casts", "loops").split())
        return text.partition("s(")[2].removesuffix(" return 0; }").removesuffix(" }").rstrip(";")


def is_7(f: Count) -> SSAValue:
    return f.binary("==", f.read(f.x), f.const(7))


def test_a_test_of_what_is_about_to_be_some_more_asks_for_as_much_more() -> None:
    assert Count().loop_of(test=is_7, last=lambda f: f.assign(f.x, f.const(4), "+")) == (
        "x); x += 4; } while (x != 11)"
    )
    assert Count().loop_of(test=is_7, last=lambda f: f.assign(f.x, f.const(4), "-")) == (
        "x); x -= 4; } while (x != 3)"
    )
    for op, left in (("*", "x *= 4"), ("+", "x += g")):
        by = (lambda f: f.const(4)) if op == "*" else Turn.named
        stays = Count().loop_of(test=is_7, last=lambda f, op=op, by=by: f.assign(f.x, by(f), op))
        assert stays == f"x); if (x == 7) break; {left}"


def test_what_is_no_number_is_asked_for_with_as_much_added() -> None:
    def text(op: str, by: int, last: str = "+") -> str:
        def test(f: Count) -> SSAValue:
            other = f.binary(op, f.named(), f.const(by)) if op else f.named()
            return f.binary("==", f.read(f.x), other)

        made = Count().loop_of(test=test, last=lambda f: f.assign(f.x, f.const(4), last))
        return made.partition("while (x != ")[2]

    assert text("+", 6) == "g + 10)"
    assert text("-", 6) == "g - 2)"
    assert text("+", 6, "-") == "g + 2)"
    assert text("", 0) == "g + 4)"
    assert text("*", 6) == "g * 6 + 4)"


def test_a_step_kept_in_a_variable_is_done_where_it_is_set() -> None:
    def kept(f: Count) -> SSAValue:
        return f.assign(f.y, f.more(4))

    def last(f: Count) -> SSAValue:
        return f.assign(f.x, f.read(f.y))

    assert Count().loop_of(kept, test=is_7, last=last) == "x); x += 4; } while (x != 11)"
    # Something else reads it, or `x` is another by the time.
    for between, text in (
        (lambda f: f.call("s", f.read(f.y)), "s(y);"),
        (lambda f: f.assign(f.x, f.named()), "x = g;"),
    ):
        stays = Count().loop_of(kept, between, test=is_7, last=last)
        assert stays == f"x); y = x + 4; {text} if (x == 7) break; x = y"


def test_a_variable_of_another_type_carries_no_step() -> None:
    """`y = w + 4; w = y;` keeps 32 of the 64 bits that `w` has at first."""

    def wide(f: Count, value: int) -> SSAValue:
        return f.add(clike.ConstOp(properties={"value": clike.IntAttr(value)}, result_types=[U64]))

    def kept(f: Count) -> SSAValue:
        return f.assign(f.y, f.binary("+", f.read(f.x), wide(f, 4)))

    def last(f: Count) -> SSAValue:
        return f.assign(f.x, f.read(f.y))

    def of_w(f: Count) -> SSAValue:
        return f.binary("==", f.read(f.x), wide(f, 7))

    def of_y(f: Count) -> SSAValue:
        return f.binary("==", f.read(f.y), f.const(7))

    stays = Count(True).loop_of(kept, test=of_w, last=last)
    assert stays == "w); y = w + 4; if (w == 7) break; w = y"
    asked = Count(True).loop_of(kept, test=of_y, last=last)
    assert asked == "w); y = w + 4; w = y; } while (y != 7)"


def test_a_step_is_undone_after_the_loop_for_what_reads_it_there() -> None:
    def text(*made: Made, last: Made, test: Made = Turn.named) -> str:
        return Count().loop_of(*made, test=test, last=last, after=lambda f: f.read(f.x))

    def sum_of(f: Count) -> SSAValue:
        return f.assign(f.y, f.more(4))

    def kept(f: Count) -> SSAValue:
        return f.assign(f.x, f.read(f.y))

    assert text(last=lambda f: f.step(f.x, "+")) == "x); x++; } while (!g); x--; return x"
    assert text(last=lambda f: f.step(f.x, "-")) == "x); x--; } while (!g); x++; return x"
    assert text(last=lambda f: f.assign(f.x, f.more(2**32 - 4))) == (
        "x); x += 0xfffffffc; } while (!g); x += 4; return x"
    )
    assert text(last=lambda f: f.step(f.x, "+"), test=is_7) == (
        "x); x++; } while (x != 8); x--; return x"
    )
    reads = text(sum_of, lambda f: f.call("s", f.read(f.y)), last=kept)
    assert reads == "x); y = x + 4; s(y); x = y; } while (!g); x -= 4; return x"
    # Nothing says what these were before,
    for last in (lambda f: f.assign(f.x, f.named()), lambda f: f.assign(f.x, f.const(4), "*")):
        assert " if (g) break; x " in text(last=last)
    # nor how far from `x` a `y` is that is set twice, or added to.
    for again in (lambda f: f.assign(f.y, f.more(9)), lambda f: f.assign(f.y, f.const(9), "+")):
        assert " if (g) break; x = y; }" in text(sum_of, again, last=kept)
    assert " if (g) break; x = y; }" in text(lambda f: f.assign(f.y, f.more(4), "+"), last=kept)


def pointed(more: Callable[[Turn, SSAValue], None] | None = None, plain: bool = True) -> str:
    """`while (1) { s(p); n = p + 4; if (n == q) break; p = n; } return p;`, with `more` of `n`
    in the loop. The sum is of items, or where it is not `plain` of bytes."""
    f = Turn()
    kind = clike.PointerType(U32)
    p, q, n = (f.local(name, kind) for name in "pqn")
    with f.loop(f.const(1)):
        f.statement(f.call("s", f.read(p)))
        total = clike.BinaryOp(
            operands=[f.read(p), f.const(4)],
            properties={"op": clike.StringAttr("+")},
            result_types=[kind if plain else clike.IntType.of(64)],
        )
        value = f.add(total)
        if not plain:
            value = f.add(clike.CastOp(operands=[value], result_types=[kind]))
        f.statement(f.assign(n, value))
        if more:
            more(f, n)
        with f.branch(f.binary("==", f.read(n), f.read(q))):
            f.jump(clike.BreakOp)
        f.statement(f.assign(p, f.read(n)))
    f.returning(f.read(p))
    return " ".join(f.printed("operators", "loops").split()).partition(" { ")[2]


def test_a_pointer_is_stepped_and_taken_back_as_a_number_is() -> None:
    assert pointed().endswith("*n; do { s(p); p += 4; } while (p != q); p -= 4; return p; }")
    # What more than the test asks for stays,
    kept = pointed(lambda f, n: f.statement(f.call("t", f.read(n))))
    assert kept.endswith("n = p + 4; t(n); p = n; } while (n != q); p -= 4; return p; }")
    # and nothing says how many items so many bytes are.
    assert "if (n == q) break; p = n; } return p; }" in pointed(plain=False)


def test_a_loop_two_ways_out_begin_keeps_its_step_last() -> None:
    f = Turn()
    with f.loop(f.const(1)):
        with f.branch(f.read(f.x)):
            f.returning(f.const(9))
        jumping(f, f.y, clike.BreakOp)
        f.statement(f.step(f.x, "+"))
    text = " ".join(f.printed("operators", "loops").split())
    assert "while (1) { if (x) return 9; if (y) break; x++; }" in text


def test_a_step_is_not_undone_where_the_loop_is_left_before_it() -> None:
    f = Count()

    def left_by_a_test() -> None:
        f.statement(f.call("s"))
        with f.branch(f.named()):
            f.jump(clike.BreakOp)

    with f.loop(f.const(1)):
        left_by_a_test()
        left_by_a_test()
        f.statement(f.assign(f.x, f.const(1), "+"))
    f.returning(f.read(f.x))
    assert " if (g) break; x += 1; } return x;" in " ".join(f.printed("loops").split())


def test_a_step_done_in_fewer_bits_is_asked_for_in_those() -> None:
    def last(f: Count) -> SSAValue:
        return f.assign(f.x, f.cast(f.binary("+", f.cast(f.read(f.x), U32), f.const(1)), U64))

    def narrow(f: Count) -> SSAValue:
        return f.binary("==", f.cast(f.read(f.x), U32), f.const(7))

    def whole(f: Count) -> SSAValue:
        seven = f.add(clike.ConstOp(properties={"value": clike.IntAttr(7)}, result_types=[U64]))
        return f.binary("==", f.read(f.x), seven)

    step = "w = (uint32_t)w + 1"
    assert Count(True).loop_of(test=narrow, last=last) == f"w); {step}; }} while ((uint32_t)w != 8)"

    def widened(f: Count) -> SSAValue:
        seven = f.add(clike.ConstOp(properties={"value": clike.IntAttr(7)}, result_types=[U64]))
        return f.binary("==", f.cast(f.cast(f.read(f.x), U32), U64), seven)

    # One more than the most that 32 bits hold is no number the cut one ever is.
    steps = Count(True).loop_of(test=widened, last=lambda f: f.step(f.x, "+"))
    assert steps == "w); } while ((uint64_t)(uint32_t)w++ != 7)"
    # With all of its bits an `x` past 32 of them would do.
    assert Count(True).loop_of(test=whole, last=last) == f"w); if (w == 7) break; {step}"

    def cut_before(f: Count) -> SSAValue:
        low = f.cast(f.cast(f.read(f.x), U32), U64)
        return f.assign(f.x, f.binary("+", low, f.const(1)))

    stays = Count(True).loop_of(test=whole, last=cut_before)
    assert stays == "w); if (w == 7) break; w = (uint64_t)(uint32_t)w + 1"


def test_what_may_stop_the_program_stays_after_the_way_out() -> None:
    """`x /= g;`, where `g` may be 0 once the loop is to be left."""
    stays = Count().loop_of(
        test=lambda f: f.binary("==", f.read(f.y), f.const(7)),
        last=lambda f: f.assign(f.x, f.named(), "/"),
    )
    assert stays == "x); if (y == 7) break; x /= g"
