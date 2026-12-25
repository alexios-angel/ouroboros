"""Branches made fewer and shallower, with every function run to see that it still does what
its blocks did."""

from pathlib import Path

import pytest
from tests.unit.test_c_passes import Built, either
from tests.unit.test_c_raise import high
from tests.unit.test_c_source import needs_clang
from xdsl.ir import Block, Region

from ouroboros.dialects import c

# The statements of a function that takes two numbers, and those of its high-level C.
ASKED = {
    # A test that is all an `if` holds is asked with that of the `if`,
    "h = 1; if (a > 3) { g = b * 3; if (g > 9) h = a; } return h;": (
        "h = 1; if (param_1 > 3 && (int32_t)(g = param_2 * 3) > 9) { h = param_1; } return "
        "(int32_t)h;"
    ),
    "h = 1; if (a > 3) { g = b * 3; if (g > 9 || g < 2) h = a; } return h;": (
        "h = 1; if (param_1 > 3 && ((int32_t)(g = param_2 * 3) > 9 || (int32_t)g < 2)) { h = "
        "param_1; } return (int32_t)h;"
    ),
    # and so is the next one in it,
    "g = 1; if (a > 3) { h = b * 3; if (h > 9) { h = a ^ 5; if (h < 99) g = 4; } } return g;": (
        "g = 1; if (param_1 > 3 && (int32_t)(h = param_2 * 3) > 9 && (int32_t)(h = param_1 ^ "
        "0x5) < 99) { g = 4; } return (int32_t)g;"
    ),
    # but not where one of the two has more to do,
    "h = 1; if (a > 3) { g = b * 3; if (g > 9) h = a; else g = 5; } return h;": (
        "h = 1; if (param_1 > 3) { g = param_2 * 3; if ((int32_t)g > 9) { h = param_1; } else"
        " { g = 5; } } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { g = b * 3; if (g > 9) h = a; h += g; } return h;": (
        "h = 1; if (param_1 > 3) { g = param_2 * 3; if ((int32_t)g > 9) { h = param_1; } h +="
        " g; } return (int32_t)h;"
    ),
    # nor where the test cannot do what comes before it.
    "h = 1; if (a > 3) { g = b * 3; if (b > 2 && g < 99) h = a; } return h;": (
        "h = 1; if (param_1 > 3) { g = param_2 * 3; if (param_2 > 2 && (int32_t)g < 99) { h ="
        " param_1; } } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { g = b * 3; h = a * 5; if (g > 9) h = a; } return h;": (
        "h = 1; if (param_1 > 3) { g = param_2 * 3; h = param_1 * 5; if ((int32_t)g > 9) { h "
        "= param_1; } } return (int32_t)h;"
    ),
    # What adds to a sum is work, and stays a statement.
    "h = g = 1; if (a > 3) { g += b * 3; if (g > 9) h = a; } return h;": (
        "g = 1; h = 1; if (param_1 > 3) { g += param_2 * 3; if ((int32_t)g > 9) { h = "
        "param_1; } } return (int32_t)h;"
    ),
    # The way out a loop begins with is a part of its test,
    "g = a; h = 0; while (h < b) { g = h ^ a; if (g > 90) break; h += 3; } return h;": (
        "g = param_1; h = 0; while ((int32_t)h < param_2 && (int32_t)(g = h ^ param_1) <= 90)"
        " { h += 3; } return (int32_t)h;"
    ),
    "g = a; h = 0; while (h < b) { int v = g; g = v - 1; if (v < 1) break; h += 2; } return h;": (
        "g = param_1; h = 0; while ((int32_t)h < param_2 && (int32_t)g-- >= 1) { h += 2; } "
        "return (int32_t)h;"
    ),
    "h = 0; for (int i = 0; i < b; i++) { if ((g = a * i) > 90) break; h += g; } return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < param_2 && (int32_t)(g = param_1 * "
        "local_1) <= 90; local_1++) { h += g; } return (int32_t)h;"
    ),
    # and so is the next one,
    "g = h = 0; for (int i = 0; i < b; i++) { if ((g = a * i) > 90) break; "
    "if ((h = g ^ 5) > 40) break; g ^= h; } return h + g;": (
        "h = 0; g = 0; for (int32_t local_1 = 0; local_1 < param_2 && (int32_t)(g = param_1 *"
        " local_1) <= 90 && (int32_t)(h = g ^ 0x5) <= 40; local_1++) { g ^= h; } return "
        "(int32_t)(h + g);"
    ),
    "int abs(int); if (a != 77) return b; h = 0; while ((h += b) < 40) if (abs(h) == 5) break; "
    "return h;": (
        "if (param_1 != 77) return param_2; h = 0; while ((int32_t)(h += param_2) < 40 && "
        "(uint32_t)abs(h) != 5) { } return (int32_t)h;"
    ),
    # where it does no more than leave, and does it before all else.
    "h = 0; for (int i = 0; i < b; i++) { if ((g = a * i) > 90) { h = 5; break; } h += g; } "
    "return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { g = param_1 * "
        "local_1; if ((int32_t)g > 90) { h = 5; break; } h += g; } return (int32_t)h;"
    ),
    "h = 0; for (int i = 0; i < b; i++) { h += i; if ((g = a * i) > 90) break; h += g; } "
    "return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { h += local_1; g = "
        "param_1 * local_1; if ((int32_t)g > 90) break; h += g; } return (int32_t)h;"
    ),
    "g = a; h = 0; while (g < b) { g += a | 1; if (g > 90) break; h += g; } return h;": (
        "g = param_1; h = 0; while ((int32_t)g < param_2) { g += param_1 | 0x1; if "
        "((int32_t)g > 90) break; h += g; } return (int32_t)h;"
    ),
    # and leaves the loop something to do.
    "h = 0; do { h += b | 1; if (h == 40) break; } while ((g = h * a) < b); return h;": (
        "h = 0; while ((h += param_2 | 0x1) != 40) { g = h * param_1; if ((int32_t)g >= "
        "param_2) break; } return (int32_t)h;"
    ),
    # The one a `do` ends with is too,
    "int abs(int); if (a != 77) return b; h = 0; do { h += b; g = h * 3; if (g == 41) break; } "
    "while (abs(h) < b); return h;": (
        "if (param_1 != 77) return param_2; h = 0; do { h += param_2; g = h * 3; } while (g "
        "!= 41 && abs(h) < param_2); return (int32_t)h;"
    ),
    # but not where a `continue` goes past it.
    "h = 1; int i = 0; do { i++; if (a > i) { h += 2; if (h == b) continue; h *= 3; } h += i; "
    "if (h > 90) break; } while (i < b); return h;": (
        "h = 1; int32_t local_1 = 0; do { local_1++; if (local_1 < param_1) { h += 2; if (h "
        "== param_2) continue; h *= 3; } h += local_1; if ((int32_t)h > 90) break; } while "
        "(local_1 < param_2); return (int32_t)h;"
    ),
}
ROWS = {
    # What the second arm asks is asked by an `else if`, once what is set right before is set
    # in its test,
    "h = 1; if (a > 3) { h = b * 5; g = 2; } else { g = b * 3; if (g > 9) h = a; } return h;": (
        "h = 1; if (param_1 > 3) { h = param_2 * 5; g = 2; } else if ((int32_t)(g = param_2 *"
        " 3) > 9) { h = param_1; } return (int32_t)h;"
    ),
    # and what the first arm asks as well, with the arms the other way round,
    "h = 1; if (a > 3) { g = b * 3; if (g > 9) h = a; } else h = b; return h;": (
        "h = 1; if (param_1 <= 3) { h = param_2; } else if ((int32_t)(g = param_2 * 3) > 9) {"
        " h = param_1; } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { if (b > 4) { if (a > 60) h = a; else g = 5; } else h = 7; } else h = b; "
    "return h;": (
        "h = 1; if (param_1 <= 3) { h = param_2; } else if (param_2 <= 4) { h = 7; } else if "
        "(param_1 > 60) { h = param_1; } else { g = 5; } return (int32_t)h;"
    ),
    # unless there is more to do.
    "h = 1; if (a > 3) { if (b > 4) h = a; else g = 5; h += b; } else h = b; return h;": (
        "h = 1; if (param_1 > 3) { if (param_2 > 4) { h = param_1; } else { g = 5; } h += "
        "param_2; } else { h = param_2; } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { g = 9; if (b > 4) h = a; else g = 5; } else h = b; return h;": (
        "h = 1; if (param_1 > 3) { g = 9; if (param_2 > 4) { h = param_1; } else { g = 5; } }"
        " else { h = param_2; } return (int32_t)h;"
    ),
    # Where both ask, the one that holds more comes second.
    "h = 1; if (a > 3) { if (b > 4) { h = a; if (b > 60) { g = 2; h++; } } else g = 5; } "
    "else { if (b > 9) h = 8; else g = 6; } return h;": (
        "h = 1; if (param_1 <= 3) { if (param_2 > 9) { h = 8; } else { g = 6; } } else if "
        "(param_2 > 4) { h = param_1; if (param_2 > 60) { g = 2; h++; } } else { g = 5; } "
        "return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { if (b > 4) h = 8; else g = 5; } "
    "else { if (b > 9) { h = a; if (b > 60) { g = 2; h++; } } else g = 6; } return h;": (
        "h = 1; if (param_1 > 3) { if (param_2 > 4) { h = 8; } else { g = 5; } } else if "
        "(param_2 > 9) { h = param_1; if (param_2 > 60) { g = 2; h++; } } else { g = 6; } "
        "return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { if (b > 4) h = 8; else g = 5; } "
    "else { if (b > 9) h = a; else g = 6; } return h;": (
        "h = 1; if (param_1 > 3) { if (param_2 > 4) { h = 8; } else { g = 5; } } else if "
        "(param_2 > 9) { h = param_1; } else { g = 6; } return (int32_t)h;"
    ),
}
CHOICES = {
    # A choice that leaves a variable as it is on one side is an `if`,
    "int x = 0; for (int i = 0; i < b; i++) x = i & a ? x + i : x; return x;": (
        "int32_t local_2 = 0; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { if "
        "((local_1 & param_1) != 0) { local_2 += local_1; } } return local_2;"
    ),
    "int x = 0; for (int i = 0; i < b; i++) x = i & a ? x + 1 : x; return x;": (
        "int32_t local_2 = 0; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { if "
        "((local_1 & param_1) != 0) { local_2++; } } return local_2;"
    ),
    "int x = 5; for (int i = 0; i < b; i++) { g = i; x = i & a ? x : i; h = x; } return x;": (
        "int32_t local_2 = 5; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { g = "
        "local_1; if ((local_1 & param_1) == 0) { local_2 = local_1; } h = local_2; } return "
        "local_2;"
    ),
    # and so is one that leaves a place in memory as it is.
    "m[1] = 6; m[a & 3] = b > 7 ? a : m[a & 3]; return m[1];": (
        "((uint32_t *)m)[1] = 6; if (param_2 > 7) { ((uint32_t *)m)[param_1 & 0x3] = param_1;"
        " } return (int32_t)((uint32_t *)m)[1];"
    ),
    # What is all the second arm does is an `else if`,
    "g = 1; if (a > 3) { g = 4; h = b; } else h = b > 7 ? a : 9; return g;": (
        "g = 1; if (param_1 > 3) { g = 4; h = param_2; } else if (param_2 > 7) { h = param_1;"
        " } else { h = 9; } return (int32_t)g;"
    ),
    "g = h = 1; if (a > 3) { g = 4; h = b; } else h = b > 7 ? a : h; return g * h;": (
        "h = 1; g = 1; if (param_1 > 3) { g = 4; h = param_2; } else if (param_2 > 7) { h = "
        "param_1; } return (int32_t)(g * h);"
    ),
    "char c = 0; g = 1; if (a > 3) g = 4; else c = b > 7 ? a : 9; return c * 5 + g;": (
        "g = 1; int8_t local_1; if (param_1 > 3) { g = 4; local_1 = 0; } else if (param_2 > "
        "7) { local_1 = (uint8_t)param_1; } else { local_1 = 9; } return "
        "(int32_t)((int32_t)local_1 * 5 + g);"
    ),
    # and so is what is all the first arm does,
    "g = 1; if (a > 3) h = b > 7 ? a : 9; else { g = 4; h = b; } return g;": (
        "g = 1; if (param_1 <= 3) { g = 4; h = param_2; } else if (param_2 > 7) { h = "
        "param_1; } else { h = 9; } return (int32_t)g;"
    ),
    # but not with something else to do, or in an `if` with one arm.
    "g = 1; if (a > 3) { g = 4; h = b; } else { h = b > 7 ? a : 9; g = 2; } return g;": (
        "g = 1; if (param_1 > 3) { g = 4; h = param_2; } else { h = param_2 > 7 ? param_1 : "
        "9; g = 2; } return (int32_t)g;"
    ),
    "g = 1; if (a > 3) { g = 4; h = b; } else { g = 2; h = b > 7 ? a : 9; } return g;": (
        "g = 1; if (param_1 > 3) { g = 4; h = param_2; } else { g = 2; h = param_2 > 7 ? "
        "param_1 : 9; } return (int32_t)g;"
    ),
    "h = 1; if (a > 3) h = b > 7 ? a * 3 : 9; return h;": (
        "h = 1; if (param_1 > 3) { h = param_2 > 7 ? param_1 * 3 : 9; } return (int32_t)h;"
    ),
}


@needs_clang
@pytest.mark.parametrize("wanted", [ASKED, ROWS, CHOICES], ids=["asked", "rows", "choices"])
def test_what_stands_one_in_another_stands_side_by_side(
    tmp_path: Path, wanted: dict[str, str]
) -> None:
    assert high(tmp_path, wanted) == wanted


def ways_out() -> Built:
    """Loops that begin or end with a `break`, and either have no test of their own or do
    something else where they stay."""
    f = Built()

    def leave() -> None:
        f.jump(c.BreakOp)

    def stay() -> None:
        f.statement(f.call("s"))

    with f.loop(f.const(1)):
        with f.branch(f.call("a")):
            leave()
        stay()
    body = Block()
    with f.inside(body):
        with f.branch(f.call("a")):
            leave()
        stay()
    f.block.add_op(c.ForOp(regions=[Region(), Region(), Region(), Region(body)]))
    with f.loop(f.call("t")):
        either(f, f.call("a"), leave, stay)
    return f


def test_a_way_out_stays_where_there_is_no_test_or_more_to_do() -> None:
    assert ways_out().printed("c_flat") == ways_out().printed()


def test_a_side_of_a_choice_keeps_the_type_of_the_choice() -> None:
    f = Built()
    wide, x = f.local("wide", c.IntType.of(64)), f.local("x", c.IntType.of(32, signed=True))
    either(
        f,
        f.call("a"),
        lambda: f.statement(f.call("s")),
        lambda: f.statement(f.assign(wide, f.select(f.call("t"), f.read(x), f.const(5)))),
    )
    assert "wide = (uint32_t)x;" in f.printed("c_flat")
