"""What tests of a function showed of a piece of its work.

A function is run on made-up inputs (`evaluate.py`). In each test the piece had a value, or
did something, the variables and memory were as they were, and it read some bytes. An
argument has its value in each test too, so whether a call could stand for the piece is
answered from what is noted here.
"""

from __future__ import annotations

import random
import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from xdsl.ir import Operation, SSAValue

from ouroboros.core import floating
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike, cs
from ouroboros.passes.clike.needs import read_places
from ouroboros.passes.clike.numbers import REAL, Kind, fit
from ouroboros.passes.machine.evaluate import Answer, Memory, Ran
from ouroboros.passes.machine.probe import unfixed

# In how many of the tests a value must be known.
ENOUGH = 12
# How many steps of the emulator a function may take in place of the work in one test: some
# for each statement of the work that ran in it.
FLOOR = 500
PER_STATEMENT = 64


@dataclass(slots=True)
class Atom:
    """An argument a call could be given: how it is written, its value in each test, how
    likely it is, 0 the likeliest, and the bytes it reads itself in each test, where it
    may read any."""

    recipe: tuple[Any, ...]
    values: tuple[int, ...]
    rank: int
    reads: tuple[set[int], ...] = ()

    def places(self) -> list[SSAValue]:
        """The variables it reads."""
        return places_of(self.recipe)

    def size(self) -> int:
        """How many operations a call pays for it."""
        if self.recipe[0] == "start":
            return len(self.recipe) - 1
        return 1 if self.recipe[0] in ("read", "const") else 3


def places_of(recipe: tuple[Any, ...]) -> list[SSAValue]:
    """The variables an argument written so reads."""
    if recipe[0] == "start":
        return [place for op in recipe[1:] for place in read_places(op)]
    return [recipe[1]] if recipe[0] in ("read", "op", "cast") else []


@dataclass(slots=True)
class Seen:
    """The tests in which a piece of work was known: its value, the variables and memory
    as they were, the bytes it read, and how many times its statements ran, in each; and
    what a function gave back in one of them, by its arguments. For statements that act,
    their events and the run's own memory after them, in each."""

    tests: list[int]
    values: list[int]
    variables: list[dict[Any, int | None]]
    memories: list[Memory]
    reads: list[set[int]]
    spent: list[int]
    memo: dict[tuple[int, int, tuple[int, ...]], tuple[int | None, set[int]]] = field(
        default_factory=dict
    )
    events: list[list[tuple[Any, ...]]] = field(default_factory=list)
    after: list[dict[int, int | None]] = field(default_factory=list)

    def unread(self, given: tuple[Atom, ...], index: int) -> set[int]:
        """The bytes the work read in one of the tests but those its arguments read."""
        return self.reads[index].difference(*(atom.reads[index] for atom in given if atom.reads))

    def budget(self, index: int) -> int:
        """How many steps a function may take in place of the work in one of the tests."""
        return FLOOR + PER_STATEMENT * self.spent[index]


class Inputs:
    """Made-up inputs, test by test: numbers at the edges and the function's own
    constants first, then those again and small numbers, the smallest the most, drawn from
    a seeded generator. An address points at memory nobody wrote."""

    def __init__(self, function: clike.FuncOp) -> None:
        constants = sorted(
            {op.value.data for op in function.walk() if isinstance(op, clike.ConstOp)} - {0, 1, 2}
        )
        constants = [n for n in constants if abs(n) < 1 << 16][:16]
        self.edges = [0, 1, 2, 3, 4, 7, 8, 10, 16, 100, -1, -2, *constants]

    def answer(self, test: int) -> Answer:
        def given(key: tuple[Any, ...], kind: Kind) -> int:
            tag = zlib.crc32(repr(key).encode())
            if kind[2] == REAL:
                number = self.edges[(test + tag) % len(self.edges)] + test % 4 / 4
                return floating.encode(number, kind[0] // 8) or 0
            if kind[2]:
                return 0x10_0000_0000 + test * 0x100_0000 + (tag & 0xFFFF0)
            if test < len(self.edges):
                return fit(self.edges[(test + tag) % len(self.edges)], kind)
            drawn = random.Random(f"{test}:{tag}")
            bits = drawn.choice((0, 1, 6, 12, 20, None))
            if bits is None:
                return fit(drawn.choice(self.edges), kind)
            return fit(drawn.randrange(-(1 << bits), 1 << bits), kind)

        return given


def works_out(row: cs.Abstraction, seen: Seen, kind: Kind, given: tuple[Atom, ...]) -> bool:
    """Whether the abstraction `row` of `given` gives the value seen in every test, where
    the work read memory a test made up only if `row` reads memory. One that only gives
    back what it is given makes an abstraction of a copy (`gcd(x, x)` and `gcd(x, 0)` are
    `x`, and the count of the ones of a truth is the truth), and is refused."""
    tests = range(len(seen.values))
    if any(seen.unread(given, index) for index in tests) != row.reads:
        return False
    if any([fit(value, kind) for value in atom.values] == seen.values for atom in given):
        return False
    return all(worked(row, given, seen, index, kind) for index in tests)


def worked(
    row: cs.Abstraction, given: tuple[Atom, ...], seen: Seen, index: int, kind: Kind
) -> bool:
    """Whether `row` of `given` gives the value seen in the test `index`, reading memory
    as the test left it, and every byte the work read there."""
    touched: set[int] = set()

    def load(address: int) -> int | None:
        touched.add(address)
        return seen.memories[index].byte(address)

    # ponytail: the first value is taken to be 64 bits wide, as a pointer is on a 64-bit
    # target; only an algorithm that reads memory asks, to wrap an address. On a 32-bit
    # target a test whose string runs past the top of memory refuses the match; give each
    # argument its width if one needs it.
    found = row.work([atom.values[index] for atom in given], 64, load)
    if found is None or fit(found, kind) != seen.values[index]:
        return False
    return seen.unread(given, index) <= touched


def settled(ops: Iterable[Operation], seen: Seen, runs: Sequence[Ran]) -> bool:
    """Whether everything the operations `ops` ask, but a constant, came out both ways in
    the tests that knew what they gave: what they do the way none took, none has shown."""
    # ponytail: a case of a `switch` that no test took is not asked about.
    ways: dict[SSAValue, set[bool]] = {}
    for test in seen.tests:
        for value, came in runs[test].ways.items():
            ways.setdefault(value, set()).update(came)
    asked = (result for op in ops for result in op.results if not isinstance(op, clike.ConstOp))
    return all(len(ways.get(value, (0, 1))) == 2 for value in asked)


def read_in(run: Ran, ops: set[Operation], program: ProgramDB) -> set[int]:
    """The bytes the operations `ops` read in a run, but those the file fixes."""
    return {
        byte
        for op, address, size in run.reads
        if op in ops and unfixed(program, address)
        for byte in range(address, address + size)
    }
