"""Reads the packed element stream that Ghidra's compiled SLEIGH files hold.

The stream is a flattened tree. Every item starts with a header byte whose top
two bits say what it is: an element opening, an element closing, or an
attribute of the element just opened. The low five bits are the item's number,
extended by seven more bits from a second byte when bit five is set.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterator
from typing import IO

from ouroboros.sleigh.slaformat import ATTRIBUTES, ELEMENTS, FORMAT_VERSION

START = 0x40
END = 0x80
ATTRIBUTE = 0xC0

Value = int | bool | str
# ("start", element name, None), ("attr", attribute name, value), ("end", element name, None)
Event = tuple[str, str, Value | None]

_CHUNK = 1 << 16


class SlaFormatError(Exception):
    pass


def _inflate(stream: IO[bytes]) -> Iterator[int]:
    """The bytes of the stream after its header, decompressed a chunk at a time."""
    magic = stream.read(4)
    if magic[:3] != b"sla" or magic[3] != FORMAT_VERSION:
        raise SlaFormatError(f"not a version {FORMAT_VERSION} .sla file: header {magic!r}")
    inflater = zlib.decompressobj()
    while chunk := stream.read(_CHUNK):
        yield from inflater.decompress(chunk)
    yield from inflater.flush()


def events(stream: IO[bytes]) -> Iterator[Event]:
    """Every element boundary and attribute of a `.sla` file, in file order."""
    data = _inflate(stream)

    def integer(length: int) -> int:
        value = 0
        for _ in range(length):
            value = (value << 7) | (next(data) & 0x7F)
        return value

    for header in data:
        number = header & 0x1F
        if header & 0x20:
            number = (number << 7) | (next(data) & 0x7F)
        kind = header & 0xC0
        if kind == START:
            yield ("start", ELEMENTS[number], None)
        elif kind == END:
            yield ("end", ELEMENTS[number], None)
        elif kind == ATTRIBUTE:
            type_byte = next(data)
            type_code, length = type_byte >> 4, type_byte & 0xF
            value: Value
            if type_code == 1:
                value = length != 0
            elif type_code == 2 or type_code == 4 or type_code == 5:
                value = integer(length)
            elif type_code == 3:
                value = -integer(length)
            elif type_code == 6:
                value = length
            elif type_code == 7:
                size = integer(length)
                value = bytes(next(data) for _ in range(size)).decode("utf-8")
            else:
                raise SlaFormatError(f"unknown attribute type {type_code}")
            yield ("attr", ATTRIBUTES[number], value)
        else:
            raise SlaFormatError(f"bad header byte {header:#x}")
