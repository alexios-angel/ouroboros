"""The part of the flat interface for data: the types it is defined as, what is defined where, and
the strings found in memory.
"""

from __future__ import annotations

import heapq
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from ouroboros.analysis import string_search
from ouroboros.analysis.string_search import FoundString, Where
from ouroboros.api.flat_memory import FlatMemory
from ouroboros.api.ghidra.errors import CodeUnitInsertionException

# The types data is defined as, by Ghidra's names, with the bytes each takes on the
# languages `ouro` reads, whose compilers make a `float` four bytes and a `char` one.
TYPES = {"byte": 1, "word": 2, "dword": 4, "qword": 8, "float": 4, "double": 8, "char": 1}
# Ghidra's string types, with the bytes a character takes. The two `Terminated` types end
# with the first zero character; the other two have the length they are given, or else end
# the same way.
STRING_TYPES = {"string": 1, "TerminatedCString": 1, "unicode": 2, "TerminatedUnicode": 2}
# How far a string is looked through for the zero character that ends it, as Ghidra looks.
LONGEST_STRING = 16 * 1024
# A byte-order mark that begins a string of two-byte characters, and the order it says.
MARKS: dict[bytes, Literal["little", "big"]] = {b"\xfe\xff": "big", b"\xff\xfe": "little"}
# The tables of what the listing defines, with what each gives of its type and of its text:
# instructions, and data, of which strings are a table of their own.
COLUMNS = {"instructions": "NULL, NULL", "data": "type, NULL", "strings": "type, value"}
UNITS = tuple(COLUMNS)
DEFINED = ("data", "strings")


@dataclass(slots=True, frozen=True)
class Data:
    """Data the project holds, or a byte it holds nothing at (`defined` false, of the type
    `undefined`): where it starts, the bytes it takes, its value as Ghidra gives it, and
    its type. The value is a number (unsigned, but for a byte nothing holds), a float, a
    character or a string's text, and None where memory has no bytes from the file."""

    address: int
    length: int
    value: str | int | float | None
    datatype: str = "string"
    defined: bool = True


class FlatData(FlatMemory):
    """Defines and reads data, for `FlatProgramAPI`."""

    def findStrings(
        self,
        addressSet: Where,
        minimumStringLength: int,
        alignment: int,
        requireNullTermination: bool,
        includeAllCharWidths: bool,
    ) -> list[FoundString]:
        """Runs of text in memory with bytes from the file, as Ghidra's search finds them
        (`analysis/string_search.py`), in `addressSet` or, when it is None, everywhere.

        Characters of one byte are looked for always, and of two or four bytes when
        `includeAllCharWidths` is set or the compiler's `wchar_t` is that wide. A string
        begins at a multiple of `alignment` (1, 2 or 4) and has at least
        `minimumStringLength` characters, a zero that ends it not counted.
        """
        wide = self.analysis.conventions.wide_char_size
        widths = [width for width in (1, 2, 4) if width in (1, wide) or includeAllCharWidths]
        order = self._order()
        runs = string_search.search(
            self.program, addressSet, minimumStringLength, alignment, widths, order
        )
        return [
            string_search.text(self.program, run, order)
            for run in runs
            if run.ended or not requireNullTermination
        ]

    def findPascalStrings(
        self,
        addressSet: Where,
        minimumStringLength: int,
        alignment: int,
        includePascalUnicode: bool,
    ) -> list[FoundString]:
        """Runs of text with their length written before them, as Ghidra's search finds them.

        As in Ghidra, characters of two bytes are looked at when the compiler's `wchar_t` is
        two bytes wide, whatever `includePascalUnicode` says.
        """
        widths = [1, 2] if self.analysis.conventions.wide_char_size == 2 else [1]
        order = self._order()
        runs = string_search.search(
            self.program, addressSet, minimumStringLength, alignment, widths, order
        )
        return [
            found
            for run in runs
            if (found := string_search.pascal(self.program, run, alignment, order)) is not None
        ]

    def getDataTypes(self, name: str) -> list[str]:
        """The data types of a name: the name itself, where `ouro` has a type of that name."""
        return [name] if name in TYPES or name in STRING_TYPES else []

    def createData(self, address: int, datatype: str) -> Data:
        """Define data of a type, given by its name, at `address`, as Ghidra's `createData`
        does: data of that type there already is given back, and other data that begins
        there is refused, as is what `_create` refuses."""
        if datatype not in TYPES and datatype not in STRING_TYPES:
            known = ", ".join([*TYPES, *STRING_TYPES])
            raise ValueError(f"ouro has no data type {datatype!r}; it has {known}")
        held = self.getDataAt(address)
        if held is None:
            return self._create(address, datatype)
        if held.datatype != datatype:
            raise CodeUnitInsertionException(f"Data conflict at address {self._text(address)}")
        return held

    def createByte(self, address: int) -> Data:
        return self.createData(address, "byte")

    def createWord(self, address: int) -> Data:
        return self.createData(address, "word")

    def createDWord(self, address: int) -> Data:
        return self.createData(address, "dword")

    def createQWord(self, address: int) -> Data:
        return self.createData(address, "qword")

    def createFloat(self, address: int) -> Data:
        return self.createData(address, "float")

    def createDouble(self, address: int) -> Data:
        return self.createData(address, "double")

    def createChar(self, address: int) -> Data:
        return self.createData(address, "char")

    def createDwords(self, start: int, count: int) -> None:
        """Define `count` dwords one after another from `start`. One that is refused stops it,
        and those before it stay."""
        for address in range(start, start + TYPES["dword"] * count, TYPES["dword"]):
            self.createDWord(address)

    def createAsciiString(self, address: int, length: int | None = None) -> Data:
        """Define the string of one-byte characters at `address`: up to and with the zero that
        ends it, or of `length` bytes.

        Given a length, data held at `address` is checked as Ghidra checks it: refused where it
        has the type asked for (`string`, or `TerminatedCString` for a length of 0 or less) or
        a length other than the one given, and otherwise given back.
        """
        if length is None:
            return self.createData(address, "TerminatedCString")
        datatype = "string" if length > 0 else "TerminatedCString"
        held = self.getDataAt(address)
        if held is None:
            return self._create(address, datatype, length if length > 0 else None)
        if held.datatype == datatype or (length > 0 and length != held.length):
            raise CodeUnitInsertionException(f"Data conflict at address {self._text(address)}")
        return held

    def createUnicodeString(self, address: int) -> Data:
        """Define the string of two-byte characters at `address`, up to and with the zero
        character that ends it."""
        return self.createData(address, "TerminatedUnicode")

    def _create(self, address: int, datatype: str, length: int | None = None) -> Data:
        """Define data at `address`, where no data begins, refused as Ghidra's listing refuses
        it and in its order: a string whose end is not found, memory that does not hold all of
        it, then an instruction over it, then data over it."""
        length = self._length(address, datatype, length)
        last = address + length - 1
        if not self._in_memory(address, last):
            raise CodeUnitInsertionException(
                f"Insufficent memory at address {self._text(address)} (length: {length} bytes)"
            )
        self._refuse_overlap("instruction", ("instructions",), address, last)
        self._refuse_overlap("data", DEFINED, address, last)
        text = None
        if datatype in STRING_TYPES:
            data = self._file_bytes(address, length)
            # ponytail: Ghidra gives no text where memory has no bytes from the file.
            text = self._string(data, STRING_TYPES[datatype]) if len(data) == length else ""
            self.program.add_string(address, length, text, datatype)
        else:
            self.program.execute("INSERT INTO data VALUES (?, ?, ?)", (address, length, datatype))
        self.program.commit()
        return self._datum(address, last, datatype, text)

    def _refuse_overlap(self, kind: str, tables: tuple[str, ...], first: int, last: int) -> None:
        """Refuses data from `first` through `last` where something of `tables` covers a part of
        it: what begins in it, then what begins before it and reaches into it."""
        units = (
            self._nearest(tables, "address >= ?", (first,)),
            self._nearest(tables, "address < ?", (first,), descending=True),
        )
        for unit in units:
            if unit is not None and unit[0] <= last and unit[1] >= first:
                raise CodeUnitInsertionException(
                    f"Conflicting {kind} exists at address {self._text(unit[0])}"
                    f" to {self._text(unit[1])}"
                )

    def _length(self, address: int, datatype: str, length: int | None) -> int:
        """The bytes data of a type takes at `address`: for a string, the length it is given,
        or else through the zero character that ends it, looked for in the first
        `LONGEST_STRING` bytes from the file, as Ghidra measures it."""
        if datatype in TYPES:
            return TYPES[datatype]
        if length is not None:
            return length
        width = STRING_TYPES[datatype]
        data, zero = self._file_bytes(address, LONGEST_STRING), bytes(width)
        end = data.find(zero)
        while end != -1 and end % width:
            end = data.find(zero, end + 1)
        if end == -1:
            raise CodeUnitInsertionException(f"Failed to resolve data length for {datatype}")
        return end + width

    def _string(self, data: bytes, width: int) -> str:
        """The text of a string's bytes as Ghidra reads it: ASCII, or two-byte characters in the
        program's byte order unless a byte-order mark first says the other (the mark is not
        text), with the zero characters at its end left off."""
        marked = MARKS.get(data[:2]) if width == 2 else None
        codec = string_search.codec(width, marked or self._order())
        return data[2 if marked else 0 :].decode(codec, "replace").rstrip("\0")

    def _value(self, address: int, length: int, datatype: str) -> int | float | str | None:
        """The value of data that is not a string, read from memory as Ghidra reads it: a number
        unsigned, but signed for a byte nothing defines, and a character as a string of one;
        None where memory has no bytes from the file."""
        data = self._file_bytes(address, length)
        if len(data) < length:
            return None
        if datatype in ("float", "double"):
            order = "<" if self._order() == "little" else ">"
            return struct.unpack(order + ("f" if length == 4 else "d"), data)[0]
        if datatype == "char":
            return chr(data[0])
        return int.from_bytes(data, self._order(), signed=datatype == "undefined")

    def _datum(self, address: int, last: int, datatype: str, text: str | None) -> Data:
        length = last - address + 1
        if datatype in STRING_TYPES:
            return Data(address, length, text, datatype)
        return Data(address, length, self._value(address, length, datatype), datatype)

    def _undefined(self, address: int) -> Data:
        return Data(address, 1, self._value(address, 1, "undefined"), "undefined", False)

    def _nearest(
        self,
        tables: tuple[str, ...],
        condition: str,
        values: tuple[int, ...],
        descending: bool = False,
    ) -> tuple[int, int, str | None, str | None] | None:
        """The unit of the tables named that is first in address order (or in the reverse) of
        those that meet `condition`: its first and last address, its type (none for an
        instruction) and a string's text."""
        order = " DESC" if descending else ""
        rows = [
            row
            for table in tables
            if (
                row := self.program.execute(
                    f"SELECT address, address + length - 1, {COLUMNS[table]} FROM {table}"
                    f" WHERE {condition} ORDER BY address{order} LIMIT 1",
                    values,
                ).fetchone()
            )
            is not None
        ]
        return (max if descending else min)(rows, key=lambda row: row[0], default=None)

    def _data(self, condition: str, *values: int, descending: bool = False) -> Data | None:
        unit = self._nearest(DEFINED, condition, values, descending)
        if unit is None:
            return None
        address, last, datatype, text = unit
        # Data always has a type; only an instruction has none.
        return None if datatype is None else self._datum(address, last, datatype, text)

    def getDataAt(self, address: int) -> Data | None:
        return self._data("address = ?", address)

    def getDataContaining(self, address: int) -> Data | None:
        return self._data(
            "address <= ? AND address + length > ?", address, address, descending=True
        )

    def getDataAfter(self, place: Data | int) -> Data | None:
        """The first data that begins after an address, or after data's last byte."""
        after = place if isinstance(place, int) else place.address + place.length - 1
        return self._data("address > ?", after)

    def getDataBefore(self, place: Data | int) -> Data | None:
        before = place if isinstance(place, int) else place.address
        return self._data("address < ?", before, descending=True)

    def getFirstData(self) -> Data | None:
        """The first data in memory, defined or not: instructions are passed over."""
        blocks = self.program.segments()
        return self._walk(blocks[0].start, True, True) if blocks else None

    def getLastData(self) -> Data | None:
        """The last data in memory, defined or not: what covers the last address, unless it is
        an instruction."""
        blocks = self.program.segments()
        return self._walk(max(block.stop for block in blocks) - 1, False, True) if blocks else None

    def getUndefinedDataAt(self, address: int) -> Data | None:
        """The byte at `address` as data of no type, where memory has it and nothing covers it."""
        if self.program.segment_at(address) is None or self._around(address) is not None:
            return None
        return self._undefined(address)

    def getUndefinedDataAfter(self, address: int) -> Data | None:
        """The first byte after `address` that memory has and nothing covers."""
        return self._walk(address + 1, True, False)

    def getUndefinedDataBefore(self, address: int) -> Data | None:
        """The last byte before `address` that memory has and nothing covers."""
        return self._walk(address - 1, False, False)

    def _walk(self, start: int, forward: bool, data: bool) -> Data | None:
        """The first byte from `start` on, going up or down, that memory has and nothing covers;
        or, with `data`, data met before it, as Ghidra's listing walks its code units.

        ponytail: as in Ghidra, no two units overlap; where the analysis let two overlap, a walk
        down can stop inside the longer one.
        """
        at = self._to_memory(start, forward)
        if at is None:
            return None
        for first, last, datatype, text in self._units(at, forward):
            if first > at if forward else last < at:
                break
            if not first <= at <= last:
                continue
            if data and datatype is not None:
                return self._datum(first, last, datatype, text)
            at = self._to_memory(last + 1 if forward else first - 1, forward)
            if at is None:
                return None
        return self._undefined(at)

    def _units(self, at: int, forward: bool) -> Iterator[tuple[int, int, str | None, str | None]]:
        """Instructions, data and strings in address order from those that may cover `at`, or
        in the reverse order from `at` down, each as `_nearest` gives it."""
        around = self._around(at) if forward else None
        at = at if around is None else around
        where, order = ("address >= ?", "") if forward else ("address <= ?", " DESC")
        return heapq.merge(
            *(
                self.program.execute(
                    f"SELECT address, address + length - 1, {COLUMNS[table]} FROM {table}"
                    f" WHERE {where} ORDER BY address{order}",
                    (at,),
                )
                for table in UNITS
            ),
            key=lambda unit: unit[0],
            reverse=not forward,
        )

    def _to_memory(self, at: int, forward: bool) -> int | None:
        """`at` where memory has it, or else the nearest address beyond it that memory has."""
        blocks = self.program.segments()
        if forward:
            return next((max(at, block.start) for block in blocks if at < block.stop), None)
        return next(
            (min(at, block.stop - 1) for block in reversed(blocks) if at >= block.start), None
        )

    def _around(self, address: int) -> int | None:
        """Where the instruction, data or string that covers `address` begins."""
        starts = [
            unit[0]
            for table in UNITS
            if (unit := self._nearest((table,), "address <= ?", (address,), True)) is not None
            and unit[1] >= address
        ]
        return min(starts, default=None)
