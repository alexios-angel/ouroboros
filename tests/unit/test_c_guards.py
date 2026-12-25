"""Arms that leave early, with every function run to see that it still does what its blocks
did."""

from pathlib import Path

from tests.unit.test_c_passes import Built, either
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


@needs_clang
def test_an_arm_leaves_where_the_other_then_stands_less_deep(tmp_path: Path) -> None:
    assert high(tmp_path, LEFT) == LEFT


def test_a_function_that_gives_nothing_is_left_and_no_way_out_is_added_twice() -> None:
    f = Built()

    def busy() -> None:
        with f.loop(f.call("t")):
            f.statement(f.call("s"))

    def leave() -> None:
        f.block.add_op(c.BreakOp())

    with f.loop(f.const(1)):
        either(f, f.call("a"), leave, busy)
    either(f, f.call("b"), lambda: f.statement(f.call("r")), busy)
    text = " ".join(f.printed("c_guards").split())
    assert "if (a()) break; while (t()) { s(); } }" in text
    assert text.endswith("if (b()) { r(); return; } while (t()) { s(); } }")
