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


def counted_from(analysis: Analysis, address: int, step: int, made: Set[int]) -> Object | None:
    """The object that begins right after an address an index is added to, `step` bytes for
    each, where the address is one of it: `a[i - 1]` is read `i` past the byte before `a`.

    Nothing holds that byte, or what does ends there. An array with no more than two items
    left has no use for an index, and one the code makes no address in is not what it is
    after where it makes that of the next.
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
    if after is None or after - address > NEAR or (size is not None and size > step):
        return None
    found = after - address <= 2 * step
    if stop is None or stop <= address:
        # Between two objects: the nearer.
        found |= stop is None or after - address <= address - stop + 1
    elif not found and after in made:
        holder = object_at(analysis, address)
        found = holder is None or not any(
            holder.address <= one < holder.stop for one in made if one != address
        )
    whole = object_at(analysis, after) if found else None
    # No code of the program's own counts from the mark: what it counts from lies behind.
    return object_at(analysis, whole.stop) if whole and whole.name == MARK else whole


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
        if taken or not walked:
            starts.append(target)
        walked |= taken
    analysis.laid_out[low, high] = [*starts, high]
    return analysis.laid_out[low, high]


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
