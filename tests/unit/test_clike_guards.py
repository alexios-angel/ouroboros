"""Arms that leave early, with every function run to see that it still does what its blocks
did."""

from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from tests.unit.test_c_source import needs_clang
from tests.unit.test_clike_passes import U32, Built, either, first_case, named_place
from tests.unit.test_to_clike import high

from ouroboros.dialects import clike

# The statements of a function that takes two numbers, and those of its high-level C.
LEFT = {
    # The arm that holds less goes on with the loop, and the other stands less deep,
    "h = 0; for (int i = 0; i < (b & 7); i++) { if (i > a) h += 2; "
    "else { while (g > 3) g /= 2; h ^= i; } } return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < (int32_t)(param_2 & 0x7); local_1++) { if"
        " (param_1 < local_1) { h += 2; continue; } while ((int32_t)g > 3) { g = (int32_t)g /"
        " 2; } h ^= local_1; } return (int32_t)h;"
    ),
    # whichever of the two it is, and with nothing to do as well,
    "h = 0; for (int i = 0; i < (b & 7); i++) { g = i; if (i > a) { while (g > 3) g /= 2; "
    "h ^= g; } "
    "else h += 2; } return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < (int32_t)(param_2 & 0x7); local_1++) { g "
        "= local_1; if (param_1 >= local_1) { h += 2; continue; } while ((int32_t)g > 3) { g "
        "= (int32_t)g / 2; } h ^= g; } return (int32_t)h;"
    ),
    "h = 0; for (int i = 0; i < (b & 7); i++) { g = i; if (i > a) { while (g > 3) g /= 2; "
    "h ^= g; } } "
    "return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < (int32_t)(param_2 & 0x7); local_1++) { g "
        "= local_1; if (param_1 >= local_1) continue; while ((int32_t)g > 3) { g = (int32_t)g"
        " / 2; } h ^= g; } return (int32_t)h;"
    ),
    # but not where more is done after both, or neither holds anything.
    "h = 0; for (int i = 0; i < (b & 7); i++) { g = i; if (i > a) { while (g > 3) g /= 2; "
    "h ^= g; } "
    "h++; } return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < (int32_t)(param_2 & 0x7); local_1++) { g "
        "= local_1; if (param_1 < local_1) { while ((int32_t)g > 3) { g = (int32_t)g / 2; } h"
        " ^= g; } h++; } return (int32_t)h;"
    ),
    "h = 0; for (int i = 0; i < (b & 7); i++) { if (i > a) h += 2; else { g = i; h ^= g; } } "
    "return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < (int32_t)(param_2 & 0x7); local_1++) { if"
        " (param_1 < local_1) { h += 2; } else { g = local_1; h ^= g; } } return (int32_t)h;"
    ),
    # A short `return` is written twice, a long one is not.
    "h = 1; g = b; if (a > 3) { while (g > 3) g /= 2; h ^= g; } return h;": (
        "h = 1; g = param_2; if (param_1 <= 3) return (int32_t)h; while ((int32_t)g > 3) { g "
        "= (int32_t)g / 2; } h ^= g; return (int32_t)h;"
    ),
    "h = 1; g = b; if (a > 3) { while (g > 3) g /= 2; h ^= g; } return h * 5 + g;": (
        "h = 1; g = param_2; if (param_1 > 3) { while ((int32_t)g > 3) { g = (int32_t)g / 2; "
        "} h ^= g; } return (int32_t)(h * 5 + g);"
    ),
    # A row is taken apart where that saves more than its tests then cost.
    "h = 0; for (int i = 0; i < (b & 7); i++) { g = i; if (i > a) h += 2; else if (i == 3) h ^= 5; "
    "else { while (g > 3) { if (g & 1) h++; g /= 2; } if (g < 2) h ^= g; } } return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < (int32_t)(param_2 & 0x7); local_1++) { g "
        "= local_1; if (param_1 < local_1) { h += 2; continue; } if (local_1 == 3) { h ^= 5; "
        "continue; } while ((int32_t)g > 3) { if ((g & 0x1) != 0) { h++; } g = (int32_t)g / "
        "2; } if ((int32_t)g < 2) { h ^= g; } } return (int32_t)h;"
    ),
    "h = 0; for (int i = 0; i < (b & 7); i++) { g = i; if (i > a) h += 2; else if (i == 3) h ^= 5; "
    "else { while (g > 3) g /= 2; h ^= g; } } return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < (int32_t)(param_2 & 0x7); local_1++) { g "
        "= local_1; if (param_1 < local_1) { h += 2; } else if (local_1 == 3) { h ^= 5; } "
        "else { while ((int32_t)g > 3) { g = (int32_t)g / 2; } h ^= g; } } return (int32_t)h;"
    ),
}


EARLY = {
    # A number set and used once more before the function ends is used there,
    "int v; if (a == 3) v = 7; else { if (b > 1) h = 4; v = b * 2; } g = v; return 0;": (
        "if (param_1 == 3) { g = 7; return 0; } if (param_2 > 1) { h = 4; } uint32_t local_1 "
        "= param_2 * 2; g = local_1; return 0;"
    ),
    "int v; if (a != 3) { while (b > g) { b -= 3; h++; } v = b * 2; } else v = 7; g = v; "
    "return a;": (
        "if (param_1 == 3) { g = 7; return param_1; } while ((int32_t)g < param_2) { h++; "
        "param_2 -= 3; } uint32_t local_1 = param_2 * 2; g = local_1; return param_1;"
    ),
    "unsigned char v; if (a == 3) v = 255; else { if (b > 1) h = 4; v = b; } g = v; return 0;": (
        "if (param_1 == 3) { g = 255; return 0; } if (param_2 > 1) { h = 4; } uint8_t local_1"
        " = param_2; g = local_1; return 0;"
    ),
    # but not where nothing then stands less deep, the number is given back as well, or more
    # than a short step comes first.
    "int v; if (a == 3) v = 7; else { h = 4; v = b * 2; } g = v; return 0;": (
        "uint32_t local_1 = 7; if (param_1 != 3) { h = 4; local_1 = param_2 * 2; } g = "
        "local_1; return 0;"
    ),
    "int v; if (a == 3) v = 7; else { if (b > 1) h = 4; v = b * 2; } g = v; return v;": (
        "int32_t local_1 = 7; if (param_1 != 3) { if (param_2 > 1) { h = 4; } local_1 = "
        "param_2 * 2; } g = local_1; return local_1;"
    ),
    "int v; if (a == 3) v = 7; else { if (b > 1) h = 4; v = b * 2; } g = v; h = a; return 0;": (
        "uint32_t local_1 = 7; if (param_1 != 3) { if (param_2 > 1) { h = 4; } local_1 = "
        "param_2 * 2; } g = local_1; h = param_1; return 0;"
    ),
    "int v; if (a == 3) v = 7; else { if (b > 1) h = 4; v = b * 2; } m[0] = v * 3 + a * b - "
    "(g ^ 9); return 0;": (
        "uint32_t local_1 = 7; if (param_1 != 3) { if (param_2 > 1) { h = 4; } local_1 = "
        "param_2 * 2; } *(uint32_t *)m = local_1 * 3 + param_1 * param_2 - (g ^ 0x9); return 0;"
    ),
}


@needs_clang
def test_an_arm_that_sets_a_number_does_the_last_step_with_it(tmp_path: Path) -> None:
    assert high(tmp_path, EARLY) == EARLY


@needs_clang
def test_an_arm_leaves_where_the_other_then_stands_less_deep(tmp_path: Path) -> None:
    assert high(tmp_path, LEFT) == LEFT


def test_a_function_that_gives_nothing_is_left_and_no_way_out_is_added_twice() -> None:
    f = Built()
    with f.loop(f.const(1)):
        either(f, f.call("a"), lambda: f.jump(clike.BreakOp), lambda: busy(f))
    either(f, f.call("b"), lambda: called(f), lambda: busy(f))
    text = " ".join(f.printed("guards").split())
    assert "while (!a()) { while (t()) { s(); } }" in text
    assert text.endswith("if (b()) { r(); return; } while (t()) { s(); } }")


def busy(f: Built) -> None:
    with f.loop(f.call("t")):
        f.statement(f.call("s"))


def guarded(f: Built, *made: Callable[[Built], object]) -> str:
    """What `if (a()) { ... }`, with the first of `made` in it and the others after it, is."""
    with f.branch(f.call("a")):
        made[0](f)
    for each in made[1:]:
        each(f)
    return " ".join(f.printed("guards").split()).partition("{ ")[2]


def leaving(value: int, *before: Callable[[Built], object]) -> Callable[[Built], None]:
    def build(f: Built) -> None:
        for each in before:
            each(f)
        f.returning(f.const(value))

    return build


def called(f: Built) -> None:
    f.statement(f.call("r"))


def test_of_two_ways_that_both_leave_the_one_that_holds_less_stands_in_the_if() -> None:
    first = guarded(Built(returns=U32), leaving(1, busy), called, leaving(2))
    assert first == "if (!a()) { r(); return 2; } while (t()) { s(); } return 1; }"
    # As much in both, or an arm that goes on to what follows, changes nothing.
    alike = guarded(Built(returns=U32), leaving(1, busy), leaving(2, busy))
    assert alike.startswith("if (a()) { while (t()) { s(); } return 1; }")
    assert guarded(Built(returns=U32), busy, called, leaving(2)).startswith("if (a()) { while")
    # What a `goto` leads to is not put where it would lead into an arm.
    led_to = guarded(
        Built(returns=U32), leaving(1, busy), called, lambda f: f.label("L1"), leaving(2)
    )
    assert led_to.startswith("if (a()) { while")
    # The end of a function that gives nothing back says so where it no longer comes last.
    ended = guarded(Built(), lambda f: (busy(f), f.returning()), called)
    assert ended == "if (!a()) { r(); return; } while (t()) { s(); } return; }"


def test_a_way_out_after_a_row_is_said_in_one_of_its_arms_as_well() -> None:
    f = Built(returns=U32)

    def first() -> None:
        with f.branch(f.call("b")):
            leaving(1, busy)(f)
        called(f)

    def second() -> None:
        with f.branch(f.call("c")):
            called(f)

    either(f, f.call("a"), first, second)
    f.returning(f.const(2))
    assert " ".join(f.printed("guards").split()).partition("{ ")[2] == (
        "if (a()) { if (!b()) { r(); return 2; } while (t()) { s(); } return 1; }"
        " else if (c()) { r(); } return 2; }"
    )


def jumping(callee: str, f: Built) -> None:
    with f.branch(f.call(callee)):
        f.leap("L")


def led_to(*made: Callable[[Built], object], long: bool = False) -> str:
    """`if (a()) goto L;`, each of `made`, and `L: return x;`, or a longer `return`."""
    f = Built(returns=U32)
    x = f.local("x")
    jumping("a", f)
    for each in made:
        each(f)
    f.label("L")
    f.returning(f.call("g", *(f.read(x) for _ in range(4))) if long else f.read(x))
    return " ".join(f.printed("guards").split()).partition("x; ")[2]


def test_a_jump_to_a_short_return_returns() -> None:
    assert led_to(called) == "if (a()) return x; r(); return x; }"
    # The `return` goes with its label where nothing else comes to it,
    assert led_to(leaving(2)) == "if (a()) return x; return 2; }"
    # and only once nothing does.
    twice = led_to(partial(jumping, "b"), called)
    assert twice == "if (a()) return x; if (b()) return x; r(); return x; }"
    # The label stays for a `return` that is long.
    assert "if (a()) goto L; r(); L:" in led_to(called, long=True)


@pytest.mark.parametrize("leaves", [False, True])
@pytest.mark.parametrize("count", [1, 3, 4])
def test_a_jump_to_a_short_way_out_is_that_way(count: int, leaves: bool) -> None:
    """`if (a()) goto L; r(); L: s(); return x;`, with `s();` as often as `count` says, or
    with `return 2;` in place of `r();`."""
    f = Built(returns=U32)
    x = f.local("x")
    jumping("a", f)
    (leaving(2) if leaves else called)(f)
    f.label("L")
    for _ in range(count):
        f.statement(f.call("s"))
    f.returning(f.read(x))
    text = " ".join(f.printed("guards").split()).partition("x; ")[2]
    way = "s(); " * count + "return x; }"
    between = "return 2;" if leaves else "r();"
    if count == 4:
        assert text.endswith(f"if (a()) goto L; {between} L: {way}")
    else:
        # What is after the label goes with it where nothing else comes to it.
        assert text == f"if (a()) {{ {way} {between} " + ("}" if leaves else way)


def test_what_comes_after_an_arm_stays_for_others() -> None:
    f = Built(returns=U32)
    x = f.local("x")
    with f.branch(f.call("a")):
        jumping("b", f)
        leaving(2)(f)
        f.label("L")
        called(f)
    called(f)
    f.returning(f.read(x))
    assert " ".join(f.printed("guards").split()).partition("x; ")[2] == (
        "if (!a()) { r(); return x; } if (b()) { r(); r(); return x; } return 2; }"
    )


def going_on(*names: str, held: bool = False, before: tuple[str, ...] = ()) -> str:
    """`if (y) { r(); goto L; } L: r(); r();`, with a label for each of `names` instead, in a
    loop that holds no more than the branch where `held`, and with jumps to L `before`."""
    f = Built()
    y = f.local("y")
    for callee in before:
        jumping(callee, f)

    def branch() -> None:
        with f.branch(f.read(y)):
            called(f)
            f.leap("L")
        if held:
            called(f)

    if held:
        with f.loop(f.call("t")):
            branch()
    else:
        branch()
    for name in names:
        f.label(name)
    called(f)
    called(f)
    return " ".join(f.printed("guards").split()).partition("y; ")[2]


def test_a_jump_to_what_comes_next_is_taken_away() -> None:
    assert going_on("L") == "if (y) { r(); } r(); r(); }"
    # Another label may stand between, and stays as long as something leads there.
    assert going_on("L2", "L") == "if (y) { r(); } L2: r(); r(); }"
    assert "if (a()) goto L; if (y) { r(); } L: r();" in going_on("L", before=("a",))


def test_a_jump_to_what_comes_after_its_loop_breaks() -> None:
    assert going_on("L", held=True) == "while (t()) { if (y) { r(); break; } r(); } r(); r(); }"


def test_a_jump_past_more_than_what_it_would_leave_stays() -> None:
    f = Built()
    y = f.local("y")
    with f.loop(f.call("t")):
        first_case(f, y, y, lambda: f.leap("L"))
        called(f)
    f.label("L")
    called(f)
    assert "goto L;" in f.printed("guards")
    f = Built()
    y = f.local("y")
    with f.branch(f.read(y)):
        f.leap("L")
    f.label("L2")
    called(f)
    f.label("L")
    called(f)
    assert "if (y) goto L; L2: r(); L:" in " ".join(f.printed("guards").split())


def test_an_else_that_begins_with_a_way_out_is_one_more_case() -> None:
    def cases(*before: Callable[[Built], object], last: Callable[[Built], object] = called) -> str:
        def rest(f: Built) -> None:
            for each in before:
                each(f)
            with f.branch(f.call("b")):
                leaving(1, called)(f)
            busy(f)
            last(f)

        f = Built(returns=U32)
        either(f, f.call("a"), lambda: called(f), lambda: rest(f))
        called(f)
        leaving(2, called)(f)
        return " ".join(f.printed("guards").split())

    assert (
        "{ r(); } else if (b()) { r(); return 1; } else { while (t()) { s(); } r(); } r();"
        in cases()
    )
    # Something done before its test keeps it where it is.
    assert "else { r(); if (b()) { r(); return 1; } while (t())" in cases(called)
    assert "else { if (b()) { r(); return 1; } while (t())" in cases(last=lambda f: f.label("L1"))


@pytest.mark.parametrize(
    ("values", "returns", "wanted"),
    [
        ((1, 0), clike.BOOL, "{ r(); return a(); }"),
        ((0, 1), clike.BOOL, "{ r(); if (a()) return 0; return 1; }"),
        ((1, 1), clike.BOOL, "{ r(); if (a()) return 1; return 1; }"),
        ((1, 0), U32, "{ r(); if (a()) return 1; return 0; }"),
    ],
)
def test_a_function_that_says_whether_a_test_holds_returns_it(
    values: tuple[int, int], returns: clike.IntType, wanted: str
) -> None:
    f = Built(returns=returns)
    called(f)
    with f.branch(f.call("a")):
        leaving(values[0])(f)
    leaving(values[1])(f)
    assert " ".join(f.printed("guards").split()).endswith(f") {wanted}")


def test_a_test_is_returned_from_within_an_arm_as_well() -> None:
    f = Built(returns=clike.BOOL)
    with f.branch(f.call("a")):
        called(f)
        with f.branch(f.call("b")):
            leaving(1)(f)
        leaving(0)(f)
    called(f)
    with f.branch(f.call("d")):
        leaving(1)(f)
    leaving(0)(f)
    text = " ".join(f.printed("guards").split())
    assert text.endswith("{ if (a()) { r(); return b(); } r(); return d(); }")


def test_a_function_that_does_more_where_a_test_fails_does_not_return_it() -> None:
    f = Built(returns=clike.BOOL)
    either(f, f.call("a"), partial(leaving(1), f), partial(called, f))
    leaving(0)(f)
    assert "if (a()) { return 1; } else { r(); } return 0;" in " ".join(f.printed("guards").split())


def choosing(case: str = "") -> str:
    """`if (y) { h(); v = w; } else { v = 7; }`, or what `case` says instead, as it is left."""
    f = Built()
    u, v, w, y = (f.local(name) for name in "uvwy")
    tests = {"asks for it": lambda: f.read(v), "changes it": lambda: f.call("a")}
    held = {
        "usual calls": lambda: f.call("g"),
        "changes it": lambda: f.read(named_place(f, "g", 64)),
        "is long": lambda: f.binary(
            "^", f.binary("*", f.binary("+", f.read(w), f.const(3)), f.const(5)), f.const(6)
        ),
    }

    def usual() -> None:
        if case == "does more":
            called(f)
        f.statement(f.assign(v, held.get(case, lambda: f.const(7))()))
        if case == "sets two":
            f.statement(f.assign(u, f.const(8)))

    def other() -> None:
        f.statement(f.call("h", *([f.read(v)] if case == "reads it" else [])))
        if case == "sets it in part":
            either(f, f.read(w), lambda: f.statement(f.assign(v, f.read(w))), lambda: None)
        elif case != "sets another":
            f.statement(f.assign(v, f.read(w)))
        else:
            f.statement(f.assign(w, f.const(1)))
        if case == "sets two":
            f.statement(f.assign(u, f.const(9)))

    def both() -> None:
        first, second = (usual, other) if case == "the other way round" else (other, usual)
        either(f, tests.get(case, lambda: f.read(y))(), first, second)

    if case == "an else if":
        either(f, f.read(w), partial(called, f), both)
    else:
        both()
    f.statement(f.call("r", f.read(v)))
    called(f)
    return " ".join(f.printed("guards").split()).partition(" y; ")[2]


def test_what_a_variable_is_most_of_the_time_is_set_before_the_test() -> None:
    assert choosing() == "v = 7; if (y) { h(); v = w; } r(v); r(); }"
    assert choosing("the other way round") == "v = 7; if (!y) { h(); v = w; } r(v); r(); }"
    assert choosing("sets two") == "v = 7; u = 8; if (y) { h(); v = w; u = 9; } r(v); r(); }"


@pytest.mark.parametrize(
    "case",
    [
        "asks for it",
        "changes it",
        "usual calls",
        "is long",
        "does more",
        "reads it",
        "sets it in part",
        "sets another",
    ],
)
def test_an_arm_that_sets_a_variable_stays_where_it_counts(case: str) -> None:
    text = choosing(case)
    assert text.startswith("if (") and " else { " in text


def set_before(case: str = "", second: bool = False) -> str:
    """`v = 1; if (y) { r(); v = w; } return v;`, or what `case` says instead, or with the arm
    that is the `second`, as it is left."""
    f = Built(returns=U32)
    u, v, w, y = (f.local(name) for name in "uvwy")
    first = u if case == "sets another" else v
    f.statement(f.assign(first, f.call("g") if case == "calls" else f.const(1)))

    def arm() -> None:
        f.statement(f.call("r", *([f.read(v)] if case == "reads it" else [])))
        if case == "steps it":
            f.statement(f.assign(v, f.const(2), "+"))
        if case == "sets it in part":
            either(f, f.read(w), lambda: f.statement(f.assign(v, f.read(w))), lambda: None)
        else:
            f.statement(f.assign(v, f.read(w)))

    arms = (lambda: None, arm) if second else (arm, lambda: None)
    either(f, f.read(v if case == "asks for it" else y), *arms)
    f.returning(f.read(v))
    return " ".join(f.printed("returns").split()).partition(" y; ")[2]


def test_a_value_set_first_is_returned_where_nothing_else_sets_it() -> None:
    assert set_before() == "if (!y) return 1; r(); return w; }"
    assert set_before(second=True) == "if (y) return 1; r(); return w; }"


@pytest.mark.parametrize(
    "case", ["calls", "reads it", "steps it", "asks for it", "sets it in part", "sets another"]
)
def test_a_value_that_is_asked_for_or_not_always_set_stays_first(case: str) -> None:
    text = set_before(case)
    assert text.startswith(("v = ", "u = ")) and "return v;" in text


def test_an_else_if_is_not_taken_apart_to_set_a_variable_first() -> None:
    f = Built()
    v = f.local("v")

    def sets(value: int) -> Callable[[], None]:
        return lambda: f.statement(f.assign(v, f.const(value)))

    either(f, f.call("a"), sets(1), lambda: either(f, f.call("b"), sets(2), sets(3)))
    f.returning(f.read(v))
    assert "if (a()) { v = 1; } else if (b()) {" in " ".join(f.printed("guards").split())


@pytest.mark.parametrize("ends", [True, False])
def test_a_number_the_last_step_is_done_with_stays_in_its_arm(ends: bool) -> None:
    f = Built(U32)
    v = f.local("v")

    def worked() -> None:
        busy(f)
        f.statement(f.assign(v, f.call("g")))

    either(f, f.call("a"), lambda: f.statement(f.assign(v, f.const(7))), worked)
    f.statement(f.call("put", f.read(v)))
    if not ends:
        f.statement(f.call("more"))
    f.returning(f.const(0))
    # The arm is to leave with a `put(7)` of its own, for the other to stand less deep.
    text = " ".join(f.printed("usual").split())
    assert ("if (a()) { v = 7; } else {" in text) == ends
    assert ("v = 7; if (!a()) {" in text) != ends


def test_a_test_that_leaves_stays_the_else_if_it_will_be() -> None:
    f = Built()
    v = f.local("v")

    def leaving_first() -> None:
        with f.branch(f.call("b")):
            f.returning(f.const(2))
        f.statement(f.assign(v, f.call("d")))

    either(f, f.call("a"), lambda: f.statement(f.assign(v, f.const(1))), leaving_first)
    f.returning(f.read(v))
    assert "if (a()) { v = 1; } else {" in " ".join(f.printed("usual").split())
