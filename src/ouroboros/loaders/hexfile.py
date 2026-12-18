"""Loads firmware written as text: Intel HEX and Motorola S-record files.

Each line of such a file is a record: an address, some bytes and a checksum.
The records give the memory image; like a raw file, nothing says what
processor it is for, so the `language` option must.

The bytes are not in the file as bytes, so they are stored in the project as
patches over zero-filled segments.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError

# A read looks this far back for patches, so no patch may be longer.
PATCH = 16
_CHUNK = 1 << 16

# One record: (address, data) for bytes, or (address, None) for the entry point.
Record = tuple[int, bytes | None]


def lines(buf: BinaryBuffer) -> Iterator[tuple[int, bytes]]:
    """Each non-empty line of the file with its number, read a piece at a time."""
    number, left = 0, b""
    for offset in range(0, len(buf), _CHUNK):
        *whole, left = (left + buf.read(offset, _CHUNK)).split(b"\n")
        for line in whole:
            number += 1
            if line.strip():
                yield number, line.strip()
    if left.strip():
        yield number + 1, left.strip()


def _payload(line: bytes, number: int, mark: bytes) -> bytes:
    if not line.startswith(mark):
        raise LoaderError(f"line {number}: a record starts with {mark.decode()!r}")
    try:
        return bytes.fromhex(line[len(mark) :].decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        raise LoaderError(f"line {number}: not hexadecimal") from None


def intel_hex(buf: BinaryBuffer) -> Iterator[Record]:
    base = 0
    for number, line in lines(buf):
        raw = _payload(line, number, b":")
        if len(raw) < 5 or len(raw) != raw[0] + 5:
            raise LoaderError(f"line {number}: the record's length is wrong")
        if sum(raw) & 0xFF:
            raise LoaderError(f"line {number}: the checksum is wrong")
        offset, kind, data = int.from_bytes(raw[1:3], "big"), raw[3], raw[4:-1]
        value = int.from_bytes(data, "big")
        if kind == 0:
            yield base + offset, data
        elif kind == 1:
            return
        elif kind == 2:
            base = value << 4
        elif kind == 4:
            base = value << 16
        elif kind == 3:
            # A real-mode start: segment and offset.
            yield ((value >> 16) << 4) + (value & 0xFFFF), None
        elif kind == 5:
            yield value, None
        else:
            raise LoaderError(f"line {number}: record type {kind} is not known")


def s_record(buf: BinaryBuffer) -> Iterator[Record]:
    for number, line in lines(buf):
        kind = line[1:2]
        raw = _payload(line, number, b"S" + kind)
        if not kind.isdigit() or len(raw) < 3 or len(raw) != raw[0] + 1:
            raise LoaderError(f"line {number}: the record's length is wrong")
        if sum(raw) & 0xFF != 0xFF:
            raise LoaderError(f"line {number}: the checksum is wrong")
        digit = int(kind)
        if digit in (1, 2, 3):
            width = digit + 1
            yield int.from_bytes(raw[1 : 1 + width], "big"), raw[1 + width : -1]
        elif digit in (7, 8, 9):
            yield int.from_bytes(raw[1:-1], "big"), None
        # A header (0) and record counts (5, 6) carry nothing to load.


def _load(records: Iterator[Record], name: str, program: ProgramDB) -> None:
    language = program.meta("option.language")
    if not language:
        raise LoaderError(f"{name} needs the language option, such as x86:LE:64:default")
    shift = int(program.meta("option.base", 0))
    program.set_meta("language", language)
    program.set_meta("compiler", program.meta("option.compiler", "default"))
    program.set_meta("os", program.meta("option.os", "none"))
    program.set_meta("bigendian", ":BE:" in language)
    program.set_meta("pointer_size", int(language.split(":")[2]) // 8)

    entry: int | None = None
    # Runs of memory that touch, as [start, stop), kept sorted by the order met.
    runs: list[list[int]] = []
    for address, data in records:
        address += shift
        if data is None:
            entry = address
            continue
        for at in range(0, len(data), PATCH):
            program.add_patch(address + at, data[at : at + PATCH])
        if runs and runs[-1][1] == address:
            runs[-1][1] += len(data)
        else:
            runs.append([address, address + len(data)])
    if not runs:
        raise LoaderError("the file holds no data records")

    # Records may come in any order: join the runs that touch or overlap.
    merged: list[list[int]] = []
    for start, stop in sorted(runs):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], stop)
        else:
            merged.append([start, stop])
    for index, (start, stop) in enumerate(merged):
        program.add_segment(
            f"ram{index}", start, stop - start, 0, 0, writable=True, executable=True
        )
    program.set_meta("base", merged[0][0])
    entry = int(program.meta("option.entry", merged[0][0] if entry is None else entry))
    program.set_meta("entry", entry)
    program.add_entry(entry, "entry")


def _looks_like(
    buf: BinaryBuffer, mark: bytes, parse: Callable[[BinaryBuffer], Iterator[Record]]
) -> int:
    if buf.read(0, len(mark)) != mark:
        return 0
    first = buf.read(0, 600).split(b"\n")[0].strip()
    try:
        list(parse(BinaryBuffer.from_bytes(first)))
    except LoaderError:
        return 0
    return 80


@register_loader
class IntelHexLoader:
    name = "ihex"
    options = frozenset({"base", "entry", "compiler", "os"})

    def sniff(self, buf: BinaryBuffer) -> int:
        return _looks_like(buf, b":", intel_hex)

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        _load(intel_hex(buf), "an Intel HEX file", program)
        program.set_meta("format", "ihex")


@register_loader
class SRecordLoader:
    name = "srec"
    options = frozenset({"base", "entry", "compiler", "os"})

    def sniff(self, buf: BinaryBuffer) -> int:
        return _looks_like(buf, b"S", s_record)

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        _load(s_record(buf), "an S-record file", program)
        program.set_meta("format", "srec")
