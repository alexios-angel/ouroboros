"""Reads DWARF debug information: function names and ranges, and typed parameters.

A build made with `-g` carries, in its `.debug_*` sections, the names, address
ranges, return types and parameter names and types the compiler started from.
This reader recovers them, so a `-g` build can serve as the ground truth the
recovered names, types and function starts are scored against. It never runs
the program.

It reads the DWARF version 4 that `gcc -gdwarf-4` and `clang` emit: the string
and address forms are direct, where the version 5 gcc now defaults to indexes
them through side tables. A version 5 unit is refused by name rather than read
wrongly.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping
from dataclasses import dataclass, field

from ouroboros.core.io import Work

# The few DWARF tags, attributes and forms this reader needs.
TAG_ARRAY = 0x01
TAG_ENUM = 0x04
TAG_FORMAL_PARAMETER = 0x05
TAG_POINTER = 0x0F
TAG_STRUCT = 0x13
TAG_TYPEDEF = 0x16
TAG_UNION = 0x17
TAG_BASE_TYPE = 0x24
TAG_CONST = 0x26
TAG_SUBPROGRAM = 0x2E
TAG_VOLATILE = 0x35
TAG_RESTRICT = 0x37

AT_NAME = 0x03
AT_LOW_PC = 0x11
AT_HIGH_PC = 0x12
AT_DECLARATION = 0x3C
AT_TYPE = 0x49

FORM_ADDR = 0x01
FORM_BLOCK2 = 0x03
FORM_BLOCK4 = 0x04
FORM_DATA2 = 0x05
FORM_DATA4 = 0x06
FORM_DATA8 = 0x07
FORM_STRING = 0x08
FORM_BLOCK = 0x09
FORM_BLOCK1 = 0x0A
FORM_DATA1 = 0x0B
FORM_FLAG = 0x0C
FORM_SDATA = 0x0D
FORM_STRP = 0x0E
FORM_UDATA = 0x0F
FORM_REF_ADDR = 0x10
FORM_REF1 = 0x11
FORM_REF2 = 0x12
FORM_REF4 = 0x13
FORM_REF8 = 0x14
FORM_REF_UDATA = 0x15
FORM_INDIRECT = 0x16
FORM_SEC_OFFSET = 0x17
FORM_EXPRLOC = 0x18
FORM_FLAG_PRESENT = 0x19
FORM_DATA16 = 0x1E
FORM_IMPLICIT_CONST = 0x21

# Forms whose value is a constant offset, so DW_AT_high_pc is a length, not an address.
_LENGTH_FORMS = frozenset({FORM_DATA1, FORM_DATA2, FORM_DATA4, FORM_DATA8, FORM_UDATA, FORM_SDATA})
# Forms that are a little-endian number of a fixed size, and blocks by the size of their length.
_FIXED = {
    FORM_DATA1: 1, FORM_REF1: 1, FORM_FLAG: 1, FORM_DATA2: 2, FORM_REF2: 2, FORM_DATA4: 4,
    FORM_REF4: 4, FORM_SEC_OFFSET: 4, FORM_REF_ADDR: 4, FORM_STRP: 4, FORM_DATA8: 8, FORM_REF8: 8,
}  # fmt: skip
_BLOCKS = {FORM_BLOCK1: 1, FORM_BLOCK2: 2, FORM_BLOCK4: 4}
# Types written around the type they refer to, as (before, after).
_WRAPPED = {
    TAG_POINTER: ("", " *"),
    TAG_CONST: ("const ", ""),
    TAG_VOLATILE: ("volatile ", ""),
    TAG_RESTRICT: ("", ""),
    TAG_ARRAY: ("", "[]"),
}
_KEYWORD = {TAG_STRUCT: "struct", TAG_UNION: "union"}
# How many bits a LEB128 number has at most, and how many types are written around one.
_LONGEST, _WRAPS = 70, 64


@dataclass(slots=True, frozen=True)
class Parameter:
    name: str
    type: str


@dataclass(slots=True, frozen=True)
class Subprogram:
    name: str
    low: int
    high: int
    returns: str
    parameters: list[Parameter] = field(default_factory=list)


class _Unsupported(ValueError):
    """A DWARF feature this reader does not handle."""


def uleb(data: bytes, pos: int) -> tuple[int, int]:
    """The unsigned LEB128 number at `pos`, and where it ends."""
    result = 0
    for shift in range(0, _LONGEST, 7):
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
    raise ValueError("a LEB128 number has no end")


def _sleb(data: bytes, pos: int) -> tuple[int, int]:
    result, stop = uleb(data, pos)
    return result - (1 << 7 * (stop - pos) if data[stop - 1] & 0x40 else 0), stop


# An abbreviation table: code -> (tag, has_children, [(attribute, form, implicit_const)]).
_Abbrev = dict[int, tuple[int, bool, list[tuple[int, int, int | None]]]]


def _abbreviations(data: bytes, offset: int, work: Work) -> _Abbrev:
    table: _Abbrev = {}
    pos = offset
    while True:
        code, pos = uleb(data, pos)
        if code == 0:
            work.take(pos - offset)
            return table
        tag, pos = uleb(data, pos)
        has_children = bool(data[pos])
        pos += 1
        attributes: list[tuple[int, int, int | None]] = []
        while True:
            attribute, pos = uleb(data, pos)
            form, pos = uleb(data, pos)
            constant: int | None = None
            if form == FORM_IMPLICIT_CONST:
                constant, pos = _sleb(data, pos)
            if attribute == 0 and form == 0:
                break
            attributes.append((attribute, form, constant))
        table[code] = (tag, has_children, attributes)


# An attribute's raw value: a number, a byte string (blocks), or text (string form).
_Value = int | bytes | str


def _read_form(
    form: int, data: bytes, pos: int, constant: int | None, address_size: int
) -> tuple[_Value, int]:
    """The raw value of one attribute and the position after it.

    A string form gives the text; a strp form gives its offset into .debug_str,
    resolved later; a reference gives a unit-relative offset.
    """
    if form == FORM_INDIRECT:
        form, pos = uleb(data, pos)
        return _read_form(form, data, pos, constant, address_size)
    size = address_size if form == FORM_ADDR else _FIXED.get(form)
    if size is not None:
        return int.from_bytes(data[pos : pos + size], "little"), pos + size
    if form == FORM_DATA16:
        return data[pos : pos + 16], pos + 16
    if form in (FORM_UDATA, FORM_REF_UDATA):
        return uleb(data, pos)
    if form == FORM_SDATA:
        return _sleb(data, pos)
    if form == FORM_STRING:
        end = data.index(0, pos)
        return data[pos:end].decode("utf-8", "replace"), end + 1
    if form == FORM_FLAG_PRESENT:
        return 1, pos
    if form == FORM_IMPLICIT_CONST:
        return constant or 0, pos
    if form in (FORM_EXPRLOC, FORM_BLOCK) or form in _BLOCKS:
        if form in _BLOCKS:
            width = _BLOCKS[form]
            length, pos = int.from_bytes(data[pos : pos + width], "little"), pos + width
        else:
            length, pos = uleb(data, pos)
        return data[pos : pos + length], pos + length
    raise _Unsupported(f"DWARF form {form:#x} is not handled")


# One parsed debug entry: its tag and its attributes as attribute -> (value, form).
_Die = tuple[int, dict[int, tuple[_Value, int]]]


@dataclass(slots=True, frozen=True)
class _Strings:
    """The names that entries have by where they are, and how many may still be read."""

    data: bytes
    work: Work

    def at(self, place: int) -> str:
        return self.data[place : self.data.index(0, place)].decode("utf-8", "replace")


def _name(attributes: dict[int, tuple[_Value, int]], strings: _Strings) -> str:
    value, form = attributes.get(AT_NAME, ("", FORM_STRING))
    name = strings.at(int(value)) if form == FORM_STRP else value
    if not isinstance(name, str):
        return ""
    strings.work.take(len(name))
    return name


def _refers(attributes: dict[int, tuple[_Value, int]]) -> int | None:
    """The offset of the entry an entry's type attribute names, if it has one."""
    found = attributes.get(AT_TYPE)
    return int(found[0]) if found else None


def _type_name(offset: int | None, dies: dict[int, _Die], strings: _Strings) -> str:
    before, after = "", ""
    for _ in range(_WRAPS):
        if offset is None:
            return f"{before}void{after}"
        tag, attributes = dies.get(offset, (0, {}))
        if tag not in _WRAPPED:
            return before + _own_name(tag, attributes, strings) + after
        start, stop = _WRAPPED[tag]
        before, after = before + start, stop + after
        offset = _refers(attributes)
    # They go round in a circle.
    return "?"


def _own_name(tag: int, attributes: dict[int, tuple[_Value, int]], strings: _Strings) -> str:
    """The name of a type that is not written around another one."""
    if tag in (TAG_BASE_TYPE, TAG_TYPEDEF, TAG_ENUM):
        return _name(attributes, strings) or "?"
    if tag in _KEYWORD:
        return f"{_KEYWORD[tag]} {_name(attributes, strings)}".strip()
    return "?"


class _Unit:
    """The entries of one unit, by where in it they are, and which belong to which."""

    def __init__(self, info: bytes, start: int, table: _Abbrev, work: Work) -> None:
        self.info, self.start, self.table, self.work = info, start, table, work
        self.address_size = info[start + 10]
        self.dies: dict[int, _Die] = {}
        self.children: dict[int | None, list[int]] = {}

    def read(self, stop: int) -> None:
        """Read them, up to where the unit says that it ends."""
        pos = self.start + 11
        parents: list[int] = []
        while pos < stop:
            at = pos - self.start
            pos, has_children = self._entry(pos)
            if has_children is None:
                del parents[-1:]
                continue
            self.children.setdefault(parents[-1] if parents else None, []).append(at)
            if has_children:
                parents.append(at)

    def _entry(self, at: int) -> tuple[int, bool | None]:
        """Read one, and say where it ends and whether others follow that belong to it: None
        for the mark that no more do."""
        code, pos = uleb(self.info, at)
        if code == 0:
            return pos, None
        tag, has_children, specification = self.table[code]
        attributes: dict[int, tuple[_Value, int]] = {}
        for attribute, form, constant in specification:
            value, pos = _read_form(form, self.info, pos, constant, self.address_size)
            attributes[attribute] = (value, form)
        self.work.take(pos - at + len(specification))
        self.dies[at - self.start] = (tag, attributes)
        return pos, has_children


def _subprograms(
    dies: dict[int, _Die],
    children: dict[int | None, list[int]],
    strings: _Strings,
) -> list[Subprogram]:
    found = []
    for offset, (tag, attributes) in dies.items():
        if tag != TAG_SUBPROGRAM or AT_LOW_PC not in attributes:
            continue
        if AT_DECLARATION in attributes:
            continue
        low = int(attributes[AT_LOW_PC][0])
        high_value, high_form = attributes[AT_HIGH_PC]
        high = low + int(high_value) if high_form in _LENGTH_FORMS else int(high_value)
        parameters = [
            Parameter(
                _name(dies[child][1], strings),
                _type_name(_refers(dies[child][1]), dies, strings),
            )
            for child in children.get(offset, [])
            if dies[child][0] == TAG_FORMAL_PARAMETER
        ]
        name = _name(attributes, strings)
        returns = _type_name(_refers(attributes), dies, strings)
        found.append(Subprogram(name, low, high, returns, parameters))
    found.sort(key=lambda s: s.low)
    return found


def read_dwarf(sections: Mapping[str, bytes]) -> list[Subprogram]:
    """Every defined function in the debug information, with its range and parameters.

    `sections` maps `.debug_info`, `.debug_abbrev` and `.debug_str` to their
    bytes. An empty list when there is no debug information. A DWARF version
    this reader does not handle raises `ValueError`.
    """
    info = sections.get(".debug_info")
    abbrev = sections.get(".debug_abbrev")
    if not info or not abbrev:
        return []
    names = sections.get(".debug_str", b"")
    work = Work(len(info) + len(abbrev) + len(names))
    tables: dict[int, _Abbrev] = {}
    out: list[Subprogram] = []
    pos = 0
    while pos < len(info):
        length, version, offset = struct.unpack_from("<IHI", info, pos)
        if length == 0xFFFFFFFF:
            raise _Unsupported("64-bit DWARF is not handled")
        if version >= 5:
            raise _Unsupported(f"DWARF {version} is not handled; build with -gdwarf-4")
        if offset not in tables:
            tables[offset] = _abbreviations(abbrev, offset, work)
        unit = _Unit(info, pos, tables[offset], work)
        pos += 4 + length
        unit.read(pos)
        out.extend(_subprograms(unit.dies, unit.children, _Strings(names, work)))
    return out
