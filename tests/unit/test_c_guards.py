"""Arms that leave early, with every function run to see that it still does what its blocks
did."""

from collections.abc import Callable
from functools import partial
from pathlib import Path

from tests.unit.test_c_passes import U32, Built, either
from tests.unit.test_c_raise import high
from tests.unit.test_c_source import needs_clang

from ouroboros.dialects import c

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
        "uint32_t local_1; if (param_1 == 3) { local_1 = 7; } else { h = 4; local_1 = param_2"
        " * 2; } g = local_1; return 0;"
    ),
    "int v; if (a == 3) v = 7; else { if (b > 1) h = 4; v = b * 2; } g = v; return v;": (
        "int32_t local_1; if (param_1 == 3) { local_1 = 7; } else { if (param_2 > 1) { h = 4;"
        " } local_1 = param_2 * 2; } g = local_1; return local_1;"
    ),
    "int v; if (a == 3) v = 7; else { if (b > 1) h = 4; v = b * 2; } g = v; h = a; return 0;": (
        "uint32_t local_1; if (param_1 == 3) { local_1 = 7; } else { if (param_2 > 1) { h = "
        "4; } local_1 = param_2 * 2; } g = local_1; h = param_1; return 0;"
    ),
    "int v; if (a == 3) v = 7; else { if (b > 1) h = 4; v = b * 2; } m[0] = v * 3 + a * b - "
    "(g ^ 9); return 0;": (
        "uint32_t local_1; if (param_1 == 3) { local_1 = 7; } else { if (param_2 > 1) { h = "
        "4; } local_1 = param_2 * 2; } *(uint32_t *)m = local_1 * 3 + param_1 * param_2 - (g "
        "^ 0x9); return 0;"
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
        either(f, f.call("a"), lambda: f.jump(c.BreakOp), lambda: busy(f))
    either(f, f.call("b"), lambda: called(f), lambda: busy(f))
    text = " ".join(f.printed("c_guards").split())
    assert "if (a()) break; while (t()) { s(); } }" in text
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
    return " ".join(f.printed("c_guards").split()).partition("{ ")[2]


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
    return " ".join(f.printed("c_guards").split()).partition("x; ")[2]


def test_a_jump_to_a_short_return_returns() -> None:
    assert led_to(called) == "if (a()) return x; r(); return x; }"
    # The `return` goes with its label where nothing else comes to it,
    assert led_to(leaving(2)) == "if (a()) return x; return 2; }"
    # and only once nothing does.
    twice = led_to(partial(jumping, "b"), called)
    assert twice == "if (a()) return x; if (b()) return x; r(); return x; }"
    # The label stays for a `return` that is long.
    assert "if (a()) goto L; r(); L:" in led_to(called, long=True)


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
        return " ".join(f.printed("c_guards").split())

    assert (
        "{ r(); } else if (b()) { r(); return 1; } else { while (t()) { s(); } r(); } r();"
        in cases()
    )
    # Something done before its test keeps it where it is.
    assert "else { r(); if (b()) { r(); return 1; } while (t())" in cases(called)
    assert "else { if (b()) { r(); return 1; } while (t())" in cases(last=lambda f: f.label("L1"))
