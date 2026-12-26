"""Strings in memory, found as Ghidra's string search finds them.

This is what the flat interface's `findStrings` and `findPascalStrings` ask (`api/flat_data.py`).
Ghidra's searcher (`ghidra.program.util.string` and `ghidra.util.ascii`, 12.2) was read for
what it does and is written here anew; none of its code is copied.

Ghidra reads each range of memory that has bytes from the file (ranges that touch are one)
with a list of matchers, one for each width a character may have and each offset the first
character may sit at. A matcher reads characters one after another. It begins a run of text
(printable ASCII, tab, line feed and carriage return) only at a character whose index in the
range is a multiple of the alignment counted in characters, and reports the run when a zero,
a character that is not text, or the end of the range stops it, if the run has at least the
number of characters asked for. Runs are reported in the order the byte that stops them is
met, the matchers taken in the list's order where one byte stops several, and the runs the
end of a range stops after all the others.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal, NamedTuple

from ouroboros.db.program import ProgramDB, Segment

# How many characters a matcher reads at a time.
PIECE = 1 << 20
# What Ghidra's search counts as text. A character wider than a byte is put in one byte first:
# itself when it is below 0x80, and 0x80, which is neither text nor a zero, when it is not.
TEXT = re.compile(rb"[\t\n\r\x20-\x7e]+")
# Ghidra's names for what its search finds, by the bytes one character takes.
TYPES = {1: "string", 2: "unicode", 4: "unicode32"}

type Order = Literal["little", "big"]
# Where a search looks: a block, ranges of addresses (each start and the address after its
# end), or all memory.
type Where = Segment | Iterable[tuple[int, int]] | None


@dataclass(slots=True, frozen=True)
class FoundString:
    """A string the search found: where it starts, the bytes it takes (a zero that ends it and
    a length before it among them), Ghidra's name for its kind, and its text."""

    address: int
    length: int
    type: str
    value: str


class Run(NamedTuple):
    """A run of text one matcher reported."""

    # Where the range it was found in begins.
    range_start: int
    start: int
    # The bytes it takes, a zero that ends it among them.
    length: int
    # The bytes one of its characters takes.
    width: int
    # Whether a zero ends it.
    ended: bool


def codec(width: int, order: Order) -> str:
    """The codec that reads characters of `width` bytes in this byte order."""
    return "ascii" if width == 1 else f"utf-{8 * width}-{'le' if order == 'little' else 'be'}"


def loaded(program: ProgramDB, where: Where) -> list[tuple[int, int]]:
    """The ranges of `where` that have bytes from the file, in order, with ranges that touch
    made one, as Ghidra's sets of addresses are."""
    if isinstance(where, Segment):
        where = [(where.start, where.stop)]
    asked = None if where is None else list(where)
    pieces = []
    for block in program.segments():
        lo, hi = block.start, block.start + min(block.file_size, block.size)
        for start, stop in [(lo, hi)] if asked is None else asked:
            if max(lo, start) < min(hi, stop):
                pieces.append((max(lo, start), min(hi, stop)))
    ranges: list[tuple[int, int]] = []
    for start, stop in sorted(pieces):
        if ranges and start <= ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], stop))
        else:
            ranges.append((start, stop))
    return ranges


def matchers(widths: Iterable[int], alignment: int) -> list[tuple[int, int]]:
    """The width of a character and the offset of the first one, for each of Ghidra's
    matchers in its order: a width is read from a later offset too only where the alignment
    lets a string begin there."""
    offsets = {
        1: (0,),
        2: (0, 1) if alignment == 1 else (0,),
        4: (0, 2, 1, 3) if alignment == 1 else (0, 2) if alignment == 2 else (0,),
    }
    return [(width, offset) for width in widths for offset in offsets[width]]


def _runs(
    program: ProgramDB,
    lo: int,
    hi: int,
    width: int,
    offset: int,
    shortest: int,
    alignment: int,
    order: Order,
) -> Iterator[tuple[int, Run]]:
    """What one matcher reports in [lo, hi), each with the address it is reported at: that of
    the last byte of the character that stops the run, or `hi` for a run the range ends."""
    step = max(alignment // width, 1)
    unit = ("<" if order == "little" else ">") + ("H" if width == 2 else "I")
    # The first character of the next piece, its index in the range, and how many to read.
    at, first, size = lo + offset, 0, PIECE
    while at + width <= hi:
        left = (hi - at) // width
        count = min(size, left)
        data = program.read(at, count * width)
        chars = (
            data
            if width == 1
            else bytes(min(char, 0x80) for (char,) in struct.iter_unpack(unit, data))
        )
        resume = None
        for match in TEXT.finditer(chars):
            begin, end = match.span()
            if end == count < left:
                # The piece ends inside this run: the next piece begins with it.
                resume = begin
                break
            start = -(-(first + begin) // step) * step
            ended = end < count and chars[end] == 0
            if start < first + end and first + end - start >= shortest:
                reported = at + end * width + width - 1 if end < count else hi
                length = (first + end - start + ended) * width
                yield reported, Run(lo, lo + offset + start * width, length, width, ended)
        if resume is None:
            at, first, size = at + count * width, first + count, PIECE
        elif resume:
            at, first = at + resume * width, first + resume
        else:
            # One run fills the piece: read more of it at once.
            size *= 2


def search(
    program: ProgramDB,
    where: Where,
    shortest: int,
    alignment: int,
    widths: Iterable[int],
    order: Order,
) -> Iterator[Run]:
    """Each run of text Ghidra's search reports in `where`, in the order it reports them."""
    readers = matchers(widths, alignment)
    for lo, hi in loaded(program, where):
        # A range begins at the first address on it that the alignment allows.
        lo += -lo % alignment
        found = [
            (reported, index, run)
            for index, (width, offset) in enumerate(readers)
            for reported, run in _runs(program, lo, hi, width, offset, shortest, alignment, order)
        ]
        found.sort(key=lambda each: each[:2])
        yield from (run for _, _, run in found)


def text(program: ProgramDB, run: Run, order: Order) -> FoundString:
    """The string a run of text is."""
    data = program.read(run.start, run.length - run.ended * run.width)
    return FoundString(
        run.start, run.length, TYPES[run.width], data.decode(codec(run.width, order))
    )


def pascal(program: ProgramDB, run: Run, alignment: int, order: Order) -> FoundString | None:
    """The string with its length before it that a run of text is, if Ghidra takes it for one.

    The length is a number of two bytes (or of one, for characters of one byte) in the
    program's byte order, just before the run or in its first bytes, and counts the
    characters after it but a zero that ends them. Each place is tried in Ghidra's order.
    """
    if run.width == 2:
        places = ((-2, 2), (0, 2))
    elif alignment == 1:
        places = ((-2, 2), (-1, 1), (-1, 2), (0, 1), (0, 2))
    else:
        places = ((-2, 2), (0, 1), (0, 2))
    for before, size in places:
        at = run.start + before
        if at < run.range_start:
            continue
        data = program.read(at, size)
        # A length that memory does not hold reads as -1, as it does in Ghidra.
        told = int.from_bytes(data, order, signed=size == 2) if len(data) == size else -1
        if told == (run.length - before - size) // run.width - run.ended:
            end = run.start + run.length - run.ended * run.width
            kind = (
                "PascalUnicode"
                if run.width == 2
                else "PascalString"
                if size == 2
                else "PascalString255"
            )
            value = program.read(at + size, max(told, 0) * run.width)
            return FoundString(at, end - at, kind, value.decode(codec(run.width, order)))
    return None
