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

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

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


class _Unsupported(Exception):
    """A DWARF feature this reader does not handle; the caller turns it into a clear error."""


def _uleb(data: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def _sleb(data: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            if byte & 0x40:
                result -= 1 << shift
            return result, pos


def _cstring(data: bytes, at: int) -> str:
    end = data.index(0, at)
    return data[at:end].decode("utf-8", "replace")


# An abbreviation table: code -> (tag, has_children, [(attribute, form, implicit_const)]).
_Abbrev = dict[int, tuple[int, bool, list[tuple[int, int, int | None]]]]


def _abbreviations(data: bytes, offset: int) -> _Abbrev:
    table: _Abbrev = {}
    pos = offset
    while True:
        code, pos = _uleb(data, pos)
        if code == 0:
            return table
        tag, pos = _uleb(data, pos)
        has_children = bool(data[pos])
        pos += 1
        attributes: list[tuple[int, int, int | None]] = []
        while True:
            attribute, pos = _uleb(data, pos)
            form, pos = _uleb(data, pos)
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
        form, pos = _uleb(data, pos)
        return _read_form(form, data, pos, constant, address_size)
    if form == FORM_ADDR:
        return int.from_bytes(data[pos : pos + address_size], "little"), pos + address_size
    if form in (FORM_DATA1, FORM_REF1, FORM_FLAG):
        return data[pos], pos + 1
    if form in (FORM_DATA2, FORM_REF2):
        return int.from_bytes(data[pos : pos + 2], "little"), pos + 2
    if form in (FORM_DATA4, FORM_REF4, FORM_SEC_OFFSET, FORM_REF_ADDR, FORM_STRP):
        return int.from_bytes(data[pos : pos + 4], "little"), pos + 4
    if form in (FORM_DATA8, FORM_REF8):
        return int.from_bytes(data[pos : pos + 8], "little"), pos + 8
    if form == FORM_DATA16:
        return data[pos : pos + 16], pos + 16
    if form in (FORM_UDATA, FORM_REF_UDATA):
        return _uleb(data, pos)
    if form == FORM_SDATA:
        return _sleb(data, pos)
    if form == FORM_STRING:
        text = _cstring(data, pos)
        return text, pos + len(text.encode("utf-8")) + 1
    if form == FORM_FLAG_PRESENT:
        return 1, pos
    if form == FORM_IMPLICIT_CONST:
        return constant or 0, pos
    if form == FORM_EXPRLOC:
        length, pos = _uleb(data, pos)
        return data[pos : pos + length], pos + length
    if form in (FORM_BLOCK1, FORM_BLOCK2, FORM_BLOCK4):
        width = {FORM_BLOCK1: 1, FORM_BLOCK2: 2, FORM_BLOCK4: 4}[form]
        length = int.from_bytes(data[pos : pos + width], "little")
        pos += width
        return data[pos : pos + length], pos + length
    if form == FORM_BLOCK:
        length, pos = _uleb(data, pos)
        return data[pos : pos + length], pos + length
    raise _Unsupported(f"DWARF form {form:#x} is not handled")


# One parsed debug entry: its tag and its attributes as attribute -> (value, form).
_Die = tuple[int, dict[int, tuple[_Value, int]]]


def _name(attributes: dict[int, tuple[_Value, int]], strings: bytes) -> str:
    found = attributes.get(AT_NAME)
    if found is None:
        return ""
    value, form = found
    if form == FORM_STRP:
        return _cstring(strings, int(value))
    return value if isinstance(value, str) else ""


def _type_name(offset: int | None, dies: dict[int, _Die], strings: bytes) -> str:
    if offset is None:
        return "void"
    entry = dies.get(offset)
    if entry is None:
        return "?"
    tag, attributes = entry
    inner = attributes.get(AT_TYPE)
    inner_offset = int(inner[0]) if inner else None
    if tag == TAG_POINTER:
        return _type_name(inner_offset, dies, strings) + " *"
    if tag == TAG_CONST:
        return "const " + _type_name(inner_offset, dies, strings)
    if tag == TAG_VOLATILE:
        return "volatile " + _type_name(inner_offset, dies, strings)
    if tag == TAG_RESTRICT:
        return _type_name(inner_offset, dies, strings)
    if tag == TAG_ARRAY:
        return _type_name(inner_offset, dies, strings) + "[]"
    if tag in (TAG_BASE_TYPE, TAG_TYPEDEF, TAG_ENUM):
        return _name(attributes, strings) or "?"
    if tag == TAG_STRUCT:
        return f"struct {_name(attributes, strings)}".strip()
    if tag == TAG_UNION:
        return f"union {_name(attributes, strings)}".strip()
    return "?"


def _subprograms(
    dies: dict[int, _Die],
    children: dict[int | None, list[int]],
    strings: bytes,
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
        returns = attributes.get(AT_TYPE)
        parameters = []
        for child in children.get(offset, []):
            child_tag, child_attributes = dies[child]
            if child_tag != TAG_FORMAL_PARAMETER:
                continue
            kind = child_attributes.get(AT_TYPE)
            parameters.append(
                Parameter(
                    _name(child_attributes, strings),
                    _type_name(int(kind[0]) if kind else None, dies, strings),
                )
            )
        found.append(
            Subprogram(
                _name(attributes, strings),
                low,
                high,
                _type_name(int(returns[0]) if returns else None, dies, strings),
                parameters,
            )
        )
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
    strings = sections.get(".debug_str", b"")
    out: list[Subprogram] = []
    pos = 0
    try:
        while pos < len(info):
            unit_start = pos
            unit_length = int.from_bytes(info[pos : pos + 4], "little")
            pos += 4
            if unit_length == 0xFFFFFFFF:
                raise _Unsupported("64-bit DWARF is not handled")
            unit_end = pos + unit_length
            version = int.from_bytes(info[pos : pos + 2], "little")
            pos += 2
            if version >= 5:
                raise _Unsupported(f"DWARF {version} is not handled; build with -gdwarf-4")
            abbrev_offset = int.from_bytes(info[pos : pos + 4], "little")
            pos += 4
            address_size = info[pos]
            pos += 1
            table = _abbreviations(abbrev, abbrev_offset)
            dies: dict[int, _Die] = {}
            children: dict[int | None, list[int]] = {}
            parents: list[int] = []
            while pos < unit_end:
                die_offset = pos - unit_start
                code, pos = _uleb(info, pos)
                if code == 0:
                    if parents:
                        parents.pop()
                    continue
                tag, has_children, specification = table[code]
                attributes: dict[int, tuple[_Value, int]] = {}
                for attribute, form, constant in specification:
                    value, pos = _read_form(form, info, pos, constant, address_size)
                    attributes[attribute] = (value, form)
                dies[die_offset] = (tag, attributes)
                children.setdefault(parents[-1] if parents else None, []).append(die_offset)
                if has_children:
                    parents.append(die_offset)
            out.extend(_subprograms(dies, children, strings))
            pos = unit_end
    except _Unsupported as unsupported:
        raise ValueError(str(unsupported)) from None
    return out


def from_elf(path: Path | str) -> list[Subprogram]:
    """The debug information of an ELF file on disk, read without running it."""
    from ouroboros.core.io import BinaryBuffer
    from ouroboros.loaders.elf import Elf

    with BinaryBuffer(path) as buf:
        elf = Elf(buf)
        sections = {
            section.name: buf.read(section.offset, section.size)
            for section in elf.sections
            if section.name.startswith(".debug")
        }
    return read_dwarf(sections)
