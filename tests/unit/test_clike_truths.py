"""Tests written with `&&`, `||` and comparisons rather than as numbers held against 0."""

from __future__ import annotations

from pathlib import Path

from tests.unit.test_c_source import needs_clang
from tests.unit.test_to_clike import high

# A test, and how it is written.
TESTS = {
    "(a < b ? g : 0) != 0": "param_1 < param_2 && g != 0",
    "(a < b ? 0 : g) != 0": "param_1 >= param_2 && g != 0",
    "(a < b ? g : 0) == 0": "param_1 >= param_2 || g == 0",
    "(a < b ? 0 : g) == 0": "param_1 < param_2 || g == 0",
    "(a < b ? (b > 3 ? g : 0) : 0) != 0": "param_1 < param_2 && param_2 > 3 && g != 0",
    "(unsigned)(a == b) != 0": "param_1 == param_2",
    "(long)(unsigned char)(a == b) == 0": "param_1 != param_2",
    # Another number than 0 on either side says something else.
    "(a < b ? g : 1) != 0": "(param_1 < param_2 ? g : 1) != 0",
    "(a < b ? g : 0) != 1": "(param_1 < param_2 ? g : 0) != 1",
    "(float)(a == b) != 0": "(float)(uint32_t)(param_1 == param_2) != (float)0",
}


# A function that sets a truth or 1 or 0, and how it is written.
SET = {
    "if (a == 2) { c = 1; } else { c = a > b && b != 1; }": (
        "g = param_1 == 2 || param_2 < param_1 && param_2 != 1;"
    ),
    "if (a == 2) { c = 0; } else { c = a > b || b == 1; }": (
        "g = param_1 != 2 && (param_2 < param_1 || param_2 == 1);"
    ),
    "if (a == 2) { c = a > b && b != 1; } else { c = 0; }": (
        "g = param_1 == 2 && (param_2 < param_1 && param_2 != 1);"
    ),
    "if (a == 2) { c = 3; } else { c = a > b && b != 1; }": (
        "uint32_t local_1 = 3; if (param_1 != 2) { local_1 = param_2 < param_1 && "
        "param_2 != 1; } g = local_1;"
    ),
    # A choice between other numbers stays out of the next one.
    "if (a == 2) { c = 1; } else { c = b == 1 ? 3 : a > b; }": (
        "uint32_t local_1; if (param_1 == 2) { local_1 = 1; } else if (param_2 == 1) { "
        "local_1 = 3; } else { local_1 = (uint32_t)(param_2 < param_1); } g = local_1;"
    ),
    "if (a == 2) { c = 5; } else { c = b > 1 ? a + b : 7; }": (
        "uint32_t local_1; if (param_1 == 2) { local_1 = 5; } else if (param_2 > 1) { "
        "local_1 = param_1 + param_2; } else { local_1 = 7; } g = local_1;"
    ),
}


@needs_clang
def test_a_truth_of_two_tests_or_a_1_is_one_truth(tmp_path: Path) -> None:
    bodies = {
        f"int c; {body} g = c; h = a; return g;": f"{written} h = param_1; return (int32_t)g;"
        for body, written in SET.items()
    }
    assert high(tmp_path, bodies) == bodies


@needs_clang
def test_a_choice_with_0_that_is_held_against_0_is_joined_tests(tmp_path: Path) -> None:
    bodies = {
        f"g = a & 3; h = 1; if ({test}) {{ h = 5; }} return h;": (
            f"g = param_1 & 0x3; h = 1; if ({written}) {{ h = 5; }} return (int32_t)h;"
        )
        for test, written in TESTS.items()
    }
    assert high(tmp_path, bodies) == bodies
