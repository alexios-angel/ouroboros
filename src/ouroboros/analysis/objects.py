"""The global objects of a program: where each begins, how long it is and what it is called.

A symbol with a size says all three. Where the file names nothing, the code does: an address
it reads or writes begins an object, which runs on to the next such address. One whose
address the code takes may be an array it walks, so it runs on over those that are only read
and written, to the next whose address is taken as well.

Every address belongs to one object, whichever function asks. Two functions that reach the
same bytes by different addresses then write them as parts of the same thing, and a program
made from what is written has them in one place again. An object too long is only harder to
read, and one too short would lose what the code finds past its end: where the two are the
choice, an object is long.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Set
from typing import NamedTuple

from ouroboros.analysis.session import Analysis
from ouroboros.loaders.clang import GAP
from ouroboros.sleigh.decoder import DecodeError

# AArch64 makes an address in two steps, the first of which names the page it is in.
PAGE = 0xFFF
# How far before an object an address may lie that an index is added to.
NEAR = 64
# The most bytes of a global that may be one number.
WIDEST = 16
# The characters an index is counted from: `digits[c - '0']`.
FIRST = "0Aa "
NOWHERE = 1 << 64
# What the C library's start-up code puts before the read-only data of a program.
MARK = "_IO_stdin_used"


class Object(NamedTuple):
    address: int
    size: int
    name: str

    @property
    def stop(self) -> int:
        return self.address + self.size


def object_at(analysis: Analysis, address: int) -> Object | None:
    """The object that holds the byte at `address`, or in C source the one it lies beside;
    None where the program has no memory."""
    program = analysis.program
    segment = program.segment_at(address)
    if segment is None:
        return _beside(analysis, address) if analysis.frontend == "c" else None
    low, high = segment.start, segment.stop
    # A name that starts with `$` is a marker the assembler left.
    # ponytail: a symbol inside another's bytes ends it. Look further back for one that
    # covers the address if a program with such symbols comes up.
    # Data inside a function, such as a table of jumps, is no part of it.
    start, size = program.execute(
        "SELECT address, max(iif(kind = 'function', 0, size)) FROM symbols WHERE address ="
        " (SELECT max(address) FROM symbols WHERE address BETWEEN ? AND ? AND name NOT LIKE '$%')"
        " AND name NOT LIKE '$%'",
        (low, address),
    ).fetchone()
    if start is not None and address < start + size:
        return Object(start, size, program.name_at(start) or f"DAT_{start:08x}")
    (after,) = program.execute(
        "SELECT min(address) FROM symbols WHERE address > ? AND name NOT LIKE '$%'", (address,)
    ).fetchone()
    starts = _starts(
        analysis,
        low if start is None else start + size,
        high if after is None else min(high, after),
    )
    at = bisect_right(starts, address) - 1
    start = starts[at]
    return Object(start, starts[at + 1] - start, program.name_at(start) or f"DAT_{start:08x}")


def _made_after(address: int, far: int, made: Set[int], after: int | None) -> int | None:
    """What begins `after` an address, or an address nearer to it that the code makes: a text
    or a table with no symbol begins there."""
    near = [one for one in made if address < one <= min(after or one, address + far)]
    return min(near, default=after)


def counted_from(
    analysis: Analysis,
    address: int,
    step: int,
    made: Set[int],
    merged: Set[int] = frozenset(),
    by_letter: bool = False,
) -> Object | None:
    """The object that begins right after an address an index is added to, `step` bytes for
    each, where the address is one of it: `a[i - 1]` is read `i` past the byte before `a`.

    Nothing holds that byte, or what does ends there. An array with no more than two items
    left has no use for an index, and one the code makes no address in is not what it is
    after where it makes that of the next. Those the code makes that are `merged` into some
    other number are where it may have counted from. An index that is a character, `by_letter`,
    is counted from the first of its kind.
    """
    if address >> 63:
        return None  # A small number below zero: past what the project can look up.
    size, stop, after = analysis.program.execute(
        "SELECT (SELECT max(size) FROM symbols WHERE address = ?1),"
        " (SELECT max(address + size) FROM symbols WHERE address BETWEEN ?1 - 65536 AND ?1),"
        " (SELECT min(address) FROM symbols WHERE address > ?1 AND size > 0"
        " AND kind != 'function')",
        (address,),
    ).fetchone()
    if address not in made and (stop is None or stop <= address):
        after = _made_after(address, 2 * step, made, after)
    if after is None or (size is not None and size > step):
        return None
    if by_letter and (whole := _from_letter(analysis, address, step, made)) is not None:
        return whole
    gap = after - address
    if gap > NEAR:
        return None
    found = gap <= 2 * step
    if stop is None or stop <= address:
        # Between two objects: the nearer.
        found |= stop is None or gap <= address - stop + 1
    elif not found and after in made:
        found = _is_apart(object_at(analysis, address), address, gap, made)
    whole = object_at(analysis, after) if found else None
    if whole is not None and whole.name == MARK:
        # No code of the program's own counts from the mark: what it counts from lies behind.
        behind = [one for one in merged if whole.stop <= one <= address + NEAR]
        whole = object_at(analysis, min(behind, default=whole.stop))
    return whole


def ended_at(analysis: Analysis, address: int) -> Object | None:
    """The array that ends right at an address where nothing begins that has a name and a size,
    and where nothing is read or written: `stack + 20`, which a stack that grows down starts
    at. One symbol of a number is no array, and what follows it may be anything."""
    program = analysis.program
    segment = program.segment_at(address - 1)
    if segment is None or not segment.writable:
        return None
    (begun,) = program.execute(
        "SELECT max(size) FROM symbols WHERE address = ?", (address,)
    ).fetchone()
    whole = object_at(analysis, address - 1)
    if begun or whole is None or whole.stop != address or whole.size <= WIDEST:
        return None
    uses = [xref.source for xref in program.xrefs_to(address) if xref.kind == "data"]
    is_read = any(not _takes(analysis, source, address) for source in uses)
    return None if is_read or program.name_at(whole.address) is None else whole


def _is_apart(holder: Object | None, address: int, gap: int, made: Set[int]) -> bool:
    """Whether the code names no other address in the object that holds `address`. Where no
    instruction makes that, it is one of those made and a constant: none may be nearer than
    `gap` bytes."""
    far = NOWHERE if address in made else gap
    return holder is None or all(
        abs(address - one) > far
        for one in made
        if one != address and holder.address <= one < holder.stop
    )


def _from_letter(analysis: Analysis, address: int, step: int, made: Set[int]) -> Object | None:
    """The object that begins as far after an address as the first character of a kind says."""
    for first in FIRST:
        begun = address + ord(first) * step
        whole = object_at(analysis, begun) if begun in made else None
        if whole is not None and whole.address == begun:
            return whole
    return None


def _beside(analysis: Analysis, address: int) -> Object | None:
    """The object an address that C source works out lies beside: the nearer of the two around
    it, of those it is no further from than the room the loader leaves around each."""
    if address >> 63:
        return None  # A small number below zero: past what the project can look up.
    rows = analysis.program.execute(
        "SELECT address, size, name FROM symbols WHERE address IN ("
        "(SELECT max(address) FROM symbols WHERE address <= ?),"
        " (SELECT min(address) FROM symbols WHERE address > ?))",
        (address, address),
    )
    far = {Object(*row): max(row[0] - address, address - row[0] - row[1]) for row in rows}
    near = [whole for whole in far if far[whole] <= max(GAP, whole.size)]
    return min(near, key=far.__getitem__, default=None)


def _starts(analysis: Analysis, low: int, high: int) -> list[int]:
    """Where the objects begin among the bytes from `low` to `high`, which no symbol
    describes, and `high` itself."""
    kept = analysis.laid_out.get((low, high))
    if kept is not None:
        return kept
    rows = analysis.program.execute(
        "SELECT DISTINCT target FROM xrefs WHERE target > ? AND target < ? ORDER BY target",
        (low, high),
    )
    paged = str(analysis.program.meta("language")).startswith("AARCH64")
    starts = [low]
    walked = analysis.program.function_at(low) is None and _is_taken(analysis, low)
    for (target,) in rows.fetchall():
        if paged and target & PAGE == 0:
            # It may be the first half of a reference to another address.
            continue
        taken = _is_taken(analysis, target)
        if walked and _ends_the_text(analysis, starts[-1], target):
            continue
        if taken or not walked:
            starts.append(target)
        walked |= taken
    analysis.laid_out[low, high] = [*starts, high]
    return analysis.laid_out[low, high]


def _ends_the_text(analysis: Analysis, start: int, target: int) -> bool:
    """Whether `target` lies in the text that begins at `start`: a linker keeps a text that is
    the end of another there."""
    segment = analysis.program.segment_at(start)
    if segment is None or segment.writable:
        return False
    return 0 not in analysis.program.read(start, target - start)


def _is_taken(analysis: Analysis, target: int) -> bool:
    """Whether some instruction takes the address `target`, and does not only read or write
    what is there."""
    sources = [xref.source for xref in analysis.program.xrefs_to(target) if xref.kind == "data"]
    return any(_takes(analysis, source, target) for source in sources)


def _takes(analysis: Analysis, source: int, target: int) -> bool:
    try:
        ops = analysis.pcode(source)[1]
    except DecodeError:
        return True
    ram = analysis.language.default_space.index
    places = [place for _, output, inputs in ops for place in (*inputs, output) if place]
    return any(space != ram and offset == target for space, offset, _ in places)
