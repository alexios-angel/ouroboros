"""Known numbers worked out by the compiled module, against answers recorded from the Python.

The Python's own `evaluate` is last in `emulation/vm.py` in commit 419502eec3f7.
`tests/recorded/evaluate.txt` has a line for each computation of p-code that it
knew and each width of its inputs: how many of the questions below come to a
number, and a digest of all the answers, cut to the width of the result.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from hashlib import sha256
from itertools import product
from pathlib import Path

from ouroboros._ouro import evaluate
from ouroboros.core.bits import mask
from ouroboros.sleigh.types import OPCODE_NUMBERS, OPCODES

RECORDED = Path(__file__).parents[1] / "recorded/evaluate.txt"
WIDTHS = (1, 2, 4, 8, 15, 16, 32, 64)
OF_ONE = {
    "COPY", "INT_ZEXT", "INT_SEXT", "INT_2COMP", "INT_NEGATE", "BOOL_NEGATE", "POPCOUNT",
    "LZCOUNT",
}  # fmt: skip

Question = tuple[int, list[int], list[int], int]


def edges(size: int) -> list[int]:
    """The ends of what the bytes hold, those around the sign, and a few in between."""
    most = mask(8 * size)
    few = {0, 1, 2, 9, size, 8 * size - 1, 8 * size, most // 3}
    return sorted(few | {most >> 1, (most >> 1) + 1, most - 1, most})


def questions(code: int, size: int) -> Iterator[Question]:
    if OPCODES.get(code) in OF_ONE:
        for out, value in product(WIDTHS, edges(size)):
            yield code, [value], [size], out
        return
    for out, first, second in product((1, size, 16, 64), edges(size), edges(size)):
        yield code, [first, second], [size, size], out
    # What a shift goes by, and the lower part of a whole, may have a width of their own.
    for first, second in product(edges(size), edges(1)):
        yield code, [first, second], [size, 1], size


def lines(works_out: Callable[..., int | None]) -> Iterator[str]:
    # Every number of a computation, the one that names none, and a few past the last.
    for code, size in product(range(max(OPCODES) + 4), WIDTHS):
        answers = [works_out(*question) for question in questions(code, size)]
        if known := sum(answer is not None for answer in answers):
            digest = sha256(repr(answers).encode()).hexdigest()[:16]
            yield f"{OPCODES[code]} {size} {known} {digest}"


def test_known_numbers_come_to_what_was_recorded() -> None:
    assert list(lines(evaluate)) == RECORDED.read_text().splitlines()


def test_a_number_that_does_not_fit_is_cut_to_its_width() -> None:
    copy, add = OPCODE_NUMBERS["COPY"], OPCODE_NUMBERS["INT_ADD"]
    assert evaluate(copy, [-1], [4], 8) == mask(32)
    assert evaluate(copy, [(1 << 600) + 5], [64], 64) == 5
    assert evaluate(copy, [-(1 << 600) - 1], [64], 64) == mask(512)
    assert evaluate(add, [mask(64) + 2, 1 << 64], [8, 8], 8) == 1
    # No number is wider than 64 bytes.
    assert evaluate(copy, [1], [65], 64) is None
