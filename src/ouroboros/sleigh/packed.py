"""Reads and writes the packed element stream that Ghidra's compiled SLEIGH files hold.

The stream is a flattened tree. Every item starts with a header byte whose top
two bits say what it is: an element opening, an element closing, or an
attribute of the element just opened. The low five bits are the item's number,
extended by seven more bits from a second byte when bit five is set.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterable, Iterator
from typing import IO

from ouroboros.sleigh.slaformat import ATTRIBUTES, ELEMENTS, FORMAT_VERSION
from ouroboros.sleigh.slatypes import BOOLEAN, SPECIAL, STRING, TYPES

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


_ELEMENT_NUMBERS = {name: number for number, name in ELEMENTS.items()}
_ATTRIBUTE_NUMBERS = {name: number for number, name in ATTRIBUTES.items()}
# The second byte of a header and every byte of a number carry this mark, as Ghidra writes them.
_MARK = 0x80


def _header(kind: int, number: int) -> bytes:
    if number < 0x20:
        return bytes([kind | number])
    return bytes([kind | 0x20 | number >> 7, _MARK | number & 0x7F])


def _number(value: int) -> bytes:
    """A number as seven bits a byte, highest first, with as few bytes as it needs."""
    chunks = []
    while value:
        chunks.append(_MARK | value & 0x7F)
        value >>= 7
    return bytes(reversed(chunks))


def _value(element: str, name: str, value: Value | None) -> bytes:
    kind = TYPES.get((element, name))
    if kind is None:
        raise SlaFormatError(f"the type of {name} in {element} in a .sla file is not known")
    if kind == BOOLEAN:
        return bytes([BOOLEAN << 4 | bool(value)])
    if kind == SPECIAL:
        return bytes([SPECIAL << 4 | int(value or 0)])
    if kind == STRING:
        text = str(value).encode("utf-8")
        size = _number(len(text))
        return bytes([STRING << 4 | len(size)]) + size + text
    whole = int(value or 0)
    # A signed number below zero is written as its size, with a type of its own.
    if whole < 0:
        kind, whole = kind + 1, -whole
    digits = _number(whole)
    return bytes([kind << 4 | len(digits)]) + digits


def write(stream: IO[bytes], items: Iterable[Event]) -> None:
    """Write `items` as a `.sla` file, as Ghidra's compiler writes one."""
    stream.write(b"sla" + bytes([FORMAT_VERSION]))
    deflater = zlib.compressobj()
    open_elements: list[str] = []
    pending = bytearray()
    for kind, name, value in items:
        if kind == "start":
            pending += _header(START, _ELEMENT_NUMBERS[name])
            open_elements.append(name)
        elif kind == "end":
            pending += _header(END, _ELEMENT_NUMBERS[open_elements.pop()])
        else:
            pending += _header(ATTRIBUTE, _ATTRIBUTE_NUMBERS[name])
            pending += _value(open_elements[-1], name, value)
        if len(pending) >= _CHUNK:
            stream.write(deflater.compress(pending))
            pending.clear()
    stream.write(deflater.compress(pending) + deflater.flush())
