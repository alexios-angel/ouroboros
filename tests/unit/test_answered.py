"""Tests that tests before them have answered: which numbers a comparison is true for, and what
is left of the functions."""

from collections.abc import Callable
from operator import eq, le, lt, ne
from pathlib import Path
from typing import cast

import pytest
from tests.unit.test_c_source import needs_clang
from tests.unit.test_straighten import changed
from xdsl.dialects import cf
from xdsl.ir import Operation, Region

from ouroboros.dialects.pcode import ConstOp
from ouroboros.passes.pcode.answered import answer_tests, compared, true_for

COMPARES: dict[str, Callable[[int, int], bool]] = {
    "INT_EQUAL": eq,
    "INT_NOTEQUAL": ne,
    "INT_LESS": lt,
    "INT_LESSEQUAL": le,
}


@pytest.mark.parametrize("name", [*COMPARES, "INT_SLESS", "INT_SLESSEQUAL"])
def test_the_ranges_of_a_comparison_are_the_numbers_it_is_true_for(name: str) -> None:
    compare = COMPARES[name.replace("_S", "_")]
    signed = 8 if "_S" in name else 0
    for number in range(16):
        for first in (True, False):
            sides = [((one + signed) % 16, (number + signed) % 16) for one in range(16)]
            wanted = [compare(*(side if first else side[::-1])) for side in sides]
            ranges = true_for(name, number, 16, first)
            assert ranges == sorted(ranges) and all(low < high for low, high in ranges)
            assert [any(low <= one < high for low, high in ranges) for one in range(16)] == wanted


# Each function, with how many comparisons are read in it once those that are answered are not.
ANSWERED = {
    "if (a <= 1) { if (a == 2) b++; return b; } return 7;": 1,
    "if (a <= 1) { if (a < 5) b++; return b; } return 7;": 1,
    "if (a < 0) return a == 3; return b;": 1,
    # What is left after two tests may answer a third, signed or not,
    "if (a > 3) if (a < 5) if (a != 4) b++; return b;": 2,
    "if (a >= 0) if (a < 9) if ((unsigned)a > 8) b++; return b;": 2,
    # and what is left where a test fails is answered as well.
    "if (a > 3) return 7; if (a > 5) b++; return b;": 1,
    # A test that may still go both ways stays, as does one of another value, or of one that
    # is changed, and one that another way leads to.
    "if (a <= 1) { if (a == 0) b++; return b; } return 7;": 2,
    "if (a <= 1) { if (b == 2) b++; return b; } return 7;": 2,
    "if (a <= 1) { a += b; if (a == 2) b++; return b; } return 7;": 2,
    "if (a <= 1 || b) { if (a == 2) b++; return b; } return 7;": 3,
}


@needs_clang
def test_a_test_that_is_answered_already_is_no_test(tmp_path: Path) -> None:
    found = []

    def change(region: Region) -> None:
        before = len(read(region))
        changes = answer_tests(region)
        found.append(len(read(region)))
        assert changes == (found[-1] < before)
        # Nor is there a way left to go where it would be false.
        tests = [op.cond for op in region.walk() if isinstance(op, cf.ConditionalBranchOp)]
        assert not any(
            isinstance(cast(Operation, test.owner).operands[0].owner, ConstOp) for test in tests
        )

    def read(region: Region) -> list[Operation]:
        ops = [op for op in region.walk() if op.results and op.results[0].uses]
        return [op for op in ops if compared(op.results[0]) is not None]

    changed(tmp_path, ANSWERED, change)
    assert dict(zip(ANSWERED, found, strict=True)) == ANSWERED
