"""Ghidra's addresses, for scripts: `Address`, a subclass of `int` that also answers as Ghidra's
does in the program's address space, the ranges and sets of them, and what makes one from text.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterator
from typing import Any, overload

from ouroboros.api import java
from ouroboros.api.ghidra.beans import LONG, Bean
from ouroboros.api.ghidra.errors import (
    AddressFormatException,
    AddressOutOfBoundsException,
    AddressOverflowException,
)
from ouroboros.api.ghidra.offsets import java_long, parse_offset, space_offset
from ouroboros.api.java import IllegalArgumentException
from ouroboros.api.java_collections import JavaIterator
from ouroboros.sleigh.language import Space


class AddressSpace(
    Bean,
    java="ghidra.program.model.address.AddressSpace",
    interface=True,
    impl="ghidra.program.model.address.GenericAddressSpace",
):
    """An address space of the program's language, as Ghidra's `AddressSpace` answers.
    `ouro` reads memory in the language's default space only."""

    __slots__ = ("space",)

    def __init__(self, space: Space) -> None:
        self.space = space

    def getType(self) -> int:
        """Ghidra's kind of space: constant (0), memory (1), temporary (3), register (4) or
        other (7). The register space is the one named so."""
        if self.space.name == "register":
            return 4
        return {"const": 0, "unique": 3, "other": 7}.get(self.space.kind, 1)

    def getName(self) -> str:
        return self.space.name

    def getSize(self) -> int:
        """The size of an address, in bits."""
        return 8 * self.space.size

    def getPointerSize(self) -> int:
        return self.space.size

    def getAddressableUnitSize(self) -> int:
        return 1

    def getSpaceID(self) -> int:
        """Ghidra's number for the space: its index in the language, the size of its
        addresses and its kind."""
        size = {8: 0, 16: 1, 32: 2, 64: 3}.get(self.getSize(), 7)
        return self.space.index << 7 | size << 4 | self.getType()

    def hashCode(self) -> int:
        # Ghidra's: the hash of its name, with its kind mixed in.
        return java.java_hash(self.getName()) ^ self.getType()

    def getMinAddress(self) -> Address:
        return Address(0, self)

    def getMaxAddress(self) -> Address:
        return Address(self.space.mask, self)

    @overload
    def getAddress(self, offset: int) -> Address: ...
    @overload
    def getAddress(self, offset: str) -> Address | None: ...
    def getAddress(self, offset: int | str) -> Address | None:
        """The address at `offset`, or written as `text` (`10000`, `0x10000` or
        `ram:10000`): None for text that names another space. A negative offset is
        a Java `long`, taken back from sign extension as Ghidra takes it."""
        if isinstance(offset, str):
            found = parse_offset(offset, self.space)
            return None if found is None else Address(found, self)
        return Address(space_offset(self.space, offset), self)

    def truncateOffset(self, offset: int) -> int:
        """`offset` cut to the bits of an address, as a Java `long`."""
        return java_long(offset & self.space.mask)

    def isMemorySpace(self) -> bool:
        return self.getType() in (1, 7)

    def isLoadedMemorySpace(self) -> bool:
        return self.getType() == 1

    def isNonLoadedMemorySpace(self) -> bool:
        return self.getType() == 7

    def isStackSpace(self) -> bool:
        return False

    def isRegisterSpace(self) -> bool:
        return self.getType() == 4

    def isConstantSpace(self) -> bool:
        return self.getType() == 0

    def isUniqueSpace(self) -> bool:
        return self.getType() == 3

    def showSpaceName(self) -> bool:
        return self.getType() != 1

    def isOverlaySpace(self) -> bool:
        return False

    def isExternalSpace(self) -> bool:
        return False

    def hasSignedOffset(self) -> bool:
        return self.getType() == 0

    def toString(self) -> str:
        return f"{self.space.name}:"

    __str__ = toString
    __repr__ = toString

    def __eq__(self, other: object) -> bool:
        # By size and name, as Ghidra's are: two programs' `ram` of one size are one.
        same = (self.getName(), self.getSize())
        return isinstance(other, AddressSpace) and (other.getName(), other.getSize()) == same

    def __hash__(self) -> int:
        return hash(self.space.name)


class Address(
    int,
    Bean,
    java="ghidra.program.model.address.Address",
    interface=True,
    impl="ghidra.program.model.address.GenericAddress",
):
    """An address of the program's memory: the number it is, and Ghidra's `Address` for
    a script. `+` and `-` give plain numbers, as for any number; `add` and `subtract` give
    addresses and are refused past either end of the space, as in Ghidra."""

    space: AddressSpace

    def __new__(cls, offset: int, space: AddressSpace) -> Address:
        address = super().__new__(cls, offset)
        address.space = space
        return address

    def _at(self, offset: int) -> Address:
        return Address(offset, self.space)

    def getOffset(self) -> int:
        """The offset as a Java `long`: past 2**63 it is negative, as in Ghidra."""
        return java_long(self)

    def getUnsignedOffset(self) -> int:
        """The offset as Ghidra gives it for a space whose offsets are not signed: a Java
        `long`, as `getOffset` is."""
        return java_long(self)

    def getAddressableWordOffset(self) -> int:
        return java_long(self)

    def getAddressSpace(self) -> AddressSpace:
        return self.space

    def hashCode(self) -> int:
        # Ghidra's: the space's hash shifted up, over both halves of the offset. Python's
        # `hash` stays the number's, as an address is equal to its number.
        return java.cast(self.space.hashCode() << 16 ^ (self >> 32) ^ self, 32)

    def getSize(self) -> int:
        return self.space.getSize()

    def getPhysicalAddress(self) -> Address:
        return self

    def getNewAddress(self, offset: int) -> Address:
        return self.space.getAddress(offset)

    def addNoWrap(self, displacement: int) -> Address:
        if displacement < 0:
            return self.subtractNoWrap(-displacement)
        size = 1 << self.space.getSize()
        if size < LONG and displacement > size:
            raise AddressOverflowException(f"Address Overflow in add: {self} + 0x{displacement:x}")
        if self + displacement > self.space.space.mask:
            raise AddressOverflowException(f"Address Overflow in add: {self} 0x{displacement:x}")
        return self._at(self + displacement)

    def subtractNoWrap(self, displacement: int) -> Address:
        if displacement < 0:
            if displacement == -(1 << 63):
                raise AddressOverflowException(
                    f"Address Overflow in subtract: {self} - 0x{displacement % LONG:x}"
                )
            return self.addNoWrap(-displacement)
        if self - displacement < 0:
            raise AddressOverflowException(
                f"Address Overflow in subtract: {self} - 0x{displacement:x}"
            )
        return self._at(self - displacement)

    def add(self, displacement: int) -> Address:
        try:
            return self.addNoWrap(displacement)
        except AddressOverflowException as error:
            raise AddressOutOfBoundsException(error.getMessage()) from None

    def subtract(self, other: int) -> Any:
        """The distance to another address, as a Java `long`; or the address `other` bytes
        before this one."""
        if isinstance(other, Address):
            return java_long(self - other)
        try:
            return self.subtractNoWrap(other)
        except AddressOverflowException as error:
            raise AddressOutOfBoundsException(error.getMessage()) from None

    def addWrap(self, displacement: int) -> Address:
        return self._at((self + displacement) & self.space.space.mask)

    def subtractWrap(self, displacement: int) -> Address:
        return self._at((self - displacement) & self.space.space.mask)

    addWrapSpace = addWrap
    subtractWrapSpace = subtractWrap

    def next(self) -> Address | None:
        return None if self == self.space.space.mask else self._at(self + 1)

    def previous(self) -> Address | None:
        return None if self == 0 else self._at(self - 1)

    def isSuccessor(self, other: Address) -> bool:
        return self.hasSameAddressSpace(other) and other == self + 1

    def compareTo(self, other: Address) -> int:
        return (self > other) - (self < other)

    def equals(self, other: object) -> bool:
        return (
            isinstance(other, Address) and int(self) == int(other) and (other.space == self.space)
        )

    def hasSameAddressSpace(self, other: Address) -> bool:
        return other.space == self.space

    def isMemoryAddress(self) -> bool:
        return self.space.isMemorySpace()

    def isLoadedMemoryAddress(self) -> bool:
        return self.space.isLoadedMemorySpace()

    def isNonLoadedMemoryAddress(self) -> bool:
        return self.space.isNonLoadedMemorySpace()

    def isStackAddress(self) -> bool:
        return False

    def isRegisterAddress(self) -> bool:
        return self.space.isRegisterSpace()

    def isConstantAddress(self) -> bool:
        return self.space.isConstantSpace()

    def isUniqueAddress(self) -> bool:
        return self.space.isUniqueSpace()

    def isExternalAddress(self) -> bool:
        return False

    def isVariableAddress(self) -> bool:
        return False

    def toString(self, first: bool | str | None = None, digits: bool | int = 8) -> str:
        """As Ghidra writes the address: `toString()`, `toString(prefix)`,
        `toString(showSpace)`, `toString(showSpace, pad)` or `toString(showSpace, digits)`.
        The space is shown, unless asked otherwise, for any but memory."""
        if isinstance(first, str):
            return first + self.toString(not first and self.space.showSpaceName())
        if first is None:
            first = self.space.showSpaceName()
        if isinstance(digits, bool):
            digits = 16 if digits else 8
        width = min(digits, (self.space.getSize() - 1) // 4 + 1)
        shown = str(self.space) if first else ""
        return f"{shown}{int(self):0{width}x}"

    def __str__(self) -> str:
        return self.toString()

    __repr__ = __str__


class AddressRange(
    Bean,
    java="ghidra.program.model.address.AddressRange",
    interface=True,
    impl="ghidra.program.model.address.AddressRangeImpl",
):
    """The addresses from one to another, both in, as Ghidra's `AddressRange` is."""

    __slots__ = ("high", "low")

    def __init__(self, low: Address, high: Address) -> None:
        if high < low:
            low, high = high, low
        self.low, self.high = low, high

    def getMinAddress(self) -> Address:
        return self.low

    def getMaxAddress(self) -> Address:
        return self.high

    def getLength(self) -> int:
        """How many addresses the range holds, as a Java `long`: 0 for a whole space of 64
        bits."""
        return java_long(self.high - self.low + 1)

    def getBigLength(self) -> int:
        return self.high - self.low + 1

    def getAddressSpace(self) -> AddressSpace:
        return self.low.space

    def contains(self, address: int) -> bool:
        return self.low <= address <= self.high

    def intersects(self, other: AddressRange | int, high: int | None = None) -> bool:
        low = other.low if isinstance(other, AddressRange) else other
        high = other.high if isinstance(other, AddressRange) else high
        return low is not None and high is not None and low <= self.high and self.low <= high

    def compareTo(self, other: AddressRange | Address) -> int:
        """Against a range, by the lowest addresses and then the highest; against an address,
        -1 for a range below it, 1 for one above it and 0 for one that holds it."""
        if isinstance(other, Address):
            return -1 if self.high < other else 1 if self.low > other else 0
        return self.low.compareTo(other.low) or self.high.compareTo(other.high)

    def iterator(self) -> JavaIterator:
        return JavaIterator(self.low._at(offset) for offset in range(self.low, self.high + 1))

    __iter__ = iterator

    def equals(self, other: object) -> bool:
        return self == other

    def __eq__(self, other: object) -> bool:
        return isinstance(other, AddressRange) and (other.low, other.high) == (
            self.low,
            self.high,
        )

    def __hash__(self) -> int:
        return hash((int(self.low), int(self.high)))

    def toString(self) -> str:
        return f"[{self.low}, {self.high}]"

    __str__ = toString
    __repr__ = toString


# What Ghidra says of two ends of a range the wrong way round.
ORDERED = "Start address must be less than or equal to end address:  Start {low}   end = {high}"


class AddressSet(Bean, java="ghidra.program.model.address.AddressSet"):
    """A set of addresses, kept as ranges in order with none touching another, as Ghidra's
    `AddressSet` keeps it. It is made empty, of one address, of the addresses from one to
    another, or of a range or another set."""

    __slots__ = ("_highs", "_lows")

    def __init__(self, *what: Any) -> None:
        self._lows: list[Address] = []
        self._highs: list[Address] = []
        if what and hasattr(what[0], "getMemory"):
            what = what[1:]  # Ghidra's `AddressSet(program, start, end)`.
        if what:
            self.add(*what)

    @staticmethod
    def _ranges(what: tuple[Any, ...], refusal: str = "") -> list[tuple[Address, Address]]:
        """The ranges of one address, of two that end a range, of a range or of a set. Two
        ends the wrong way round are refused with `refusal`, when there is one."""
        if len(what) == 2:
            low, high = what
            if refusal and low > high:
                raise IllegalArgumentException(refusal.format(low=low, high=high))
            return [(low, high)]
        (one,) = what
        if isinstance(one, AddressSet):
            return list(zip(one._lows, one._highs, strict=True))
        if isinstance(one, AddressRange):
            return [(one.low, one.high)]
        return [(one, one)]

    def add(self, *what: Any) -> AddressSet:
        for low, high in self._ranges(what, ORDERED):
            self._add(low, high)
        return self

    def addRange(self, low: Address, high: Address) -> None:
        self.add(low, high)

    def _add(self, low: Address, high: Address) -> None:
        # Every range that touches the new one is taken into it.
        first = bisect.bisect_left(self._highs, low - 1)
        last = bisect.bisect_right(self._lows, high + 1)
        if first < last:
            low = min(low, self._lows[first])
            high = max(high, self._highs[last - 1])
        self._lows[first:last] = [low]
        self._highs[first:last] = [high]

    def delete(self, *what: Any) -> AddressSet:
        refusal = "Start address ({low}) is greater than end address ({high})"
        for low, high in self._ranges(what, refusal):
            self._delete(low, high)
        return self

    def deleteRange(self, low: Address, high: Address) -> None:
        self.delete(low, high)

    def _delete(self, low: Address, high: Address) -> None:
        first = bisect.bisect_left(self._highs, low)
        last = bisect.bisect_right(self._lows, high)
        kept: list[tuple[Address, Address]] = []
        for start, stop in zip(self._lows[first:last], self._highs[first:last], strict=True):
            if start < low:
                kept.append((start, low._at(low - 1)))
            if stop > high:
                kept.append((high._at(high + 1), stop))
        self._lows[first:last] = [start for start, _ in kept]
        self._highs[first:last] = [stop for _, stop in kept]

    def clear(self) -> None:
        self._lows.clear()
        self._highs.clear()

    def contains(self, *what: Any) -> bool:
        for low, high in self._ranges(what, ORDERED):
            index = bisect.bisect_right(self._lows, low) - 1
            if index < 0 or self._highs[index] < high:
                return False
        return True

    def intersects(self, *what: Any) -> bool:
        # Two ends the wrong way round meet the set where one of its ranges holds both, as
        # in Ghidra.
        for low, high in self._ranges(what):
            index = bisect.bisect_left(self._highs, low)
            if index < len(self._lows) and self._lows[index] <= high:
                return True
        return False

    def isEmpty(self) -> bool:
        return not self._lows

    def getMinAddress(self) -> Address | None:
        return self._lows[0] if self._lows else None

    def getMaxAddress(self) -> Address | None:
        return self._highs[-1] if self._highs else None

    def getNumAddresses(self) -> int:
        """How many addresses the set holds, as a Java `long`."""
        ranges = zip(self._lows, self._highs, strict=True)
        return java_long(sum(high - low + 1 for low, high in ranges))

    def getNumAddressRanges(self) -> int:
        return len(self._lows)

    def _list(self) -> list[AddressRange]:
        return [AddressRange(low, high) for low, high in zip(self._lows, self._highs, strict=True)]

    def getAddressRanges(self, first: bool | Address = True, forward: bool = True) -> JavaIterator:
        """The ranges in order, or from the one that holds or follows `start`."""
        ranges = self._list()
        if isinstance(first, Address):
            ranges = [one for one in ranges if one.high >= first]
            if not forward:
                ranges = [one for one in self._list() if one.low <= first][::-1]
        elif not first:
            ranges.reverse()
        return JavaIterator(ranges)

    iterator = getAddressRanges

    def __iter__(self) -> Iterator[AddressRange]:
        return self.getAddressRanges(True)

    def getAddresses(self, first: bool | Address = True, forward: bool = True) -> JavaIterator:
        """Each address of the set in order, or from `start` on."""
        start = first if isinstance(first, Address) else None
        ahead = forward if start is not None else bool(first)

        def walk() -> Iterator[Address]:
            for one in self._list() if ahead else self._list()[::-1]:
                low = max(one.low, start) if start is not None and ahead else one.low
                high = min(one.high, start) if start is not None and not ahead else one.high
                offsets = range(low, high + 1)
                yield from map(one.low._at, offsets if ahead else reversed(offsets))

        return JavaIterator(walk())

    def getFirstRange(self) -> AddressRange | None:
        return AddressRange(self._lows[0], self._highs[0]) if self._lows else None

    def getLastRange(self) -> AddressRange | None:
        return AddressRange(self._lows[-1], self._highs[-1]) if self._lows else None

    def getRangeContaining(self, address: int) -> AddressRange | None:
        index = bisect.bisect_right(self._lows, address) - 1
        if index < 0 or self._highs[index] < address:
            return None
        return AddressRange(self._lows[index], self._highs[index])

    def union(self, other: AddressSet) -> AddressSet:
        return AddressSet(self).add(other)

    def subtract(self, other: AddressSet) -> AddressSet:
        return AddressSet(self).delete(other)

    def intersect(self, other: AddressSet) -> AddressSet:
        return self.subtract(self.subtract(other))

    def intersectRange(self, low: Address, high: Address) -> AddressSet:
        return self.intersect(AddressSet(low, high))

    def xor(self, other: AddressSet) -> AddressSet:
        return self.union(other).subtract(self.intersect(other))

    def hasSameAddresses(self, other: AddressSet) -> bool:
        return (self._lows, self._highs) == (other._lows, other._highs)

    def equals(self, other: object) -> bool:
        return self == other

    def __eq__(self, other: object) -> bool:
        return isinstance(other, AddressSet) and self.hasSameAddresses(other)

    def toString(self) -> str:
        if not self._lows:
            return "[empty]\n"
        return "[" + " ".join(str(one) for one in self._list()) + "]"

    __str__ = toString
    __repr__ = toString


class AddressFactory(
    Bean,
    java="ghidra.program.model.address.AddressFactory",
    interface=True,
    impl="ghidra.program.database.ProgramAddressFactory",
):
    """The program's address spaces, and addresses made from text, as Ghidra's
    `AddressFactory` gives them; `ouro` has one space for memory."""

    __slots__ = ("space",)

    def __init__(self, space: AddressSpace) -> None:
        self.space = space

    def getDefaultAddressSpace(self) -> AddressSpace:
        return self.space

    def getAddressSpace(self, name: str) -> AddressSpace | None:
        return self.space if name == self.space.getName() else None

    def getAddressSpaces(self) -> list[AddressSpace]:
        return [self.space]

    getAllAddressSpaces = getAddressSpaces
    getPhysicalSpaces = getAddressSpaces

    def getNumAddressSpaces(self) -> int:
        return 1

    def getAddress(self, text: str) -> Address | None:
        try:
            return self.space.getAddress(text)
        except AddressFormatException:
            return None

    def isValidAddress(self, address: object) -> bool:
        return isinstance(address, Address) and address.space == self.space

    def getAddressSet(self, low: Address | None = None, high: Address | None = None) -> AddressSet:
        if low is None or high is None:
            return AddressSet(self.space.getMinAddress(), self.space.getMaxAddress())
        return AddressSet(low, high)
