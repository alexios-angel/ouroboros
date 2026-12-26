"""Tests written with `&&`, `||` and comparisons rather than as numbers held against 0."""

from __future__ import annotations

from pathlib import Path

from tests.unit.test_c_raise import high
from tests.unit.test_c_source import needs_clang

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


@needs_clang
def test_a_choice_with_0_that_is_held_against_0_is_joined_tests(tmp_path: Path) -> None:
    bodies = {
        f"g = a & 3; h = 1; if ({test}) {{ h = 5; }} return h;": (
            f"g = param_1 & 0x3; h = 1; if ({written}) {{ h = 5; }} return (int32_t)h;"
        )
        for test, written in TESTS.items()
    }
    assert high(tmp_path, bodies) == bodies
