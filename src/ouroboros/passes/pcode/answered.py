"""Answers a test that tests before it have answered: past `if (n <= 1)`, `n == 2` is false and
`n < 5` is true.

A compiler that is told not to optimize leaves such tests in, as does one that puts a function
in the place of a call. Each comparison of a value with a number is read as the ranges of
numbers it is true for. The tests on the only way to a block leave some of them, and a later
comparison that is true, or false, for all of these is no test.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from xdsl.dialects import cf
from xdsl.ir import Block, Operation, Region, SSAValue
from xdsl.rewriter import InsertPoint, Rewriter

from ouroboros.dialects.pcode import BoolOp, ConstOp, constant, size_of
from ouroboros.passes.graph.edges import successor_edges
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.passes.pcode.simplify import run_step
from ouroboros.passes.pcode.unthread import known_in

# The number of the compiled step that has each branch on a constant go one way.
_FOLD_BRANCHES = 6

# Ranges of numbers in their order, each by its first and by the one after its last.
type Ranges = list[tuple[int, int]]

COMPARED = {
    *("INT_EQUAL", "INT_NOTEQUAL", "INT_LESS", "INT_LESSEQUAL", "INT_SLESS", "INT_SLESSEQUAL")
}


def answer_tests(region: Region) -> bool:
    """Write each comparison as the number it is known to be, and take the way that is left of
    a test on one; whether there was any."""
    answers = [
        (test, answer)
        for block, known in known_in(region, found_by).items()
        for test, value, ranges in (compared_in(block) if known else ())
        if (answer := answer_of(value, ranges, known)) is not None
    ]
    for test, answer in answers:
        made = ConstOp.of(answer, size_of(test))
        assert isinstance(test.owner, Operation)
        Rewriter.insert_op(made, InsertPoint.before(test.owner))
        test.replace_all_uses_with(made.result)
    if answers:
        run_step(region, _FOLD_BRANCHES, ())
    return bool(answers)


def answer_of(
    value: SSAValue, ranges: Ranges, known: Iterable[tuple[SSAValue, Ranges]]
) -> int | None:
    """1 or 0 where a comparison is true or false for all that `value` may still be."""
    whole = [(0, 1 << 8 * size_of(value))]
    left = whole
    for one, held in known:
        left = common(left, held) if one is value else left
    if left == whole or not left:
        return None
    if not common(left, ranges):
        return 0
    return None if common(left, others(ranges, whole[0][1])) else 1


def compared_in(block: Block) -> Iterator[tuple[SSAValue, SSAValue, Ranges]]:
    """Each comparison of a block that something reads, with what `compared` says of it."""
    for op in block.ops:
        found = compared(op.results[0]) if op.results and op.results[0].uses else None
        if found is not None:
            yield op.results[0], *found


def found_by(block: Block) -> list[tuple[tuple[SSAValue, Ranges], ...]]:
    """What the test a block ends with leaves of a value, for each way on from there."""
    last = block.last_op
    test = last.cond.owner if isinstance(last, cf.ConditionalBranchOp) else None
    found = compared(test.input) if isinstance(test, BoolOp) else None
    if found is None:
        return [() for _ in successor_edges(block)]
    value, ranges = found
    return [((value, ranges),), ((value, others(ranges, 1 << 8 * size_of(value))),)]


def compared(test: SSAValue) -> tuple[SSAValue, Ranges] | None:
    """The value a comparison with a number is of, and the numbers it is true for."""
    name = name_of(test) or ""
    sides = match(test, name) if name in COMPARED else None
    if sides is None:
        return None
    for value, other in (sides, sides[::-1]):
        number = constant(other)
        if number is not None and constant(value) is None:
            return value, true_for(name, number, 1 << 8 * size_of(value), value is sides[0])
    return None


def true_for(name: str, number: int, top: int, first: bool) -> Ranges:
    """The numbers below `top` that a comparison with `number` is true for, as its `first`
    side or as the other."""
    if name in ("INT_EQUAL", "INT_NOTEQUAL"):
        equal = [(number, number + 1)]
        return equal if name == "INT_EQUAL" else others(equal, top)
    # Signed numbers are in the order of unsigned ones once half of all is added.
    half = top >> 1 if name.startswith("INT_S") else 0
    at, equal_too = (number + half) % top, name.endswith("EQUAL")
    return moved([(0, at + equal_too) if first else (at + 1 - equal_too, top)], half)


def moved(ranges: Ranges, half: int) -> Ranges:
    """Ranges with `half` of all numbers taken from each number, or added to those below it."""
    low = [(start + half, stop + half) for start, stop in common(ranges, [(0, half)])]
    return [(max(a, half) - half, b - half) for a, b in ranges if b > max(a, half)] + low


def common(some: Ranges, more: Ranges) -> Ranges:
    """The numbers that are in both."""
    cut = [(max(a, c), min(b, d)) for a, b in some for c, d in more]
    return [(start, stop) for start, stop in cut if start < stop]


def others(ranges: Ranges, top: int) -> Ranges:
    """The numbers below `top` that are in none of the ranges."""
    edges = [0, *(edge for each in ranges for edge in each), top]
    pairs = zip(edges[::2], edges[1::2], strict=True)
    return [(start, stop) for start, stop in pairs if start < stop]
