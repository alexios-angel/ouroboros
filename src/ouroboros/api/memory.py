"""Ghidra's memory of a program, for scripts: `Memory` and its blocks, over the segments of the
project file.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from ouroboros.api import flat
from ouroboros.api.addresses import Address, AddressRange, AddressSet, AddressSpace
from ouroboros.api.beans import Wrapper
from ouroboros.api.errors import MemoryAccessException
from ouroboros.api.java import ByteArray, IndexOutOfBoundsException, JInt
from ouroboros.db.program import Segment


def signed(value: int, bits: int) -> int:
    """`value`, of `bits` bits, as Java reads it: signed."""
    return value - (1 << bits) if value >> (bits - 1) else value


def _within(array: Any, at: int, length: int) -> None:
    """Refuses, as Ghidra's blocks do, `length` items of an array from `at` that are not
    all in it; a length below 0 is none."""
    if at < 0 or at + length > len(array):
        raise IndexOutOfBoundsException()


def _fill(array: bytearray, at: int, data: bytes) -> None:
    """Puts `data` in a Java array of bytes from `at`, as a method Java gives it fills it."""
    bytearray.__setitem__(array, slice(at, at + len(data)), data)


def _part(array: Any, at: int, length: int) -> bytes:
    """`length` bytes of a Java array of bytes from `at`; Python's bytes are one too, and
    a list of numbers is made one, as JPype makes it."""
    if not isinstance(array, bytes | bytearray):
        array = ByteArray(array)
    _within(array, at, length)
    return bytes(memoryview(array)[at : at + max(length, 0)])


class MemoryBlock(
    Wrapper,
    java="ghidra.program.model.mem.MemoryBlock",
    interface=True,
    impl="ghidra.program.database.mem.MemoryBlockDB",
):
    """A block of the program's memory, as Ghidra's `MemoryBlock` answers; `ouro`'s record
    of it (`Segment`) is read through."""

    _inner: Segment

    def __init__(self, block: Segment, space: AddressSpace, api: flat.FlatProgramAPI) -> None:
        super().__init__(block)
        self._space, self._api = space, api

    def getName(self) -> str:
        return self._inner.name

    def getStart(self) -> Address:
        return Address(self._inner.start, self._space)

    def getEnd(self) -> Address:
        return Address(self._inner.stop - 1, self._space)

    def getSize(self) -> int:
        return self._inner.size

    def getAddressRange(self) -> AddressRange:
        return AddressRange(self.getStart(), self.getEnd())

    def contains(self, address: int) -> bool:
        return self._inner.start <= address < self._inner.stop

    def getBytes(self, address: int, b: bytearray, off: int = 0, length: int | None = None) -> JInt:
        """Fills `b` from `off` with up to `length` bytes of this block from `address`, no
        further than its end, as Ghidra's `MemoryBlock.getBytes` does; the count read."""
        if not self.contains(address):
            raise MemoryAccessException(
                f"Address not contained in block: {Address(address, self._space)}"
            )
        length = len(b) if length is None else length
        _within(b, off, length)
        length = min(length, self._inner.stop - address)
        if length <= 0:
            return JInt(0)
        self._api._initialized(address, length, "read from")
        _fill(b, off, self._api.program.read(address, length))
        return JInt(length)

    def putBytes(self, address: int, b: Any, off: int = 0, length: int | None = None) -> JInt:
        """Writes up to `length` bytes of `b` from `off` into this block from `address`, no
        further than its end, as Ghidra's `MemoryBlock.putBytes` does; the count written."""
        if not self.contains(address):
            raise MemoryAccessException(
                f"{self.getName()} does not contain address {self._api._place(address)}"
            )
        length = len(b) if length is None else length
        data = _part(b, off, length)[: self._inner.stop - address]
        self._api.setBytes(address, data)
        return JInt(len(data))

    def isInitialized(self) -> bool:
        return self._inner.file_size > 0

    def isRead(self) -> bool:
        return self._inner.readable

    def isWrite(self) -> bool:
        return self._inner.writable

    def isExecute(self) -> bool:
        return self._inner.executable

    def isLoaded(self) -> bool:
        return True

    def isVolatile(self) -> bool:
        return False

    def isOverlay(self) -> bool:
        return False

    def isMapped(self) -> bool:
        return False

    def isExternalBlock(self) -> bool:
        return False

    def __eq__(self, other: object) -> bool:
        return isinstance(other, MemoryBlock) and other._inner == self._inner

    def __hash__(self) -> int:
        return hash(self._inner)

    def toString(self) -> str:
        return f"{self.getName()}({self.getStart()} - {self.getEnd()})"

    __str__ = toString
    __repr__ = toString


class Memory(
    Wrapper,
    java="ghidra.program.model.mem.Memory",
    interface=True,
    impl="ghidra.program.database.mem.MemoryMapDB",
):
    """The program's memory as Ghidra's `Memory` answers: its blocks, and numbers read from
    them signed, as Java reads them. It is also the set of addresses its blocks hold, as
    they are when asked (`contains`, `getMinAddress`, `getAddressRanges`)."""

    def __init__(self, api: flat.FlatProgramAPI, space: AddressSpace) -> None:
        self._api, self._space = api, space

    def _set(self, ranges: Iterable[tuple[int, int]]) -> AddressSet:
        found = AddressSet()
        for start, size in ranges:
            if size > 0:
                found.add(Address(start, self._space), Address(start + size - 1, self._space))
        return found

    @property
    def _inner(self) -> AddressSet:
        return self._set((block.start, block.size) for block in self._api.getMemoryBlocks())

    def __iter__(self) -> Iterator[AddressRange]:
        return iter(self._inner)

    def getBlocks(self) -> list[MemoryBlock]:
        blocks = self._api.getMemoryBlocks()
        return [MemoryBlock(block, self._space, self._api) for block in blocks]

    def getBlock(self, place: int | str) -> MemoryBlock | None:
        """The block that holds an address, or the block of that name."""
        block = self._api.getMemoryBlock(place)
        return None if block is None else MemoryBlock(block, self._space, self._api)

    def getSize(self) -> int:
        return sum(block.size for block in self._api.getMemoryBlocks())

    def getExecuteSet(self) -> AddressSet:
        blocks = self._api.getMemoryBlocks()
        return self._set((block.start, block.size) for block in blocks if block.executable)

    def getLoadedAndInitializedAddressSet(self) -> AddressSet:
        blocks = self._api.getMemoryBlocks()
        return self._set((block.start, block.file_size) for block in blocks)

    # `ouro` loads every block it has.
    getAllInitializedAddressSet = getLoadedAndInitializedAddressSet

    def _number(self, address: int, length: int, bigEndian: bool | None) -> int:
        order = None if bigEndian is None else "big" if bigEndian else "little"
        return signed(self._api._number(address, length, order), 8 * length)

    def getByte(self, address: int) -> int:
        return signed(self._api.getByte(address), 8)

    def getShort(self, address: int, bigEndian: bool | None = None) -> int:
        return self._number(address, 2, bigEndian)

    def getInt(self, address: int, bigEndian: bool | None = None) -> int:
        return self._number(address, 4, bigEndian)

    def getLong(self, address: int, bigEndian: bool | None = None) -> int:
        return self._number(address, 8, bigEndian)

    def getBytes(
        self, address: int, dest: bytearray, dIndex: int = 0, size: int | None = None
    ) -> JInt:
        """Fills `dest` from `dIndex` with up to `size` bytes from `address`, from blocks with
        bytes that follow one another, as Ghidra's `Memory.getBytes` does; the count read."""
        size = len(dest) if size is None else size
        if size <= 0:
            return JInt(0)
        data = self._api._run(address, size)
        _within(dest, dIndex, size)
        _fill(dest, dIndex, data)
        return JInt(len(data))

    def setBytes(self, address: int, source: Any, sIndex: int = 0, size: int | None = None) -> None:
        size = len(source) if size is None else size
        self._api.setBytes(address, _part(source, sIndex, size))

    def setByte(self, address: int, value: int) -> None:
        self._api.setByte(address, value)

    def toString(self) -> str:
        blocks = self.getBlocks()
        if not blocks:
            return "[empty]\n"
        return "".join(f"[{block.getStart()}, {block.getEnd()}] " for block in blocks)

    __str__ = toString
    __repr__ = toString
