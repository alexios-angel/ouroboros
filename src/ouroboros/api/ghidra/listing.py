"""Ghidra's listing of a program, for scripts: its instructions and data in order, and the
bookmarks and equates kept beside them.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from ouroboros.api import flat_data, flat_equates, java, symbol_table
from ouroboros.api.ghidra.addresses import Address, AddressSet
from ouroboros.api.ghidra.beans import Bean, Wrapper
from ouroboros.api.ghidra.data import Data
from ouroboros.api.ghidra.instructions import Instruction
from ouroboros.api.ghidra.symbols import SourceType
from ouroboros.api.java_collections import JavaIterator
from ouroboros.db.program import Bookmark as BookmarkRecord
from ouroboros.db.program import InstructionRow

if TYPE_CHECKING:
    from ouroboros.api.ghidra.program import Program


class Bookmark(
    Wrapper,
    java="ghidra.program.model.listing.Bookmark",
    interface=True,
    impl="ghidra.program.database.bookmark.BookmarkDB",
):
    """A bookmark, as Ghidra's `Bookmark` answers: where it is, its kind by name, its
    category and its note."""

    def __init__(self, bookmark: BookmarkRecord, program: Program) -> None:
        super().__init__(bookmark)
        self._program = program

    def getId(self) -> int:
        return self._inner.id

    def getAddress(self) -> Address:
        return Address(self._inner.address, self._program._space)

    def getTypeString(self) -> str:
        return self._inner.type

    def getCategory(self) -> str:
        return self._inner.category

    def getComment(self) -> str:
        return self._inner.comment


class EquateReference(Bean, java="ghidra.program.model.symbol.EquateReference", interface=True):
    """Where an equate is shown: an address and an operand."""

    def __init__(self, address: Address, operand: int) -> None:
        self._address = address
        self._operand = operand

    def getAddress(self) -> Address:
        return self._address

    def getOpIndex(self) -> int:
        return self._operand


class Equate(
    Wrapper,
    java="ghidra.program.model.symbol.Equate",
    interface=True,
    impl="ghidra.program.database.symbol.EquateDB",
):
    """A name for a number, as Ghidra's `Equate` answers: the number as a Java `long`, and
    where it is shown. Two are equal with one name and one number."""

    _inner: flat_equates.Equate

    def __init__(self, equate: flat_equates.Equate, program: Program) -> None:
        super().__init__(equate)
        self._program = program

    def getName(self) -> str:
        return self._inner.name

    getDisplayName = getName
    __str__ = getName

    def getValue(self) -> int:
        return java.cast(self._inner.value, 64)

    def getDisplayValue(self) -> str:
        value = self.getValue()
        return f"-0x{-value:x}" if value < 0 else f"0x{value:x}"

    def getReferenceCount(self) -> int:
        return len(self._inner.references)

    def getReferences(self) -> list[EquateReference]:
        space = self._program._space
        return [
            EquateReference(Address(address, space), operand)
            for address, operand in self._inner.references
        ]

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Equate)
            and other.getName() == self.getName()
            and other.getValue() == self.getValue()
        )

    def hashCode(self) -> int:
        return java.java_hash(self.getName())

    __hash__ = hashCode


class Listing(
    Bean,
    java="ghidra.program.model.listing.Listing",
    interface=True,
    impl="ghidra.program.database.ListingDB",
):
    """The program's listing, as Ghidra's `Listing` hands out its instructions and
    functions."""

    def __init__(self, program: Program) -> None:
        self._program = program
        self._api = program._inner.api

    def _one(self, row: InstructionRow | None) -> Instruction | None:
        return None if row is None else Instruction(row, self._program)

    def getInstructionAt(self, address: int) -> Instruction | None:
        return self._one(self._api.getInstructionAt(address))

    def getInstructionContaining(self, address: int) -> Instruction | None:
        return self._one(self._api.getInstructionContaining(address))

    def getInstructionAfter(self, address: int) -> Instruction | None:
        return self._one(self._api.getInstructionAfter(address))

    def getInstructionBefore(self, address: int) -> Instruction | None:
        return self._one(self._api.getInstructionBefore(address))

    def getNumInstructions(self) -> int:
        (count,) = self._api.program.execute("SELECT count(*) FROM instructions").fetchone()
        return count

    def getFunctions(self, *where: Any) -> JavaIterator:
        return self._program.getFunctionManager().getFunctions(*where)

    def getInstructions(self, where: Any, forward: bool = True) -> JavaIterator:
        """Every instruction (`getInstructions(forward)`), those from an address on, or those
        that start in a set of addresses, lowest first or highest first."""
        if isinstance(where, bool):
            forward, spans = where, [(0, None)]
        elif isinstance(where, int):
            spans = [(where, None) if forward else (0, where + 1)]
        else:
            spans = unwrapped(where)
        program = self._api.program
        walked = spans if forward else spans[::-1]
        rows = (row for low, end in walked for row in program.instructions(low, end, forward))
        return JavaIterator(Instruction(row, self._program) for row in rows)

    def _data(self, found: flat_data.Data | None) -> Data | None:
        return None if found is None else Data(found, self._program)

    def getDataAt(self, address: int) -> Data | None:
        """The data that begins at `address`, or the byte there where nothing covers it."""
        found = self._api.getDataAt(address) or self._api.getUndefinedDataAt(address)
        return self._data(found)

    def getDefinedDataAt(self, address: int) -> Data | None:
        return self._data(self._api.getDataAt(address))

    def getDataContaining(self, address: int) -> Data | None:
        found = self._api.getDataContaining(address) or self._api.getUndefinedDataAt(address)
        return self._data(found)

    def getDataAfter(self, address: int) -> Data | None:
        """The first data, or byte nothing covers, that begins after `address`."""
        found = self._api._walk(address + 1, True, True)
        if found is not None and found.address <= address:
            found = self._api._walk(found.address + found.length, True, True)
        return self._data(found)

    def getDataBefore(self, address: int) -> Data | None:
        """The last data, or byte nothing covers, that begins before `address`."""
        return self._data(self._api._walk(address - 1, False, True))

    def getDefinedData(self, where: Any, forward: bool = True) -> JavaIterator:
        """Every defined data (`getDefinedData(forward)`), that from an address on, or that
        which begins in a set of addresses, lowest first or highest first."""
        if isinstance(where, bool):
            forward, spans = where, [(symbol_table.LOWEST, symbol_table.HIGHEST)]
        elif isinstance(where, int):
            spans = [(where, symbol_table.HIGHEST) if forward else (symbol_table.LOWEST, where)]
        else:
            spans = [(low, stop - 1) for low, stop in unwrapped(where)]
        walked = spans if forward else spans[::-1]
        found = (one for low, high in walked for one in self._defined(low, high, forward))
        return JavaIterator(Data(one, self._program) for one in found)

    def _defined(self, low: int, high: int, forward: bool) -> Iterator[flat_data.Data]:
        api = self._api
        at = low if forward else high
        found = api.getDataAt(at) or (api.getDataAfter(at) if forward else api.getDataBefore(at))
        while found is not None and low <= found.address <= high:
            yield found
            found = api.getDataAfter(found) if forward else api.getDataBefore(found)


def unwrapped(value: Any) -> Any:
    """What `api/flat.py` takes for one of Ghidra's objects: the record a wrapper holds,
    and for a set of addresses (the memory is one) its ranges, each a start and the
    address after its end."""
    if isinstance(value, Wrapper):
        value = value._inner
    if isinstance(value, SourceType):
        return value.name
    if isinstance(value, AddressSet):
        return [(low, high + 1) for low, high in zip(value._lows, value._highs, strict=True)]
    return value
