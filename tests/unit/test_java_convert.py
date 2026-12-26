"""What Java's rules ask for and the shared passes leave out: truths told from numbers, and
numbers cut where Java has to be told to."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import pytest
from tests.unit.test_clike_passes import Built, cases
from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.ir import Attribute, SSAValue

from ouroboros.codegen.java_writer import JavaWriter
from ouroboros.core.registry import PluginError, registry
from ouroboros.dialects import clike
from ouroboros.passes.bytecode.jvm_types import Method, typed

VOID, INT, LONG, BYTE, CHAR, TRUTH, REAL, DOUBLE = (typed(letter) for letter in "VIJBCZFD")
KINDS = {
    "n": INT, "m": INT, "t": TRUTH, "u": TRUTH, "b": BYTE, "c": CHAR, "w": LONG, "r": REAL,
    "d": DOUBLE, "o": typed("LA;"), "a": typed("[I"),
}  # fmt: skip


class Java(Built):
    """A method with a variable of each type in `KINDS`."""

    def __init__(self, returns: Attribute = VOID) -> None:
        super().__init__(returns)
        self.places = {name: self.local(name, kind) for name, kind in KINDS.items()}

    def get(self, name: str) -> SSAValue:
        return self.read(self.places[name])

    def of(self, symbol: str, lhs: SSAValue, rhs: SSAValue, kind: Attribute = INT) -> SSAValue:
        """An operator that gives a `kind`, or a truth where it is a comparison."""
        gives = TRUTH if symbol in (*clike.OPPOSITE, "&&", "||") else kind
        properties = {"op": StringAttr(symbol)}
        return self.add(
            clike.BinaryOp(operands=[lhs, rhs], properties=properties, result_types=[gives])
        )

    def unary(self, symbol: str, operand: SSAValue) -> SSAValue:
        properties = {"op": StringAttr(symbol)}
        gives = TRUTH if symbol == "!" else operand.type
        return self.add(
            clike.UnaryOp(operands=[operand], properties=properties, result_types=[gives])
        )

    def select(self, test: SSAValue, then: SSAValue, otherwise: SSAValue) -> SSAValue:
        return self.add(clike.SelectOp(operands=[test, then, otherwise], result_types=[then.type]))

    def cast(self, value: SSAValue, kind: Attribute) -> SSAValue:
        return self.add(clike.CastOp(operands=[value], result_types=[kind]))

    def set(self, name: str, value: SSAValue, op: str = "") -> None:
        self.statement(self.assign(self.places[name], value, op))

    def java(self) -> str:
        """The statements in one line, once the last pass has been over them."""
        module = ModuleOp([self.function])
        registry.get("passes", "java_convert").apply(module, cast(Any, None))
        module.verify()
        text = JavaWriter(self.function, Method("A", "f", "()V", True, False)).text()
        return " ".join(line.strip() for line in text.split("\n\n", 1)[1].splitlines()[:-1])


type Value = Callable[[Java], SSAValue]


def given(place: str, value: Value, op: str = "") -> str:
    """`place op= value`, and a semicolon."""
    f = Java()
    f.set(place, value(f), op)
    return f.java()


def one(name: str) -> Value:
    return lambda f: f.get(name)


def two(symbol: str, left: str, right: str, kind: Attribute = INT) -> Value:
    return lambda f: f.of(symbol, f.get(left), f.get(right), kind)


@pytest.mark.parametrize(
    ("place", "value", "wanted"),
    [
        # A number is asked whether it is not 0, and a truth is taken for 1 or 0,
        ("t", one("n"), "t = n != 0;"),
        ("n", one("t"), "n = t ? 1 : 0;"),
        ("w", one("t"), "w = t ? 1L : 0L;"),
        ("t", lambda f: f.const(1, INT), "t = true;"),
        ("t", two("&&", "u", "n"), "t = u && n != 0;"),
        ("t", lambda f: f.unary("!", f.get("n")), "t = n == 0;"),
        ("t", lambda f: f.unary("!", f.get("u")), "t = !u;"),
        ("t", lambda f: f.unary("!", f.get("o")), "t = o == null;"),
        ("n", two("+", "m", "t"), "n = m + (t ? 1 : 0);"),
        ("n", lambda f: f.of("<<", f.get("m"), f.get("t")), "n = m << (t ? 1 : 0);"),
        ("n", lambda f: f.select(f.get("o"), f.get("n"), f.get("t")),
         "n = o != null ? n : t ? 1 : 0;"),
        # but two truths may be the same, and one of them may have been written as a number.
        ("t", two("==", "t", "u"), "t = t == u;"),
        ("t", lambda f: f.of("!=", f.get("u"), f.const(0, INT)), "t = u != false;"),
        ("t", lambda f: f.of("==", f.get("u"), f.const(5, INT)), "t = (u ? 1 : 0) == 5;"),
        ("t", two("==", "n", "u"), "t = n == (u ? 1 : 0);"),
        ("t", two("<", "t", "u"), "t = (t ? 1 : 0) < (u ? 1 : 0);"),
        # A number is cut where it is told to be, and a constant is one of the type it goes to.
        ("b", one("n"), "b = (byte) n;"),
        ("n", one("w"), "n = (int) w;"),
        ("c", one("b"), "c = (char) b;"),
        ("n", one("r"), "n = (int) r;"),
        ("b", lambda f: f.const(5, INT), "b = 5;"),
        ("w", lambda f: f.const(5, INT), "w = 5L;"),
        ("w", one("n"), "w = n;"),
        ("r", one("w"), "r = w;"),
        ("d", one("r"), "d = r;"),
        ("r", one("d"), "r = (float) d;"),
        # A cast to a truth, or of one, is a question or a choice too.
        ("t", lambda f: f.cast(f.get("n"), TRUTH), "t = n != 0;"),
        ("w", lambda f: f.cast(f.get("t"), LONG), "w = t ? 1L : 0L;"),
        # An index and the number of a shift are an `int`.
        ("w", lambda f: f.of("<<", f.get("w"), f.const(3, LONG), LONG), "w = w << 3;"),
    ],
)  # fmt: skip
def test_a_value_is_of_the_type_that_is_asked_for(place: str, value: Value, wanted: str) -> None:
    assert given(place, value) == wanted


def widened(name: str, kind: Attribute = LONG) -> Value:
    return lambda f: f.cast(f.get(name), kind)


@pytest.mark.parametrize(
    ("place", "value", "wanted"),
    [
        ("w", widened("n"), "w = n;"),
        ("w", lambda f: f.of("+", f.get("w"), widened("n")(f), LONG), "w = w + n;"),
        # Of two that are widened one has to say so, as neither is by itself.
        ("w", lambda f: f.of("*", widened("n")(f), widened("m")(f), LONG), "w = n * (long) m;"),
        # What a shift or a sign is given has the type it comes with, but for a small number,
        ("w", lambda f: f.of("<<", widened("n")(f), f.get("m"), LONG), "w = (long) n << m;"),
        ("w", lambda f: f.unary("-", widened("n")(f)), "w = -(long) n;"),
        ("n", lambda f: f.of("<<", widened("b", INT)(f), f.get("m")), "n = b << m;"),
        ("w", lambda f: f.of("<<", f.get("w"), widened("b", INT)(f), LONG), "w = w << b;"),
        # and the arms of a choice tell its type.
        ("w", lambda f: f.select(f.get("t"), widened("n")(f), f.get("w")),
         "w = t ? (long) n : w;"),
        # What cuts a number, or cuts it on the way, is never left out.
        ("n", lambda f: f.cast(widened("n", BYTE)(f), INT), "n = (byte) n;"),
        ("w", lambda f: f.cast(f.of("*", f.get("n"), f.get("m")), LONG), "w = n * m;"),
    ],
)  # fmt: skip
def test_a_cast_that_java_makes_by_itself_is_not_written(
    place: str, value: Value, wanted: str
) -> None:
    assert given(place, value) == wanted


def test_an_assignment_with_an_operator_cuts_what_it_gives_by_itself() -> None:
    """`b /= n` is `b = (byte) (b / n)`, where `n` is not cut before."""
    assert given("b", one("n"), "/") == "b /= n;"
    assert given("w", one("n"), "+") == "w += n;"
    assert given("w", widened("n"), "+") == "w += n;"
    assert given("w", widened("n"), "<<") == "w <<= (long) n;"
    assert given("t", one("n"), "^") == "t ^= n != 0;"
    assert given("n", one("t"), "+") == "n += t ? 1 : 0;"


def test_what_a_call_is_passed_says_which_method_is_meant() -> None:
    f = Java()
    values = [widened("n")(f), f.const(5, BYTE), f.const(65, CHAR), f.const(5, INT), f.get("b")]
    values[0].owner.implicit = f.const(1).owner.value
    f.statement(f.call("g", *values))
    assert f.java() == "g((long) n, (byte) 5, 'A', 5, b);"


def test_a_statement_asks_for_a_truth_or_a_number() -> None:
    f = Java(TRUTH)
    with f.branch(f.get("n")):
        f.jump(clike.BreakOp)
    with f.loop(f.get("o")):
        f.statement(f.call("g"))
    with f.repeat(f.get("t")):
        f.statement(f.call("g"))
    cases(f, f.get("t"), f.places["b"], lambda: f.get("n"), lambda: f.const(1, INT))
    f.returning(f.get("n"))
    assert f.java() == (
        "if (n != 0) break; while (o != null) { g(); } do { g(); } while (t); "
        "switch (t ? 1 : 0) { case 0: b = (byte) n; break; default: b = 1; } return n != 0;"
    )


def test_numbers_without_a_sign_are_worked_on_by_the_operators_java_has_for_them() -> None:
    plain = clike.IntType.of(32)
    f = Java()
    halved = f.of(">>", f.cast(f.get("n"), plain), f.const(1, INT), plain)
    f.set("n", f.cast(halved, INT))
    assert f.java() == "n = n >>> 1;"
    # What is only widened to such a number is so without a word.
    f = Java()
    f.set("n", f.cast(f.of(">>", f.cast(f.get("c"), plain), f.const(1, INT), plain), INT))
    assert f.java() == "n = c >>> 1;"
    f = Java()
    f.set("n", f.of("/", f.cast(f.get("n"), plain), f.const(3, plain), plain))
    with pytest.raises(PluginError, match="Java has no `/` for numbers without a sign"):
        f.java()
