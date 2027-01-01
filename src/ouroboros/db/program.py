"""One analysed program, kept on disk in a `.ouro` SQLite file.

Nothing but the row being worked on is held in memory. Queries that can
return many rows are generators that fetch a hundred at a time.
"""

from __future__ import annotations

import hashlib
import sqlite3
import zlib
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from ouroboros._ouro import Pointers
from ouroboros.core.bits import as_signed
from ouroboros.core.events import FUNCTION_CREATED, SYMBOL_RENAMED, EventBus
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.text import as_name, one_line
from ouroboros.db.schema import migrate

FETCH = 100
# How far back `read` looks for a patch that reaches what is read: no loader
# writes a longer one.
LONGEST_PATCH = 16
# The `source` of a symbol for what a library has, and the program only names or holds a
# copy of.
LIBRARY = "library"
# SQLite's integers hold no higher address, so nothing of a program is above it.
HIGHEST = (1 << 63) - 1


@dataclass(slots=True, frozen=True)
class Segment:
    id: int
    name: str
    start: int
    size: int
    file_offset: int
    file_size: int
    readable: bool
    writable: bool
    executable: bool
    # Whether the bytes it was loaded with are held in the project file, not read from the
    # binary: a block a script made.
    held: bool = False

    @property
    def stop(self) -> int:
        return self.start + self.size


@dataclass(slots=True, frozen=True)
class Symbol:
    address: int
    name: str
    kind: str
    size: int
    source: str


@dataclass(slots=True, frozen=True)
class InstructionRow:
    address: int
    length: int
    text: str
    flow: str
    fallthrough: bool


@dataclass(slots=True, frozen=True)
class Function:
    entry: int
    name: str
    noreturn: bool
    thunk: str | None
    convention: str | None
    signature: str | None
    # Where the name came from, the last number a label had when the function was made,
    # and the number of the function's own symbol.
    source: str | None = None
    made_after: int = 0
    symbol: int = 0


@dataclass(slots=True, frozen=True)
class Trampoline:
    entry: int
    kind: str
    target: int | None
    final: int | None
    register: str
    chain: str


@dataclass(slots=True, frozen=True)
class Xref:
    source: int
    target: int
    kind: str


@dataclass(slots=True, frozen=True)
class Bookmark:
    id: int
    address: int
    type: str
    category: str
    comment: str


# What else is kept of a function, by the column that names it: removing a
# function takes these with it.
_OF_A_FUNCTION = (
    ("blocks", "function"),
    ("decompiled", "function"),
    ("decompile_queue", "function"),
    ("decompile_state", "function"),
    ("suggestions", "function"),
    ("findings", "function"),
    ("roots", "function"),
    ("accesses", "function"),
    ("sketches", "function"),
    ("trampolines", "entry"),
)


class ProgramDB:
    """A `.ouro` file and the binary it describes."""

    def __init__(self, path: Path | str, binary: Path | str | None = None) -> None:
        self.path = Path(path)
        self.events = EventBus()
        self._db = sqlite3.connect(self.path)
        self.closed = False
        # Whether a transaction of Ghidra's is open (`hold`).
        self.held = False
        try:
            if self._db.execute("PRAGMA user_version").fetchone()[0] == 0:
                self._db.execute("PRAGMA page_size = 1024")
            empty = self._db.execute("PRAGMA page_count").fetchone()[0] == 0
            # Said before the log is turned on, so that making a new file waits
            # for the disk one time less.
            self._db.execute("PRAGMA synchronous = NORMAL")
            self._db.execute("PRAGMA journal_mode = WAL")
            # The log is folded into the file every 8 MiB of it, not every 1 MiB: a commit
            # is as safe as it was, and far fewer of them wait for the disk.
            self._db.execute("PRAGMA wal_autocheckpoint = 8192")
            if empty:
                # The file itself has waited for the disk by now. Its log has not been
                # begun, and SQLite makes a log's first lines wait only so that lines of
                # an earlier round of the same log are not taken for part of the new one.
                # The log of an empty file has no earlier round, and until a log is first
                # folded into its file nothing in it has waited for the disk anyway.
                self._db.execute("PRAGMA synchronous = OFF")
            migrate(self._db)
            self._db.execute("PRAGMA synchronous = NORMAL")
            if binary is not None:
                self.set_meta("binary", str(Path(binary).resolve()))
            self._buffer: BinaryBuffer | None = None
            self._segments: list[Segment] | None = None
            # The segment, or the gap between two, that `segment_at` found last, with the
            # list it was found in: reads come in runs, most of them in one place.
            self._near: tuple[list[Segment] | None, int, int, Segment | None] = (None, 0, 0, None)
            # Where each patch begins, lowest first, read when first needed: almost no
            # read has a patch near it, and this says so without asking the file.
            self._patch_starts: list[int] | None = None
            self._has_recovered: bool | None = None
            # The addresses the data may hold, found when first asked for, with what
            # `memory_changes` was then.
            self._pointers: tuple[int, Pointers] | None = None
            # How often what `read` gives may have changed since the file was opened:
            # a segment, a patch or recovered code added, or work rolled back.
            self.memory_changes = 0
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._buffer is not None:
            self._buffer.close()
            self._buffer = None
        # A transaction of Ghidra's still open when the program closes is taken back.
        if self.held:
            self.let_go(keep=False)
        self._db.commit()
        self._db.close()
        self.closed = True

    def commit(self) -> None:
        """Keep what was written since the last commit; within a transaction of Ghidra's
        (`hold`), mark it, to be kept or taken back with the rest of the transaction."""
        if self.held:
            self._db.execute("RELEASE unit")
            self._db.execute("SAVEPOINT unit")
        else:
            self._db.commit()

    def rollback(self) -> None:
        """Undo everything since the last commit."""
        if self.held:
            self._db.execute("ROLLBACK TO unit")
        else:
            self._db.rollback()
        self._forget()

    def _forget(self) -> None:
        # What was read of the tables may be gone with what was taken back.
        self._segments = None
        self._patch_starts = None
        self._has_recovered = None
        self.memory_changes += 1

    def hold(self) -> None:
        """Begin a transaction of Ghidra's: what is written until `let_go` is kept or taken
        back as one, while `commit` and `rollback` still mark and take back the work in it."""
        self._db.commit()
        self._db.execute("SAVEPOINT held")
        self._db.execute("SAVEPOINT unit")
        self.held = True

    def let_go(self, keep: bool) -> None:
        """End the transaction `hold` began, keeping what was written in it or taking all
        of it back."""
        if not keep:
            self._db.execute("ROLLBACK TO held")
            self._forget()
        # Ending the outer mark ends the inner one with it, and keeps what is left.
        self._db.execute("RELEASE held")
        self.held = False

    def changes(self) -> int:
        """How many rows were written since the file was opened, kept or not."""
        return self._db.total_changes

    def backup(self, path: Path) -> None:
        """Keep what was written, then copy the file as it now stands to `path`."""
        assert not self.held, "a transaction of Ghidra's is open"
        self._db.commit()
        with closing(sqlite3.connect(path)) as target:
            self._db.backup(target)

    def execute(self, sql: str, parameters: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        """Run any statement. Analyzers use this for queries of their own."""
        return self._db.execute(sql, parameters)

    def _rows(self, sql: str, parameters: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
        cursor = self._db.execute(sql, parameters)
        while rows := cursor.fetchmany(FETCH):
            yield from rows

    # Facts about the whole program

    def meta(self, key: str, default: Any = None) -> Any:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return default if row is None else row[0]

    def set_meta(self, key: str, value: Any) -> None:
        self._db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    @property
    def binary_path(self) -> Path:
        """Where the binary is. A path kept relative is from the project file's folder,
        so that the two can be moved together."""
        return self.path.parent / self.meta("binary")

    @property
    def binary_size(self) -> int:
        """How many bytes the binary has, or 0 where there is none."""
        return self.binary_path.stat().st_size if self.meta("binary") else 0

    @property
    def buffer(self) -> BinaryBuffer:
        """The binary itself, opened on first use."""
        if self._buffer is None:
            self._buffer = BinaryBuffer(self.binary_path).__enter__()
        return self._buffer

    # Memory

    def add_segment(
        self,
        name: str,
        start: int,
        size: int,
        file_offset: int,
        file_size: int,
        *,
        readable: bool = True,
        writable: bool = False,
        executable: bool = False,
        data: bytes | None = None,
    ) -> None:
        """Map memory at `start`. With `data`, its first bytes are those, held in the project
        file, and `file_offset` and `file_size` are not used."""
        if data is not None:
            file_offset, file_size = 0, len(data)
        elif file_size:
            file_size = self.buffer.held(file_offset, min(file_size, size))
        added = self._db.execute(
            "INSERT INTO segments (name, start, size, file_offset, file_size, readable,"
            " writable, executable) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                as_name(name),
                start,
                size,
                file_offset,
                min(file_size, size),
                readable,
                writable,
                executable,
            ),
        )
        if data is not None:
            self._db.execute("INSERT INTO block_bytes VALUES (?, ?)", (added.lastrowid, data))
        self._segments = None
        self.memory_changes += 1

    def segments(self) -> list[Segment]:
        """Every segment, lowest address first. Programs have few, so they are kept."""
        if self._segments is None:
            rows = self._db.execute(
                "SELECT segments.*, block_bytes.segment IS NOT NULL FROM segments"
                " LEFT JOIN block_bytes ON block_bytes.segment = segments.id ORDER BY start"
            )
            self._segments = [Segment(*row[:6], *map(bool, row[6:])) for row in rows]
        return self._segments

    def segment_at(self, address: int) -> Segment | None:
        segments = self.segments()
        near = self._near
        if near[0] is segments and near[1] <= address < near[2]:
            return near[3]
        at = bisect_right(segments, address, key=lambda segment: segment.start)
        following = segments[at].start if at < len(segments) else 1 << 64
        if at and address < segments[at - 1].stop:
            found = segments[at - 1]
            self._near = (segments, found.start, min(found.stop, following), found)
            return found
        self._near = (segments, segments[at - 1].stop if at else 0, following, None)
        return None

    def remove_segment(self, segment: Segment) -> None:
        """Unmap a segment, with the patches and recovered code that lie in it."""
        span = (segment.start, segment.stop - 1)
        self._db.execute("DELETE FROM patches WHERE address BETWEEN ? AND ?", span)
        self._db.execute("DELETE FROM recovered WHERE address BETWEEN ? AND ?", span)
        self._db.execute("DELETE FROM block_bytes WHERE segment = ?", (segment.id,))
        self._db.execute("DELETE FROM segments WHERE id = ?", (segment.id,))
        self._segments = None
        self._patch_starts = None
        self._has_recovered = None
        self.memory_changes += 1

    def loaded(self, segment: Segment, within: int, size: int) -> bytes:
        """`size` bytes of what a segment was loaded with, from `within` bytes into it; all
        of them must be below its `file_size`."""
        if segment.held:
            row = self._db.execute(
                "SELECT substr(data, ?, ?) FROM block_bytes WHERE segment = ?",
                (within + 1, size, segment.id),
            ).fetchone()
            return bytes(row[0])
        return self.buffer.read(segment.file_offset + within, size)

    def add_patch(self, address: int, data: bytes) -> None:
        self._db.execute("INSERT OR REPLACE INTO patches VALUES (?, ?)", (address, data))
        starts = self._patch_starts
        if starts is not None:
            at = bisect_left(starts, address)
            if starts[at : at + 1] != [address]:
                starts.insert(at, address)
        self.memory_changes += 1

    def write(self, address: int, data: bytes) -> None:
        """Change what memory holds at `address`, as the program's model sees it: later
        reads give `data` there. The file itself is never changed.

        Patches that reach what is written, and those that reach them, are taken into
        the write, so no older patch lies over the newer bytes, none begins where a new
        one does, and none is longer than `read` looks back for.
        """
        if not data:
            return
        stop = address + len(data)
        segment = self.segment_at(address)
        if segment is None or stop > segment.stop:
            raise ValueError(f"no memory holds {len(data)} bytes at {address:#x}")
        low, high, reached = address, stop, []
        while True:
            reached = self._db.execute(
                "SELECT address, length(data) FROM patches WHERE address > ? AND address < ?",
                (low - LONGEST_PATCH, high),
            ).fetchall()
            wider = min([low, *(at for at, _ in reached)])
            higher = max([high, *(at + size for at, size in reached)])
            if (wider, higher) == (low, high):
                break
            low, high = wider, higher
        image = bytearray(self.read(low, high - low))
        image[address - low : stop - low] = data
        self._db.executemany("DELETE FROM patches WHERE address = ?", [(at,) for at, _ in reached])
        for at in range(low, high, LONGEST_PATCH):
            piece = bytes(image[at - low : at - low + LONGEST_PATCH])
            self._db.execute("INSERT INTO patches VALUES (?, ?)", (at, piece))
        self._patch_starts = None
        self.memory_changes += 1

    def add_recovered(self, address: int, data: bytes, source: int, writer: int) -> None:
        """Bytes the program unpacked into itself at run time, read back as code."""
        self._db.execute(
            "INSERT OR REPLACE INTO recovered VALUES (?, ?, ?, ?)", (address, data, source, writer)
        )
        self._has_recovered = True
        self.memory_changes += 1

    def recovered(self) -> Iterator[tuple[int, bytes, int, int]]:
        yield from self._rows(
            "SELECT address, data, source, writer FROM recovered ORDER BY address"
        )  # type: ignore[misc]

    def is_recovered(self, address: int) -> bool:
        """Whether code the program unpacked at run time was stored over `address`."""
        return (
            self._db.execute(
                "SELECT 1 FROM recovered WHERE address <= ? AND address + length(data) > ?",
                (address, address),
            ).fetchone()
            is not None
        )

    def has_bytes(self, address: int) -> bool:
        """Whether anything was put at `address`: by the file, or later."""
        segment = self.segment_at(address)
        if segment is not None and address < segment.start + segment.file_size:
            return True
        starts = self._starts_of_patches()
        first = bisect_right(starts, address - LONGEST_PATCH)
        return (first < len(starts) and starts[first] <= address) or self.is_recovered(address)

    def _starts_of_patches(self) -> list[int]:
        if self._patch_starts is None:
            rows = self._db.execute("SELECT address FROM patches ORDER BY address")
            self._patch_starts = [at for (at,) in rows]
        return self._patch_starts

    def read(self, address: int, size: int) -> bytes:
        """Up to `size` bytes of memory at `address`; shorter at the end of a segment."""
        segment = self.segment_at(address)
        if segment is None:
            return b""
        size = min(size, segment.stop - address)
        within = address - segment.start
        data = b""
        if within < segment.file_size:
            data = self.loaded(segment, within, min(size, segment.file_size - within))
        data += bytes(size - len(data))
        if self._has_recovered is None:
            self._has_recovered = (
                self._db.execute("SELECT 1 FROM recovered LIMIT 1").fetchone() is not None
            )
        for at, blob in (
            self._db.execute(
                "SELECT address, data FROM recovered"
                " WHERE address < ? AND address + length(data) > ?",
                (address + size, address),
            ).fetchall()
            if self._has_recovered
            else ()
        ):
            image = bytearray(data)
            start = at - address
            piece = blob[max(0, -start) : size - start]
            image[max(0, start) : max(0, start) + len(piece)] = piece
            data = bytes(image)
        # No patch is longer than a pointer, so look that far back.
        starts = self._starts_of_patches()
        first = bisect_right(starts, address - LONGEST_PATCH)
        if first < len(starts) and starts[first] < address + size:
            patches = self._db.execute(
                "SELECT address, data FROM patches WHERE address > ? AND address < ?",
                (address - LONGEST_PATCH, address + size),
            ).fetchall()
            if patches:
                image = bytearray(data)
                for at, patch in patches:
                    start = at - address
                    piece = patch[max(0, -start) : size - start]
                    image[max(0, start) : max(0, start) + len(piece)] = piece
                data = bytes(image)
        return data

    def filled(self, address: int, size: int) -> int:
        """How many of the `size` bytes from `address` on may hold something: zeros follow
        those, and no import. To read a large object no further takes far less memory."""
        segment, stop = self.segment_at(address), address + size
        ends = [address] if segment is None else [address, segment.start + segment.file_size]
        for ending, table, at in (
            ("address + length(data)", "patches", "address"),
            ("address + length(data)", "recovered", "address"),
            ("slot + 1", "imports", "slot"),
        ):
            query = f"SELECT max({ending}) FROM {table} WHERE {at} < ?"
            ends.append(self._db.execute(query, (stop,)).fetchone()[0] or 0)
        return min(max(ends), stop) - address

    def read_run(self, start: int, stop: int, more: int) -> bytes | None:
        """The bytes from `start` to `more` past `stop`, where they stand for every read there.

        `read(address, more)` for an address from `start` up to `stop` is then a piece of
        them: what begins `address - start` bytes in, `more` bytes of it at most. None
        where that does not hold: the addresses are not all in one segment, or a patch
        there is longer than `read` looks back for.
        """
        segment = self.segment_at(start)
        if segment is None or stop <= start or self.segment_at(stop - 1) is not segment:
            return None
        data = self.read(start, stop - start + more)
        long = "SELECT 1 FROM patches WHERE address > ? AND address < ? AND length(data) > ?"
        within = (start - LONGEST_PATCH, start + len(data), LONGEST_PATCH)
        if self._starts_of_patches() and self._db.execute(long, within).fetchone() is not None:
            return None
        return data

    def read_int(self, address: int, size: int, *, bigendian: bool = False) -> int | None:
        data = self.read(address, size)
        if len(data) < size:
            return None
        return int.from_bytes(data, "big" if bigendian else "little")

    # Symbols, imports and entry points

    def add_symbol(
        self, address: int, name: str, kind: str, size: int = 0, source: str = "loader"
    ) -> None:
        self._db.execute(
            "INSERT INTO symbols (address, name, kind, size, source) VALUES (?, ?, ?, ?, ?)",
            (address, as_name(name), kind, size, source),
        )

    def symbols_at(self, address: int) -> list[Symbol]:
        rows = self._db.execute(
            "SELECT address, name, kind, size, source FROM symbols WHERE address = ? ORDER BY id",
            (address,),
        )
        return [Symbol(*row) for row in rows]

    def symbol_before(self, address: int) -> Symbol | None:
        """The symbol at `address`, or the nearest one below it."""
        row = self._db.execute(
            "SELECT address, name, kind, size, source FROM symbols WHERE address <= ? "
            "ORDER BY address DESC, id LIMIT 1",
            (address,),
        ).fetchone()
        return None if row is None else Symbol(*row)

    def function_containing(self, address: int) -> Function | None:
        """The function one of whose blocks holds `address`."""
        row = self._db.execute(
            "SELECT function FROM blocks WHERE start <= ? AND stop > ? ORDER BY start DESC LIMIT 1",
            (address, address),
        ).fetchone()
        return None if row is None else self.function_at(row[0])

    def spans(self, entry: int) -> list[tuple[int, int]]:
        """The blocks of the function at `entry`, lowest first: where each starts and stops."""
        return self._db.execute(
            "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
        ).fetchall()

    def describe(self, address: int) -> list[str]:
        """What is known about an address, one fact a line."""
        segment = self.segment_at(address)
        if segment is None:
            return [f"{address:#x} is in no segment of the program"]
        rights = "".join(
            letter if allowed else "-"
            for letter, allowed in zip(
                "rwx", (segment.readable, segment.writable, segment.executable), strict=True
            )
        )
        lines = [f"segment {segment.name} {rights}, {address - segment.start:#x} from its start"]
        symbol = self.symbol_before(address)
        if symbol is not None and self.segment_at(symbol.address) == segment:
            distance = address - symbol.address
            lines.append(f"symbol {symbol.name}" + (f" + {distance:#x}" if distance else ""))
        function = self.function_containing(address)
        if function is not None:
            lines.append(f"function {function.name}, {address - function.entry:#x} from its entry")
        text = self.string_at(address)
        if text is not None:
            lines.append(f"string {text!r}")
        row = self._db.execute(
            "SELECT text FROM instructions WHERE address = ?", (address,)
        ).fetchone()
        if row is not None:
            lines.append(f"instruction {row[0]}")
        lines += [
            f"finding {kind}: {detail}" for at, kind, detail in self.findings() if at == address
        ]
        return lines

    def symbol_named(self, name: str) -> Symbol | None:
        row = self._db.execute(
            "SELECT address, name, kind, size, source FROM symbols WHERE name = ? ORDER BY id",
            (name,),
        ).fetchone()
        return None if row is None else Symbol(*row)

    def symbols(self, kind: str | None = None) -> Iterator[Symbol]:
        sql = "SELECT address, name, kind, size, source FROM symbols"
        if kind is None:
            rows = self._rows(f"{sql} ORDER BY address, id")
        else:
            rows = self._rows(f"{sql} WHERE kind = ? ORDER BY address, id", (kind,))
        for row in rows:
            yield Symbol(*row)

    def name_at(self, address: int) -> str | None:
        """The best name for `address`: a function's, else its primary symbol's."""
        row = self._db.execute("SELECT name FROM functions WHERE entry = ?", (address,)).fetchone()
        if row is None:
            row = self.label_at(address)
        # A marker the assembler left says what kind of bytes follow, and names nothing.
        return None if row is None or row[0].startswith("$") else row[0]

    def label_at(self, address: int) -> tuple[str, str] | None:
        """The name of the primary label at `address`, and where it came from."""
        return self._db.execute(
            "SELECT name, source FROM symbols WHERE address = ?"
            # A name that starts with `$` is a marker the assembler left.
            " ORDER BY is_primary DESC, name LIKE '$%', id LIMIT 1",
            (address,),
        ).fetchone()

    def gives_pair(self, entry: int) -> bool:
        """Whether a caller was seen to read both registers of what the function at `entry`
        gives."""
        return bool(self.meta(f"pair.{entry:x}"))

    def result_read(self, entry: int) -> bool:
        """Whether a caller was seen to read the result of the function at `entry`, which
        by itself seemed to give none."""
        return bool(self.meta(f"read.{entry:x}"))

    def add_inlined(self, caller: int, callee: int) -> None:
        """Note that the function at `caller` has the work of the one at `callee` written out
        in it, so that its C calls a function its code may not refer to."""
        self.set_meta(f"inlined.{caller:x}.{callee:x}", 1)

    def inlined(self, caller: int | None = None, callee: int | None = None) -> list[int]:
        """The functions found written out in the one at `caller`, or those the one at
        `callee` was found written out in."""
        ends = [f"{end:x}" if end is not None else "*" for end in (caller, callee)]
        rows = self._db.execute(
            "SELECT key FROM meta WHERE key GLOB ? ORDER BY key", (f"inlined.{'.'.join(ends)}",)
        )
        return [int(key.split(".")[2 if callee is None else 1], 16) for (key,) in rows]

    def data_may_hold(self, address: int) -> bool:
        """Whether some data may be a pointer to an address in memory that is only read."""
        if self._pointers is None or self._pointers[0] != self.memory_changes:
            segments = self.segments()
            data = [self.read(s.start, s.file_size) for s in segments if not s.executable]
            kept = [segment for segment in segments if not segment.writable]
            start = min((segment.start for segment in kept), default=0)
            stop = max((segment.stop for segment in kept), default=0)
            self._pointers = self.memory_changes, Pointers(data, start, stop)
        return self._pointers[1].hold(address)

    def is_patched(self, address: int) -> bool:
        """Whether loading the program changed what is at `address`: an address, as a rule,
        that depends on where the program was put."""
        row = self._db.execute("SELECT 1 FROM patches WHERE address = ?", (address,)).fetchone()
        return row is not None

    def add_import(self, slot: int, name: str, library: str = "") -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO imports VALUES (?, ?, ?)", (slot, as_name(name), library)
        )

    def import_at(self, slot: int) -> str | None:
        row = self._db.execute("SELECT name FROM imports WHERE slot = ?", (slot,)).fetchone()
        return None if row is None else row[0]

    def imports(self) -> Iterator[tuple[int, str, str]]:
        yield from self._rows("SELECT slot, name, library FROM imports ORDER BY slot")  # type: ignore[misc]

    def import_from(self, name: str, library: str) -> None:
        """The library that gives every import of that name."""
        self._db.execute("UPDATE imports SET library = ? WHERE name = ?", (library, name))

    def add_library(self, name: str) -> None:
        """A library the program names, after those it named before; again, nothing. The name
        is kept as the program has it: whether it is looked for depends on its signs."""
        self._db.execute("INSERT OR IGNORE INTO libraries (name) VALUES (?)", (name,))

    def libraries(self) -> list[tuple[str, str | None]]:
        """Each library the program names, in its order, and the project path of the
        program it is linked to, if it is."""
        return self._db.execute("SELECT name, path FROM libraries ORDER BY position").fetchall()

    def link_library(self, name: str, path: str) -> None:
        self._db.execute("UPDATE libraries SET path = ? WHERE name = ?", (path, name))

    def add_export(self, address: int, name: str) -> None:
        """A name another program may link to, at its address."""
        self._db.execute("INSERT OR IGNORE INTO exports VALUES (?, ?)", (as_name(name), address))

    def exports(self) -> Iterator[tuple[int, str]]:
        yield from self._rows("SELECT address, name FROM exports ORDER BY address, name")  # type: ignore[misc]

    def add_entry(self, address: int, name: str) -> None:
        self._db.execute("INSERT OR IGNORE INTO entries VALUES (?, ?)", (address, as_name(name)))

    def entries(self) -> Iterator[tuple[int, str]]:
        yield from self._rows("SELECT address, name FROM entries ORDER BY address")  # type: ignore[misc]

    # Code

    def add_instruction(
        self, address: int, length: int, text: str, flow: str, fallthrough: bool
    ) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO instructions VALUES (?, ?, ?, ?, ?)",
            (address, length, text, flow, fallthrough),
        )

    def instruction_at(self, address: int) -> InstructionRow | None:
        row = self._db.execute(
            "SELECT * FROM instructions WHERE address = ?", (address,)
        ).fetchone()
        return None if row is None else InstructionRow(*row[:4], bool(row[4]))

    def instruction_containing(self, address: int) -> InstructionRow | None:
        """The instruction whose bytes include `address`."""
        row = self._db.execute(
            "SELECT * FROM instructions WHERE address <= ? ORDER BY address DESC LIMIT 1",
            (address,),
        ).fetchone()
        if row is None or row[0] + row[1] <= address:
            return None
        return InstructionRow(*row[:4], bool(row[4]))

    def instructions(
        self, start: int = 0, stop: int | None = None, forward: bool = True
    ) -> Iterator[InstructionRow]:
        """The instructions from `start` on, or up to `stop`, lowest first or highest first."""
        sql = "SELECT * FROM instructions WHERE address >= ?"
        order = "address" if forward else "address DESC"
        if stop is None:
            rows = self._rows(f"{sql} ORDER BY {order}", (start,))
        else:
            rows = self._rows(f"{sql} AND address < ? ORDER BY {order}", (start, stop))
        for row in rows:
            yield InstructionRow(*row[:4], bool(row[4]))

    def add_function(self, entry: int, name: str | None = None, source: str | None = None) -> bool:
        """Record a function at `entry`, named `name` from `source`, as `symbols.source`
        keeps one. With no name it is named as the primary label of its place and from where
        that came, or else by the name Ghidra makes, from `DEFAULT`; with no source, from
        where a label of its name there came, or else the analysis. False when it was
        already known."""
        if self._db.execute("SELECT 1 FROM functions WHERE entry = ?", (entry,)).fetchone():
            return False
        name = name and as_name(name)
        if name is None:
            name, source = self.label_at(entry) or (f"FUN_{entry:08x}", "DEFAULT")
        elif source is None:
            row = self._db.execute(
                "SELECT source FROM symbols WHERE address = ? AND name = ? ORDER BY id",
                (entry, name),
            ).fetchone()
            source = "ANALYSIS" if row is None else row[0]
        self._db.execute("UPDATE function_symbols SET last = last + 1")
        self._db.execute(
            "INSERT INTO functions (entry, name, source, made_after, symbol) VALUES (?, ?, ?,"
            " coalesce((SELECT seq FROM sqlite_sequence WHERE name = 'symbols'), 0),"
            " (SELECT last FROM function_symbols))",
            (entry, name, source),
        )
        self.events.publish(FUNCTION_CREATED, entry, name)
        return True

    def block_starting(self, address: int) -> bool:
        """Whether a basic block starts at `address`."""
        row = self._db.execute("SELECT 1 FROM blocks WHERE start = ?", (address,)).fetchone()
        return row is not None

    def function_at(self, entry: int) -> Function | None:
        if entry > HIGHEST:
            return None
        row = self._db.execute("SELECT * FROM functions WHERE entry = ?", (entry,)).fetchone()
        return None if row is None else Function(row[0], row[1], bool(row[2]), *row[3:])

    def trampoline_at(self, entry: int) -> Trampoline | None:
        """What is known of the function at `entry` if it only passes control on."""
        if entry > HIGHEST:
            return None
        row = self._db.execute("SELECT * FROM trampolines WHERE entry = ?", (entry,)).fetchone()
        return None if row is None else Trampoline(*row)

    def call_target(self, address: int) -> int:
        """Where a call of `address` really goes: past any trampolines, to the function."""
        hop = self.trampoline_at(address)
        return address if hop is None or hop.final is None else hop.final

    def function_named(self, name: str) -> Function | None:
        row = self._db.execute("SELECT * FROM functions WHERE name = ?", (name,)).fetchone()
        return None if row is None else Function(row[0], row[1], bool(row[2]), *row[3:])

    def functions(self) -> Iterator[Function]:
        for row in self._rows("SELECT * FROM functions ORDER BY entry"):
            yield Function(row[0], row[1], bool(row[2]), *row[3:])

    def functions_digest(self) -> bytes:
        """A digest of every function's entry, name, and whether it is a thunk or does not
        come back: what a function made, taken away or renamed changes."""
        # ponytail: the whole table is read for each digest, 2.4 ms at 10,000 functions; a
        # count of changes kept by the writers of the table if that ever shows.
        text = self._db.execute(
            "SELECT group_concat(entry || ' ' || name || ' ' || ifnull(thunk, '') || ' '"
            " || noreturn, char(10) ORDER BY entry) FROM functions"
        ).fetchone()[0]
        return hashlib.sha256((text or "").encode()).digest()

    def remove_function(self, entry: int) -> bool:
        """Forget the function at `entry` and what was kept of it; its instructions stay.
        False when there was none."""
        if self.function_at(entry) is None:
            return False
        for table, column in _OF_A_FUNCTION:
            self._db.execute(f"DELETE FROM {table} WHERE {column} = ?", (entry,))
        self._db.execute("DELETE FROM functions WHERE entry = ?", (entry,))
        return True

    def rename_function(self, entry: int, name: str, source: str | None = None) -> None:
        """Rename a function, with where the name came from if a script said."""
        self._db.execute(
            "UPDATE functions SET name = ?, source = ? WHERE entry = ?", (name, source, entry)
        )
        self.events.publish(SYMBOL_RENAMED, entry, name)

    def set_function(self, entry: int, **fields: Any) -> None:
        """Set columns of a function: noreturn, thunk, convention or signature."""
        allowed = {"noreturn", "thunk", "convention", "signature"}
        if not fields.keys() <= allowed:
            raise KeyError(sorted(fields.keys() - allowed))
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self._db.execute(
            f"UPDATE functions SET {assignments} WHERE entry = ?", (*fields.values(), entry)
        )

    def add_xref(self, source: int, target: int, kind: str) -> None:
        """Note what an instruction leads to, but where nothing of a program can be: what is no
        code can read like a call of any address."""
        if target <= HIGHEST:
            self._db.execute("INSERT OR IGNORE INTO xrefs VALUES (?, ?, ?)", (source, target, kind))

    def xrefs_to(self, target: int) -> Iterator[Xref]:
        for row in self._rows("SELECT * FROM xrefs WHERE target = ? ORDER BY source", (target,)):
            yield Xref(*row)

    def xrefs_within(self, start: int, stop: int) -> Iterator[Xref]:
        """The references made from the addresses `start` up to `stop`."""
        for row in self._rows(
            "SELECT source, target, kind FROM xrefs WHERE source >= ? AND source < ?"
            " ORDER BY source, target, kind",
            (start, stop),
        ):
            yield Xref(*row)

    def xrefs_from(self, source: int) -> Iterator[Xref]:
        for row in self._rows("SELECT * FROM xrefs WHERE source = ? ORDER BY target", (source,)):
            yield Xref(*row)

    # Notes and results

    def set_comment(self, address: int, text: str, kind: str = "eol") -> None:
        self._db.execute("INSERT OR REPLACE INTO comments VALUES (?, ?, ?)", (address, kind, text))

    def comment_at(self, address: int, kind: str = "eol") -> str | None:
        row = self._db.execute(
            "SELECT text FROM comments WHERE address = ? AND kind = ?", (address, kind)
        ).fetchone()
        return None if row is None else row[0]

    # Threads and processes

    def add_bookmark(self, address: int, kind: str, category: str, comment: str) -> Bookmark:
        cursor = self._db.execute(
            "INSERT INTO bookmarks (address, type, category, comment) VALUES (?, ?, ?, ?)",
            (address, kind, category, comment),
        )
        assert cursor.lastrowid is not None
        return Bookmark(cursor.lastrowid, address, kind, category, comment)

    def bookmarks(self, address: int | None = None) -> list[Bookmark]:
        """The bookmarks at `address`, or every one, in the order they were made."""
        if address is None:
            rows = self._db.execute("SELECT * FROM bookmarks ORDER BY id")
        else:
            rows = self._db.execute(
                "SELECT * FROM bookmarks WHERE address = ? ORDER BY id", (address,)
            )
        return [Bookmark(*row) for row in rows]

    def remove_bookmark(self, ident: int) -> None:
        self._db.execute("DELETE FROM bookmarks WHERE id = ?", (ident,))

    def add_thread_local(self, offset: int, name: str, size: int) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO thread_locals VALUES (?, ?, ?)", (offset, as_name(name), size)
        )

    def thread_local_at(self, offset: int) -> tuple[str, int] | None:
        """The name and size of the thread-local variable at an offset of the thread's copy."""
        row = self._db.execute(
            "SELECT name, size FROM thread_locals WHERE offset = ?", (offset,)
        ).fetchone()
        return None if row is None else (row[0], row[1])

    # Findings

    def add_finding(
        self, address: int, kind: str, detail: str, function: int | None = None
    ) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO findings VALUES (?, ?, ?, ?)",
            (address, kind, one_line(detail), function),
        )

    def clear_findings(self, function: int) -> None:
        """Forget what decompiling `function` found.

        What a loader found in it (the `concurrency` kind) is not decompiling's to forget.
        """
        self._db.execute(
            "DELETE FROM findings WHERE function = ? AND kind != 'concurrency'", (function,)
        )

    def findings(self) -> Iterator[tuple[int, str, str]]:
        """Every finding as address, kind and detail, in address order."""
        yield from self._rows("SELECT address, kind, detail FROM findings ORDER BY 1, 2, 3")

    def set_service(self, address: int, number: int) -> None:
        # A 64-bit number with its top bit set (a macOS Mach trap on AArch64) is kept as
        # the negative number it is, since the file's integers are signed.
        kept = as_signed(number, 64)
        self._db.execute("INSERT OR REPLACE INTO services VALUES (?, ?)", (address, kept))

    def service_at(self, address: int) -> int | None:
        """The kernel service number the system call at `address` asks for, when known."""
        row = self._db.execute(
            "SELECT number FROM services WHERE address = ?", (address,)
        ).fetchone()
        return None if row is None else row[0] % (1 << 64)

    def add_string(self, address: int, length: int, value: str, type: str = "string") -> None:
        """A string, by Ghidra's name of its type (`flat.STRING_TYPES`)."""
        self._db.execute(
            "INSERT OR REPLACE INTO strings (address, length, value, type) VALUES (?, ?, ?, ?)",
            (address, length, value, type),
        )

    def string_at(self, address: int) -> str | None:
        row = self._db.execute("SELECT value FROM strings WHERE address = ?", (address,)).fetchone()
        return None if row is None else row[0]

    def strings(self) -> Iterator[tuple[int, int, str]]:
        yield from self._rows("SELECT address, length, value FROM strings ORDER BY address")  # type: ignore[misc]

    def store_output(self, function: int, emitter: str, text: str) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO decompiled VALUES (?, ?, ?)",
            (function, emitter, zlib.compress(text.encode(), 9)),
        )

    def output(self, function: int, emitter: str) -> str | None:
        row = self._db.execute(
            "SELECT text FROM decompiled WHERE function = ? AND emitter = ?", (function, emitter)
        ).fetchone()
        return None if row is None else zlib.decompress(row[0]).decode()
