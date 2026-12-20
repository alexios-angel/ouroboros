"""Ghidra's objects, made of `ouro`'s model, for scripts.

Ghidra's flat interface hands a script Java objects, and the script asks them for what
they hold: `getFunctionAt(address).getEntryPoint().getOffset()`, or, with the beans of
PyGhidra, `function.entryPoint.offset`. `api/flat.py` keeps `ouro`'s model in records and
plain numbers; this module gives a script those as Ghidra's objects:

- an address is a number (`Address`, a subclass of `int`) that also answers as Ghidra's
  `Address` does, in the program's address space (`AddressSpace`);
- `AddressSet` and `AddressRange` are Ghidra's sets and ranges of addresses, and
  `AddressFactory` makes addresses from text;
- `Program`, `Memory` and `MemoryBlock` answer as Ghidra's do, over `api/flat.py`'s
  `Program` and the records it gives;
- each object answers `x.foo` with `x.getFoo()` or `x.isFoo()`, as PyGhidra's beans do,
  and an iterator answers `hasNext` and `next` as well as Python's `for`;
- `Objects` gives a script the flat interface's methods with these in and out, and numbers
  read from memory signed, as Java reads them; `importable` lets the script import the
  classes from Ghidra's packages.

What Ghidra's objects do that `ouro`'s model has nothing for is not here: a script that
asks for it gets an `AttributeError` or an `ImportError` that names it.
"""

from __future__ import annotations

import bisect
import decimal
import enum
import functools
import itertools
import json
import keyword
import math
import struct
import sys
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from types import ModuleType
from typing import TYPE_CHECKING, Any, ClassVar, overload

from lark import Token, Tree
from lark.exceptions import LarkError

from ouroboros.api import flat, java, jpype, references
from ouroboros.api.flat import (
    AddressFormatException,
    AddressOutOfBoundsException,
    AddressOverflowException,
    DuplicateNameException,
    InvalidInputException,
    MemoryAccessException,
    MemoryConflictException,
    _long,
    parse_offset,
    space_offset,
)
from ouroboros.api.java import (
    ArithmeticException,
    ByteArray,
    ConcurrentModificationException,
    IllegalArgumentException,
    IllegalStateException,
    IndexOutOfBoundsException,
    IOException,
    JavaIterator,
    JInt,
    Object,
    UnsupportedOperationException,
)
from ouroboros.api.references import OperandType, RefType
from ouroboros.core.grammar import Grammar
from ouroboros.db.program import Function as FunctionRecord
from ouroboros.db.program import InstructionRow, Segment
from ouroboros.sleigh import decoder
from ouroboros.sleigh.types import BRANCH, CALL, CBRANCH, CONST_SPACE, LOAD, OPCODES, STORE

if TYPE_CHECKING:
    from ouroboros.sleigh.language import Space
    from ouroboros.sleigh.types import RawPcodeOp
    from ouroboros.sleigh.types import Varnode as Place

LONG = 1 << 64


def bean(name: str) -> str:
    """What follows `get`, `is` or `set` in the name of the method a bean stands for:
    `EntryPoint` for `entryPoint`, and `Global` for `global_`, as JPype writes a name that
    Python keeps for itself."""
    if name.endswith("_") and keyword.iskeyword(name[:-1]):
        name = name[:-1]
    return name[:1].upper() + name[1:]


def no_attribute(owner: Object, name: str) -> AttributeError:
    """What JPype says of a name that a Java object has nothing for."""
    return AttributeError(f"'{type(owner).java_impl}' object has no attribute '{name}'")


class Bean(Object):
    """Gives `x.foo` for `x.getFoo()` or `x.isFoo()`, and `x.foo = value` for
    `x.setFoo(value)`, as PyGhidra's beans do."""

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        if name[:1].islower():
            for prefix in ("get", "is"):
                method = getattr(type(self), prefix + bean(name), None)
                if callable(method):
                    return method(self)
        raise no_attribute(self, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setter = getattr(type(self), "set" + bean(name), None) if name[:1].islower() else None
        if setter is None:
            object.__setattr__(self, name, value)
        else:
            setter(self, value)


class Wrapper(Bean):
    """One of `ouro`'s records or objects as Ghidra's object: what this has no getter for is
    read through to what it wraps, a field (`function.entry`) or a getter of its own."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return super().__getattr__(name)
        except AttributeError:
            pass
        inner = self._inner
        if hasattr(inner, name):
            return getattr(inner, name)
        for prefix in ("get", "is"):
            method = getattr(inner, prefix + bean(name), None)
            if callable(method):
                return method()
        raise no_attribute(self, name)


class JavaSet(set):
    """A set as a script sees Java's: written `[a, b]`, with Java's `size`, `isEmpty` and
    `contains`. Java walks a `HashSet` in the order of its hashes, which this does not
    keep."""

    def __str__(self) -> str:
        return "[" + ", ".join(map(str, self)) + "]"

    __repr__ = __str__

    def size(self) -> int:
        return len(self)

    def isEmpty(self) -> bool:
        return not self

    def contains(self, item: object) -> bool:
        return item in self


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
        return _long(offset & self.space.mask)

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
        return _long(self)

    def getUnsignedOffset(self) -> int:
        """The offset as Ghidra gives it for a space whose offsets are not signed: a Java
        `long`, as `getOffset` is."""
        return _long(self)

    def getAddressableWordOffset(self) -> int:
        return _long(self)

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
            return _long(self - other)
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
        return _long(self.high - self.low + 1)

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
        return _long(sum(high - low + 1 for low, high in ranges))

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
                offsets = range(one.low, one.high + 1)
                for offset in offsets if ahead else reversed(offsets):
                    if start is None or (offset >= start if ahead else offset <= start):
                        yield one.low._at(offset)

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


def _signed(value: int, bits: int) -> int:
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
        return _signed(self._api._number(address, length, order), 8 * length)

    def getByte(self, address: int) -> int:
        return _signed(self._api.getByte(address), 8)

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


class CompilerSpec(
    Bean,
    java="ghidra.program.model.lang.CompilerSpec",
    interface=True,
    impl="ghidra.program.database.ProgramCompilerSpec",
):
    """The convention a program was compiled with, as Ghidra's `CompilerSpec` names it."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    def getCompilerSpecID(self) -> str:
        return self.name


# The names Ghidra's loaders give the formats they read, by `ouro`'s names for them.
FORMATS = {
    "raw": "Raw Binary",
    "elf": "Executable and Linking Format (ELF)",
    "pe": "Portable Executable (PE)",
    "macho": "Mac OS X Mach-O",
    "ihex": "Intel Hex",
    "srec": "Motorola Hex",
    "class": "Java Class File",
}


class Program(
    Wrapper,
    java="ghidra.program.model.listing.Program",
    interface=True,
    impl="ghidra.program.database.ProgramDB",
):
    """The program a script works on, as Ghidra's `Program` answers. Everything else is
    read through to `api/flat.py`'s `Program` (`getName`, `analysis`)."""

    _inner: flat.Program
    # The names of two of its lists of options.
    PROGRAM_INFO: ClassVar[str] = "Program Information"
    ANALYSIS_PROPERTIES: ClassVar[str] = "Analyzers"

    def __init__(self, program: flat.Program) -> None:
        super().__init__(program)
        language = program.api.analysis.language
        self._spaces = [AddressSpace(space) for space in language.spaces]
        self._space = self._spaces[language.default_space.index]

    def getLanguage(self) -> Language:
        return Language(self)

    def _register(self, name: str) -> Register | None:
        found = self._inner.api.analysis.language.register_named(name)
        if found is None:
            return None
        named, space, offset, size = found
        return Register(named, Address(offset, self._spaces[space]), size)

    def _register_at(self, space: int, offset: int, size: int) -> Register | None:
        """The register Ghidra's language gives for `size` bytes at `offset` of a space."""
        found = self._inner.api.analysis.language.register_holding(space, offset, size)
        if found is None:
            return None
        return Register(found[0], Address(found[1], self._spaces[space]), found[2])

    def getExecutableFormat(self) -> str:
        made = self._inner.getExecutableFormat()
        return FORMATS.get(made, made)

    def getCompilerSpec(self) -> CompilerSpec:
        return CompilerSpec(self._inner.getCompiler())

    def isClosed(self) -> bool:
        return self._inner.api.program.closed

    def getImageBase(self) -> Address:
        return Address(self._inner.getImageBase(), self._space)

    def getMinAddress(self) -> Address:
        return Address(self._inner.getMinAddress(), self._space)

    def getMaxAddress(self) -> Address:
        return Address(self._inner.getMaxAddress(), self._space)

    def getAddressFactory(self) -> AddressFactory:
        return AddressFactory(self._space)

    def getMemory(self) -> Memory:
        return Memory(self._inner.api, self._space)

    def getFunctionManager(self) -> FunctionManager:
        return FunctionManager(self)

    def getSymbolTable(self) -> SymbolTable:
        return SymbolTable(self)

    def getReferenceManager(self) -> ReferenceManager:
        return ReferenceManager(self)

    def getListing(self) -> Listing:
        return Listing(self)

    def getGlobalNamespace(self) -> Namespace:
        return GLOBAL

    def toString(self) -> str:
        return f"{self._inner.getName()} - .ProgramDB"

    __str__ = toString

    # What PyGhidra's functions for projects opened it with (`api/project.py`)

    def getDomainFile(self) -> Any:
        """The program of the project it is saved as, else the file Ghidra gives a program
        not saved yet."""
        opened = self._inner.opened
        if opened is not None and opened.file is not None:
            return opened.file
        if self._inner.file is None:
            raise UnsupportedOperationException(
                "ouro knows the file of a program only where a project or a load opened it"
            )
        return self._inner.file

    def isUsedBy(self, consumer: object) -> bool:
        opened = self._inner.opened
        return opened is not None and consumer in opened.consumers

    def release(self, consumer: object) -> None:
        """`consumer` is done with the program, which is closed when the last of them is."""
        opened = self._inner.opened
        if opened is None or consumer not in opened.consumers:
            raise IllegalArgumentException(
                f"Attempted to release domain object with unknown consumer: {consumer}"
            )
        opened.release(consumer)

    def canSave(self) -> bool:
        opened = self._inner.opened
        return opened is not None and opened.file is not None and not opened.file.isReadOnly()

    def save(self, comment: str, monitor: object = None) -> None:
        """Write what was done to the program over the project's file it is saved as."""
        opened = self._inner.opened
        if opened is None or not self.canSave():
            raise ReadOnlyException("File is read-only")
        if self._inner.transactions:
            raise IOException("Unable to lock due to active transaction")
        opened.save()

    def getOptions(self, name: str) -> Options:
        return Options(self, name)


class ReadOnlyException(IOException, java="ghidra.util.ReadOnlyException"):
    """A program that cannot be saved, as Ghidra says it."""


def _analysed(program: Program) -> bool:
    """Whether the analysis has worked on the program."""
    found = program._inner.database.execute(
        "SELECT 1 FROM meta WHERE key LIKE 'seeded.%' LIMIT 1"
    ).fetchone()
    return found is not None


# What Ghidra's options of a program's information hold that `ouro` knows, by their names.
INFORMATION: dict[str, Callable[[Program], object]] = {
    "Executable Format": lambda program: program.getExecutableFormat(),
    "Executable Location": lambda program: program._inner.getExecutablePath(),
    "Executable MD5": lambda program: program._inner.getExecutableMD5(),
    "Executable SHA256": lambda program: program._inner.getExecutableSHA256(),
    "Analyzed": _analysed,
}


class Options(
    Bean,
    java="ghidra.framework.options.Options",
    interface=True,
    impl="ghidra.framework.options.SubOptions",
):
    """One list of a program's options, by its name, as Ghidra's `Options` answers. What is
    set is kept in the program; the list of the program's information holds what `ouro`
    knows of it as well (`INFORMATION`). An option set for an analyzer of Ghidra's is kept,
    and changes nothing `ouro` does."""

    def __init__(self, program: Program, name: str) -> None:
        self._program = program
        self._name = name

    def _set(self) -> dict[str, Any]:
        text = self._program._inner.database.meta(f"options.{self._name}")
        return {} if text is None else json.loads(text)

    def _known(self) -> dict[str, Callable[[Program], object]]:
        return INFORMATION if self._name == Program.PROGRAM_INFO else {}

    def _get(self, name: str, default: Any) -> Any:
        values = self._set()
        if name in values:
            return values[name]
        known = self._known().get(name)
        return default if known is None else known(self._program)

    def _put(self, name: str, value: Any) -> None:
        values = self._set()
        values[name] = value
        database = self._program._inner.database
        database.set_meta(f"options.{self._name}", json.dumps(values))
        database.commit()

    def getName(self) -> str:
        return self._name

    def contains(self, name: str) -> bool:
        return name in self._set() or name in self._known()

    def getOptionNames(self) -> list[str]:
        return sorted({*self._set(), *self._known()})

    getString = _get
    getBoolean = _get
    getInt = _get
    getLong = _get
    getDouble = _get
    getFloat = _get
    getObject = _get
    setString = _put
    setBoolean = _put
    setInt = _put
    setLong = _put
    setDouble = _put
    setFloat = _put
    setObject = _put


class SourceType(enum.Enum):
    """Where a name came from, as Ghidra's `SourceType` has it: its words, how much it
    counts for against another, and the number Ghidra stores it as."""

    DEFAULT = ("Default", 1, 2)
    ANALYSIS = ("Analysis", 2, 0)
    AI = ("AI", 2, 4)
    IMPORTED = ("Imported", 3, 3)
    USER_DEFINED = ("User Defined", 4, 1)

    def __str__(self) -> str:
        return self.name

    __repr__ = __str__

    def getDisplayString(self) -> str:
        return self.value[0]


class Function(
    Wrapper,
    java="ghidra.program.model.listing.Function",
    interface=True,
    impl="ghidra.program.database.function.FunctionDB",
):
    """A function as Ghidra's `Function` answers. What may change of it (its name, its
    comment) is read when it is asked for, so a function renamed after it was found says
    so, as in Ghidra."""

    _inner: FunctionRecord

    def __init__(self, function: FunctionRecord, program: Program) -> None:
        super().__init__(function)
        self._program = program

    def _now(self) -> FunctionRecord:
        found = self._program._inner.database.function_at(self._inner.entry)
        return self._inner if found is None else found

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Function)
            and other._program._inner.database is self._program._inner.database
            and other._inner.entry == self._inner.entry
        )

    def __hash__(self) -> int:
        return hash(self._inner.entry)

    def _thunked(self) -> Function | None:
        """The function this one passes control straight on to (`SymbolTable.thunked` of
        `api/flat.py`)."""
        found = self._program._inner.api.symbols.thunked(self._inner.entry)
        return None if found is None else Function(found, self._program)

    def getName(self) -> str:
        """The function's name as Ghidra gives it (`SymbolTable.function_name` of
        `api/flat.py`): a thunk with no name of its own goes by the name of the function at
        the end of its chain."""
        return self._program._inner.api.symbols.function_name(self._now())

    def toString(self) -> str:
        return self.getName()

    __str__ = toString

    def isGlobal(self) -> bool:
        """A function is a namespace in Ghidra, of its parameters, locals and labels, and is
        not the global one (`Namespace.isGlobal`: its ID is not 0)."""
        return False

    def setName(self, name: str | None, source: SourceType) -> None:
        """Gives the function `name` as Ghidra renames a function's symbol
        (`SymbolTable.settled` of `api/flat.py`): no name, or the name Ghidra makes, is that
        name from `DEFAULT`, and `DEFAULT` gives any other name the analysis's; a name Ghidra
        refuses, or one a symbol there already has, is refused in its words."""
        table, entry = self._program._inner.api.symbols, self._inner.entry
        name, kept = table.settled(entry, name, source.name)
        if kept != "DEFAULT":
            flat.validate_name(name)
            if name == self.getName():
                return
            if table.symbol(name, entry) is not None:
                raise DuplicateNameException(
                    f"A symbol named {name} already exists at this address!"
                )
        table.rename_function(entry, name, kept)
        self._program._inner.database.commit()

    def getSymbol(self) -> Symbol | None:
        """The function's own symbol."""
        found = self._program._inner.api.symbols.own(self._inner.entry)
        return None if found is None else Symbol(found, self._program)

    def getEntryPoint(self) -> Address:
        return Address(self._inner.entry, self._program._space)

    def getBody(self) -> AddressSet:
        """The addresses of the function's code: those of its blocks, or its entry alone
        where it has none, as in Ghidra."""
        entry = self._inner.entry
        rows = self._program._inner.database.execute(
            "SELECT start, stop FROM blocks WHERE function = ? ORDER BY start", (entry,)
        ).fetchall()
        space = self._program._space
        body = AddressSet()
        for start, stop in rows or [(entry, entry + 1)]:
            body.add(Address(start, space), Address(stop - 1, space))
        return body

    def getProgram(self) -> Program:
        return self._program

    def isThunk(self) -> bool:
        return self._now().thunk is not None or self._thunked() is not None

    def getThunkedFunction(self, recursive: bool) -> Function | None:
        """The function this one passes control straight on to, if it is a thunk; with
        `recursive`, the last of a chain of thunks."""
        found, seen = self._thunked(), {self._inner.entry}
        while recursive and found is not None:
            seen.add(found._inner.entry)
            after = found._thunked()
            if after is None or after._inner.entry in seen:
                break
            found = after
        return found

    def hasNoReturn(self) -> bool:
        return bool(self._now().noreturn)

    def getCallingConventionName(self) -> str:
        return self._now().convention or "unknown"

    def getComment(self) -> str | None:
        """The function's comment, which is the plate comment at its entry, as in Ghidra."""
        return self._program._inner.api.getPlateComment(self._inner.entry)

    def setComment(self, comment: str | None) -> None:
        self._program._inner.api.setPlateComment(self._inner.entry, comment)

    def getRepeatableComment(self) -> str | None:
        return self._program._inner.api.getRepeatableComment(self._inner.entry)

    def setRepeatableComment(self, comment: str | None) -> None:
        self._program._inner.api.setRepeatableComment(self._inner.entry, comment)

    def getCalledFunctions(self, monitor: object = None) -> JavaSet:
        """The functions a call in this one's body goes to."""
        database = self._program._inner.database
        called = JavaSet()
        for low, high in zip(*(self.getBody()._lows, self.getBody()._highs), strict=True):
            for xref in database.xrefs_within(low, high + 1):
                callee = database.function_at(xref.target)
                if xref.kind == "call" and callee is not None:
                    called.add(Function(callee, self._program))
        return called

    def getCallingFunctions(self, monitor: object = None) -> JavaSet:
        """The functions whose bodies hold a call of this one."""
        api = self._program._inner.api
        calling = JavaSet()
        for xref in api.program.xrefs_to(self._inner.entry):
            caller = api.getFunctionContaining(xref.source)
            if xref.kind == "call" and caller is not None:
                calling.add(Function(caller, self._program))
        return calling


class FunctionManager(
    Wrapper,
    java="ghidra.program.model.listing.FunctionManager",
    interface=True,
    impl="ghidra.program.database.function.FunctionManagerDB",
):
    """The program's functions, as Ghidra's `FunctionManager` hands them out."""

    _inner: flat.FunctionManager

    def __init__(self, program: Program) -> None:
        super().__init__(flat.FunctionManager(program._inner.api))
        self._program = program

    def _function(self, found: FunctionRecord | None) -> Function | None:
        return None if found is None else Function(found, self._program)

    def getProgram(self) -> Program:
        return self._program

    def getFunctions(self, *where: Any) -> JavaIterator:
        """The functions in order of their entries, forward or back: all of them, those from
        an address on (back to it, going back), or those whose entries are in a set."""
        *place, forward = where
        found = self._inner.getFunctions(forward)
        if place and isinstance(place[0], AddressSet):
            found = (one for one in found if place[0].contains(self._entry(one)))
        elif place:
            start = place[0]
            found = (one for one in found if (one.entry >= start) == forward or one.entry == start)
        return JavaIterator(map(self._function, found))

    def _entry(self, function: FunctionRecord) -> Address:
        return Address(function.entry, self._program._space)

    def getFunctionsNoStubs(self, *where: Any) -> JavaIterator:
        """The functions `getFunctions` gives whose entries hold an instruction."""
        database = self._program._inner.database
        found = self.getFunctions(*where)
        return JavaIterator(one for one in found if database.instruction_at(one._inner.entry))

    def getExternalFunctions(self) -> JavaIterator:
        """None: `ouro` keeps what a program imports as imports, not as functions."""
        return JavaIterator(())

    def getFunctionAt(self, address: int) -> Function | None:
        return self._function(self._inner.getFunctionAt(address))

    def getFunctionContaining(self, address: int) -> Function | None:
        return self._function(self._inner.getFunctionContaining(address))

    def isInFunction(self, address: int) -> bool:
        return self.getFunctionContaining(address) is not None

    def removeFunction(self, address: int) -> bool:
        done = self._program._inner.api._remove_function(address)
        self._program._inner.database.commit()
        return done


class SymbolType(enum.Enum):
    """What a symbol is, as Ghidra's `SymbolType` has it, in its words. `ouro` keeps
    labels and functions; the others are there to be compared with."""

    LABEL = "Label"
    LIBRARY = "Library"
    NAMESPACE = "Namespace"
    CLASS = "Class"
    FUNCTION = "Function"
    PARAMETER = "Parameter"
    LOCAL_VAR = "Local Var"
    GLOBAL_VAR = "Global Register Var"
    GLOBAL = "Global"

    def __str__(self) -> str:
        return self.value

    __repr__ = __str__


class Namespace(
    Bean,
    java="ghidra.program.model.symbol.Namespace",
    interface=True,
    impl="ghidra.program.model.address.GlobalNamespace",
):
    """Ghidra's global namespace, the one namespace `ouro` has."""

    __slots__ = ()

    def getName(self, qualified: bool = False) -> str:
        return "Global"

    def getID(self) -> int:
        return 0

    def isGlobal(self) -> bool:
        return True

    def getParentNamespace(self) -> None:
        return None

    def toString(self) -> str:
        return "Global"

    __str__ = toString


GLOBAL = Namespace()


class Symbol(Wrapper, java="ghidra.program.model.symbol.Symbol", interface=True):
    """A label or a function's symbol as Ghidra's `Symbol` answers, or the symbol made for
    a place that keeps none (`isDynamic`). Every object of one symbol shares one cell
    (`flat.Held`), as each holder of Ghidra's has the one object its cache gives: what may
    change of it is read when it is asked for, and one that is deleted answers as it last
    stood. How symbols are kept is said by `api/flat.py`'s `SymbolTable`."""

    _inner: flat.Symbol

    def __init__(self, symbol: flat.Symbol, program: Program) -> None:
        super().__init__(symbol)
        self._program = program
        self._cell = self._table().hold(symbol)

    def _table(self) -> flat.SymbolTable:
        return self._program._inner.api.symbols

    def _made(self) -> flat.Held | None:
        """The cell of a made symbol that is not yet named."""
        return self._cell if self._cell.key is None else None

    def _now(self) -> flat.Symbol | None:
        """The symbol as it is now, or None once it is deleted."""
        return self._table().look(self._cell)

    def _current(self) -> flat.Symbol:
        """The symbol as it is now, or as it last stood where it is deleted. A made one is
        named as its place is now, deleted or not, as Ghidra names one."""
        if self._made() is not None:
            made = self._table().made(self._cell.address, held=True)
            assert made is not None
            return made
        return self._now() or self._cell.last or self._inner

    def _alive(self) -> flat.Symbol:
        """The symbol as it is now; one that is gone is refused, as Ghidra's `checkDeleted`
        refuses it, before anything changes."""
        now = self._now()
        if now is None:
            raise ConcurrentModificationException("Object has been deleted.")
        return now

    def _key(self) -> tuple[object, int]:
        """What makes the symbol one in its program, as Ghidra's ID does: a made one's is its
        place's."""
        return self._cell.key or ("made", self._cell.address)

    def __eq__(self, other: object) -> bool:
        """As Ghidra's `SymbolDB.equals`: one symbol of one program; else, of any programs, of
        one name, address and type, and both made or both kept, as their parent symbols are
        both none or both the global namespace's."""
        if not isinstance(other, Symbol):
            return False
        if (
            other._program._inner.database is self._program._inner.database
            and other._key() == self._key()
        ):
            return True
        mine, theirs = self.getAddress(), other.getAddress()
        return (
            self.getName() == other.getName()
            and (mine.getAddressSpace(), int(mine)) == (theirs.getAddressSpace(), int(theirs))
            and self.getSymbolType() == other.getSymbolType()
            and self.isDynamic() == other.isDynamic()
        )

    def __hash__(self) -> int:
        return hash(self._inner.address)

    def getName(self, qualified: bool = False) -> str:
        """The symbol's name; a function's symbol has the function's, as Ghidra names it
        (`SymbolTable.function_name`). Every symbol is in the global namespace, so its full
        name is its name."""
        return self._current().name

    def toString(self) -> str:
        return self.getName()

    __str__ = toString

    def getAddress(self) -> Address:
        return Address(self._inner.address, self._program._space)

    def getSymbolType(self) -> SymbolType:
        return SymbolType.FUNCTION if self._inner.function else SymbolType.LABEL

    def getClass(self) -> java.Class:
        kind = "FunctionSymbol" if self._inner.function else "CodeSymbol"
        return java.Class(f"ghidra.program.database.symbol.{kind}")

    def getSource(self) -> SourceType:
        return SourceType[self._current().source]

    def getPath(self) -> list[str]:
        return [self.getName()]

    def getParentNamespace(self) -> Namespace:
        return GLOBAL

    def getProgram(self) -> Program:
        return self._program

    def isPrimary(self) -> bool:
        return self._current().primary

    def isDynamic(self) -> bool:
        return self._made() is not None

    def isDeleted(self) -> bool:
        return self._now() is None

    def isGlobal(self) -> bool:
        return True

    def isExternal(self) -> bool:
        return False

    def isExternalEntryPoint(self) -> bool:
        return self._table().is_entry(self._inner.address)

    def setPrimary(self) -> bool:
        """Make a label its place's primary symbol (`SymbolTable.set_primary`); a function's
        is not made so, as Ghidra's `SymbolDB.setPrimary` makes none."""
        if self._inner.function:
            return False
        done = self._table().set_primary(self._alive())
        self._program._inner.database.commit()
        return done

    def setName(self, name: str | None, source: SourceType) -> None:
        """Rename the symbol: a function's as the function is renamed (`Function.setName`),
        a label as Ghidra renames one (`SymbolTable.rename_label`), and one made for a place
        becomes a label kept there, for each object of it."""
        now = self._alive()
        if now.function:
            function = self._program._inner.database.function_at(now.address)
            assert function is not None
            Function(function, self._program).setName(name, source)
            return
        self._table().keep(self._cell, self._table().rename_label(now, name, source.name))
        self._program._inner.database.commit()

    def delete(self) -> bool:
        """Delete the symbol: a function's takes the function with it; one made for a place
        is not deleted, and nothing is asked of the program, as it has no record."""
        if self._made() is not None:
            return False
        now = self._now()
        if now is None:
            return False
        if now.function:
            done = self._program._inner.api._remove_function(now.address)
        else:
            done = self._table().delete(now)
        self._program._inner.database.commit()
        return done


class SymbolTable(
    Wrapper,
    java="ghidra.program.model.symbol.SymbolTable",
    interface=True,
    impl="ghidra.program.database.symbol.SymbolManager",
):
    """The program's symbols, as Ghidra's `SymbolTable` hands them out; how they are kept
    is said by `api/flat.py`'s `SymbolTable`, which this wraps."""

    _inner: flat.SymbolTable

    def __init__(self, program: Program) -> None:
        super().__init__(program._inner.api.symbols)
        self._program = program

    def _symbol(self, found: flat.Symbol | None) -> Symbol | None:
        return None if found is None else Symbol(found, self._program)

    def _symbols(self, found: Iterable[flat.Symbol]) -> list[Symbol]:
        return [Symbol(one, self._program) for one in found]

    def _walk(self, where: tuple[Any, ...]) -> Iterator[flat.Symbol]:
        """The symbols from where a walk is asked to begin: `()`, `(forward)` or
        `(start, forward)`."""
        match where:
            case ():
                return self._inner.walk()
            case (bool() as forward,):
                return self._inner.walk(None, forward)
            case (int() as start, bool() as forward):
                return self._inner.walk(start, forward)
        raise TypeError(f"no walk of the symbol table begins at {where!r}")

    def getProgram(self) -> Program:
        return self._program

    def getSymbols(self, *where: Any) -> list[Symbol] | JavaIterator:
        """The symbols at an address, as a list; those with a name, as an iterator; those
        with a name in a namespace, as a list; or those of a namespace, or of the namespace
        with an ID, as an iterator. A number is an ID, as PyGhidra passes it to Java; only
        an `Address` is an address."""
        match where:
            case (Address() as address,):
                return self._symbols(self._inner.at(address))
            case (str() as name,):
                return JavaIterator(self._symbols(self._inner.named(name)))
            case (str() as name, namespace):
                flat.in_global(namespace)
                return self._symbols(self._inner.named_in(name))
            case (int() as ident,):
                return JavaIterator(self._symbols(self._inner.in_namespace(ident)))
            case (namespace,) if namespace is not None:
                flat.in_global(namespace)
                return JavaIterator(self._symbols(self._inner.in_namespace(0)))
        raise TypeError(f"no symbols are found by {where!r}")

    def getSymbolsAsIterator(self, address: int) -> JavaIterator:
        return JavaIterator(self._symbols(self._inner.at(address)))

    def getUserSymbols(self, address: int) -> list[Symbol]:
        """The symbols kept at `address`, of any source, in the order they were made; not the
        one made for a place, as Ghidra's `getUserSymbols` gives them."""
        return self._symbols(self._inner.kept(address))

    def getSymbol(self, name: str, address: int, namespace: object = None) -> Symbol | None:
        flat.in_global(namespace)
        return self._symbol(self._inner.symbol(name, address))

    def getGlobalSymbol(self, name: str, address: int) -> Symbol | None:
        return self._symbol(self._inner.symbol(name, address))

    def getGlobalSymbols(self, name: str) -> list[Symbol]:
        return self._symbols(self._inner.named_in(name))

    def getLabelOrFunctionSymbols(self, name: str, namespace: object = None) -> list[Symbol]:
        flat.in_global(namespace)
        return self._symbols(self._inner.named_in(name))

    def getPrimarySymbol(self, address: int) -> Symbol | None:
        return self._symbol(self._inner.primary(address))

    def getNumSymbols(self) -> int:
        return self._inner.count()

    def hasSymbol(self, address: int) -> bool:
        return self._inner.has(address)

    def getSymbolIterator(self, *where: Any) -> JavaIterator:
        return JavaIterator(map(self._symbol, self._walk(where)))

    def getPrimarySymbolIterator(self, *where: Any) -> JavaIterator:
        """The primary symbols kept, as Ghidra walks its index of them: `(forward)` over the
        memory, `(start, forward)` over the addresses from `start` to the program's last, so
        that going back begins at that last address, as in Ghidra, and `(set, forward)` over
        a set of addresses."""
        match where:
            case (bool() as forward,):
                within: AddressSet | Memory | None = self._program.getMemory()
                low, high = within.getMinAddress(), within.getMaxAddress()
            case (int() as low, bool() as forward):
                within, high = None, self._program.getMaxAddress()
            case (AddressSet() as within, bool() as forward):
                low, high = within.getMinAddress(), within.getMaxAddress()
            case _:
                raise TypeError(f"no walk of the primary symbols begins at {where!r}")
        if low is None or high is None:
            return JavaIterator([])
        walk = self._inner.walk(int(low) if forward else int(high), forward)
        inside = itertools.takewhile(
            lambda one: (one.address <= high) if forward else (one.address >= low), walk
        )
        return JavaIterator(
            self._symbol(one)
            for one in inside
            if one.primary and (within is None or within.contains(one.address))
        )

    def getAllSymbols(self, includeDynamic: bool) -> JavaIterator:
        walk = self._inner.walk_all() if includeDynamic else self._inner.walk()
        return JavaIterator(map(self._symbol, walk))

    def createLabel(self, address: int, name: str, *rest: Any) -> Symbol:
        """A label made as Ghidra's `createLabel` makes one (`SymbolTable.create_label`),
        from `(source)` or `(namespace, source)`."""
        match rest:
            case (SourceType() as source,):
                pass
            case (namespace, SourceType() as source):
                flat.in_global(namespace)
            case _:
                raise TypeError(f"no label is made from {rest!r}")
        made = self._inner.create_label(address, name, source.name)
        self._program._inner.database.commit()
        return Symbol(made, self._program)

    def removeSymbolSpecial(self, symbol: Symbol) -> bool:
        now = symbol._now()
        done = now is not None and self._inner.remove(now)
        self._program._inner.database.commit()
        return done

    def isExternalEntryPoint(self, address: int) -> bool:
        return self._inner.is_entry(address)

    def addExternalEntryPoint(self, address: int) -> None:
        self._program._inner.api.addEntryPoint(address)

    def removeExternalEntryPoint(self, address: int) -> None:
        self._program._inner.api.removeEntryPoint(address)

    def getExternalEntryPointIterator(self) -> JavaIterator:
        found = self._program._inner.database.entries()
        return JavaIterator(Address(address, self._program._space) for address, _ in found)


class _NoValue(Exception):
    """An expression Ghidra works out to nothing: `toAddr` gives None for it."""


# The text `toAddr` reads, as Ghidra's `AddressEvaluator` reads it: words joined by C's
# operators, by C's precedence, each from the left. A word is what lies between blanks and
# the characters of the operators, as Ghidra cuts the text; only a blank is a blank.
_EXPRESSION = Grammar(
    r"""
    ?start: or_
    ?or_: and_ | or_ OR and_ -> binary
    ?and_: bits_or | and_ AND bits_or -> binary
    ?bits_or: bits_xor | bits_or BITS_OR bits_xor -> binary
    ?bits_xor: bits_and | bits_xor BITS_XOR bits_and -> binary
    ?bits_and: equality | bits_and BITS_AND equality -> binary
    ?equality: order | equality (EQUAL | UNEQUAL) order -> binary
    ?order: shift | order (BELOW | ABOVE | TO | FROM) shift -> binary
    ?shift: sum | shift (LEFT | RIGHT) sum -> binary
    ?sum: product | sum (PLUS | MINUS) product -> binary
    ?product: unary | product (TIMES | OVER) unary -> binary
    ?unary: WORD | "(" or_ ")" | (PLUS | MINUS | INVERT | NOT) unary -> unary
    OR: "||"
    AND: "&&"
    BITS_OR: "|"
    BITS_XOR: "^"
    BITS_AND: "&"
    EQUAL: "=="
    UNEQUAL: "!="
    BELOW: "<"
    ABOVE: ">"
    TO: "<="
    FROM: ">="
    LEFT: "<<"
    RIGHT: ">>"
    PLUS: "+"
    MINUS: "-"
    TIMES: "*"
    OVER: "/"
    INVERT: "~"
    NOT: "!"
    WORD: /[^ +\-*\/()<>|^&~=!]+/
    %ignore " "
    """
)

# C's endings of a number's type, which Ghidra drops: the first that fits.
_SUFFIXES = ("ull", "llu", "ul", "lu", "ll", "l", "u")
INT = 1 << 32
# ponytail: Java shifts a number up to 2**31 bits wide; this stops at 2**20, which no
# address comes near, so that a shift cannot take the machine's memory.
WIDEST = 1 << 20


def evaluate(program: Program, text: str) -> Address | None:
    """What Ghidra's `toAddr(text)` gives: the address `text` works out to, or None where it
    is no expression or a word in it names nothing. A value no address can be, and a sum
    Java cannot do, stop the script as they stop Ghidra's."""
    try:
        tree = _EXPRESSION.parse(text)
    except LarkError:
        return None
    # Every word is read before anything is worked out, as Ghidra does.
    values: dict[str, int | Address] = {}
    for word in _words(tree):
        value = _word(program, word)
        if value is None:
            return None
        values[str(word)] = value
    try:
        value = _value(tree, values)
    except _NoValue:
        return None
    return value if isinstance(value, Address) else _offset(program._space, value)


def _words(tree: Tree | Token) -> Iterator[Token]:
    if isinstance(tree, Token):
        if tree.type == "WORD":
            yield tree
        return
    for child in tree.children:
        yield from _words(child)


def _word(program: Program, word: str) -> int | Address | None:
    """A word's value: a number in hexadecimal, else an address as the factory reads one,
    else the one label or function of that name, else the start of the block of that name."""
    digits = word.lower()
    for suffix in _SUFFIXES:
        if digits.endswith(suffix):
            digits = digits[: -len(suffix)]
            break
    digits = digits.removeprefix("0x")
    if digits and not digits.strip("0123456789abcdef"):
        return int(digits, 16)
    space = program._space
    address = AddressFactory(space).getAddress(word)
    if address is not None:
        return address
    places = {symbol.address for symbol in program._inner.api.symbols.named(word)}
    if len(places) == 1:
        return Address(places.pop(), space)
    block = program._inner.api.getMemoryBlock(word)
    return None if block is None else Address(block.start, space)


def _value(tree: Tree | Token, values: dict[str, int | Address]) -> int | Address:
    if isinstance(tree, Token):
        return values[str(tree)]
    if tree.data == "unary":
        operator, operand = tree.children
        assert isinstance(operator, Token)
        return _unary(operator.type, _value(operand, values))
    left, operator, right = tree.children
    assert isinstance(operator, Token)
    return _binary(operator.type, _value(left, values), _value(right, values))


def _unary(operator: str, value: int | Address) -> int | Address:
    if operator == "PLUS":
        return value
    if isinstance(value, Address):
        if operator == "NOT":
            raise _NoValue
        # Java works it out on the offset as a `long`, which `getNewAddress` takes back
        # from sign extension.
        return value.getNewAddress(~value if operator == "INVERT" else -value)
    if operator == "NOT":
        return int(value == 0)
    return ~value if operator == "INVERT" else -value


def _binary(operator: str, left: int | Address, right: int | Address) -> int | Address:
    if isinstance(left, Address):
        if isinstance(right, Address):
            return _addresses(operator, left, right)
        return _moved(operator, left, right)
    if isinstance(right, Address):
        raise _NoValue
    return _numbers(operator, left, right)


def _numbers(operator: str, left: int, right: int) -> int:
    """Two numbers, as Java's `BigInteger` works them out."""
    match operator:
        case "PLUS":
            return left + right
        case "MINUS":
            return left - right
        case "TIMES":
            return left * right
        case "OVER":
            return _quotient(left, right)
        case "LEFT":
            return _shifted(left, _int(right))
        case "RIGHT":
            return _shifted(left, -_int(right))
        case "BITS_AND":
            return left & right
        case "BITS_OR":
            return left | right
        case "BITS_XOR":
            return left ^ right
        case "AND":
            return int(left != 0 and right != 0)
        case "OR":
            return int(left != 0 or right != 0)
        # Ghidra's `!=` gives what its `==` gives.
        case "EQUAL" | "UNEQUAL":
            return int(left == right)
    return _compared(operator, (left > right) - (left < right))


def _moved(operator: str, address: Address, number: int) -> int | Address:
    """An address and a number: an address, or 1 or 0 for a comparison."""
    match operator:
        case "PLUS":
            return address.add(_exact(number, 64, "long"))
        case "MINUS":
            return address.subtract(_exact(number, 64, "long"))
        case "TIMES":
            return _offset(address.space, address * number)
        case "OVER":
            return _offset(address.space, _quotient(int(address), number))
        case "LEFT":
            return _offset(address.space, _shifted(int(address), _exact(number, 32, "int")))
        case "RIGHT":
            return _offset(address.space, _shifted(int(address), -_exact(number, 32, "int")))
        case "BITS_AND":
            return _offset(address.space, address & number)
        case "BITS_OR":
            return _offset(address.space, address | number)
        case "BITS_XOR":
            return _offset(address.space, address ^ number)
        case "EQUAL" | "BELOW" | "ABOVE" | "TO" | "FROM":
            return _compared(operator, (address > number) - (address < number))
    raise _NoValue


def _addresses(operator: str, left: Address, right: Address) -> int:
    """Two addresses: a number."""
    match operator:
        case "PLUS":
            return _long(left + right)
        case "MINUS":
            return left.subtract(right)
        case "BITS_AND":
            return left & right
        case "BITS_OR":
            return left | right
        case "BITS_XOR":
            return left ^ right
        case "EQUAL" | "BELOW" | "ABOVE" | "TO" | "FROM":
            return _compared(operator, left.compareTo(right))
    raise _NoValue


def _compared(operator: str, order: int) -> int:
    """1 where `order` (below 0, 0 or above it) is what `operator` asks, else 0."""
    wanted = {"EQUAL": (0,), "BELOW": (-1,), "ABOVE": (1,), "TO": (-1, 0), "FROM": (0, 1)}
    return int(order in wanted[operator])


def _quotient(left: int, right: int) -> int:
    """`left / right` as Java divides: toward 0."""
    if right == 0:
        raise ArithmeticException("BigInteger divide by zero")
    quotient = abs(left) // abs(right)
    return quotient if (left < 0) == (right < 0) else -quotient


def _shifted(value: int, count: int) -> int:
    """`value` shifted left by `count` bits, or right where `count` is below 0."""
    if count <= 0:
        return value >> -count
    if value and value.bit_length() + count > WIDEST:
        raise ArithmeticException("BigInteger would overflow supported range")
    return value << count


def _int(value: int) -> int:
    """`value` in 32 bits, as Java's `intValue` gives it."""
    return (value + INT // 2) % INT - INT // 2


def _exact(value: int, bits: int, kind: str) -> int:
    """`value`, which must fit in a Java number of `bits` bits."""
    if not -(1 << (bits - 1)) <= value < 1 << (bits - 1):
        raise ArithmeticException(f"BigInteger out of {kind} range")
    return value


def _offset(space: AddressSpace, value: int) -> Address:
    """The address at the number an expression worked out to."""
    # Java writes every digit, where Python's `str` stops at 4,300 of them.
    said = decimal.Decimal(value)
    if value < 0:
        raise AddressOutOfBoundsException(
            f"Address out of bounds. Expression evaluated to a negative value: {said}"
        )
    if value > space.space.mask:
        raise AddressOutOfBoundsException(
            "Address out of bounds. Expression evaluated to a value larger than max address:"
            f" {said}"
        )
    return Address(value, space)


class Reference(
    Wrapper,
    java="ghidra.program.model.symbol.Reference",
    interface=True,
    impl="ghidra.program.database.references.MemReferenceDB",
):
    """A reference from one place of a program to another in its memory, as Ghidra's
    `Reference` answers."""

    _inner: references.Ref

    def __init__(self, ref: references.Ref, program: Program) -> None:
        super().__init__(ref)
        self._program = program

    def getFromAddress(self) -> Address:
        return Address(self._inner.source, self._program._space)

    def getToAddress(self) -> Address:
        return Address(self._inner.target, self._program._space)

    def getReferenceType(self) -> RefType:
        return self._inner.type

    def getOperandIndex(self) -> int:
        return self._inner.operand

    def isPrimary(self) -> bool:
        return self._inner.primary

    def getSource(self) -> SourceType:
        return SourceType[self._inner.origin]

    def getSymbolID(self) -> int:
        # No symbol is tied to a reference into memory.
        return -1

    def isMemoryReference(self) -> bool:
        return True

    def isOperandReference(self) -> bool:
        return self._inner.operand >= 0

    def isMnemonicReference(self) -> bool:
        return self._inner.operand < 0

    def isStackReference(self) -> bool:
        return False

    def isRegisterReference(self) -> bool:
        return False

    def isExternalReference(self) -> bool:
        return False

    def isEntryPointReference(self) -> bool:
        return False

    def isOffsetReference(self) -> bool:
        return False

    def isShiftedReference(self) -> bool:
        return False

    def toString(self) -> str:
        ref = self._inner
        return (
            f"From: {self.getFromAddress()} To: {self.getToAddress()} Type: {ref.type}"
            f" Op: {ref.operand} {ref.origin}"
        )

    __str__ = toString

    def _key(self) -> tuple[object, ...]:
        ref = self._inner
        return (ref.source, ref.target, ref.operand, ref.type, ref.primary, ref.origin)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Reference)
            and other._program._inner.database is self._program._inner.database
            and other._key() == self._key()
        )

    def hashCode(self) -> int:
        # Ghidra's is the hash of where the reference comes from.
        return self.getFromAddress().hashCode()

    __hash__ = hashCode

    def compareTo(self, other: Reference) -> int:
        """Ghidra's order: by where from, then the operand, then where to; for two operands
        it gives how far apart they are, as Ghidra's does."""
        return (
            self.getFromAddress().compareTo(other.getFromAddress())
            or self._inner.operand - other._inner.operand
            or self.getToAddress().compareTo(other.getToAddress())
        )


class ReferenceManager(
    Wrapper,
    java="ghidra.program.model.symbol.ReferenceManager",
    interface=True,
    impl="ghidra.program.database.references.ReferenceDBManager",
):
    """The program's references, as Ghidra's `ReferenceManager` hands them out; how they are
    kept is said by `api/references.py`'s `References`, which this wraps."""

    _inner: references.References

    def __init__(self, program: Program) -> None:
        super().__init__(references.References(program._inner.api))
        self._program = program

    def _wrapped(self, found: Iterable[references.Ref]) -> list[Reference]:
        return [Reference(ref, self._program) for ref in found]

    def _walk(self, found: list[int], start: Any, forward: bool) -> JavaIterator:
        """The addresses of `found` from `start` on, or in the set of addresses `start`, up
        or down."""
        space = self._program._space
        if isinstance(start, int):
            kept = [one for one in found if (one >= start if forward else one <= start)]
        elif forward:
            kept = [one for one in found if start.contains(Address(one, space))]
        else:
            # Ghidra begins the walk of a set at its lowest address in either direction, so a
            # walk down finds that address and nothing below it.
            kept = [one for one in found if one == start.getMinAddress()]
        return JavaIterator(Address(one, space) for one in (kept if forward else kept[::-1]))

    def getReferencesFrom(self, address: int, operand: int | None = None) -> list[Reference]:
        """The references from `address`, or from one of its operands, -1 for its mnemonic."""
        found = self._inner.from_(address)
        return self._wrapped(ref for ref in found if operand in (None, ref.operand))

    def getReferencesTo(self, address: int) -> JavaIterator:
        return JavaIterator(self._wrapped(self._inner.to(address)))

    def getReferenceCountFrom(self, address: int) -> int:
        return len(self._inner.from_(address))

    def getReferenceCountTo(self, address: int) -> int:
        return len(self._inner.to(address))

    def getReferenceSourceCount(self) -> int:
        return len(self._inner.sources())

    def getReferenceDestinationCount(self) -> int:
        return len(self._inner.destinations())

    def getReferenceIterator(self, start: int) -> JavaIterator:
        """Every reference from `start` on, by where it is from."""
        sources = (source for source in self._inner.sources() if source >= start)
        found = (ref for source in sources for ref in self._inner.from_(source))
        return JavaIterator(self._wrapped(found))

    def hasReferencesFrom(self, address: int, operand: int | None = None) -> bool:
        return bool(self.getReferencesFrom(address, operand))

    def hasReferencesTo(self, address: int) -> bool:
        return bool(self._inner.to(address))

    def getPrimaryReferenceFrom(self, address: int, operand: int) -> Reference | None:
        found = self.getReferencesFrom(address, operand)
        return next((ref for ref in found if ref.isPrimary()), None)

    def getReference(self, source: int, target: int, operand: int) -> Reference | None:
        found = self.getReferencesFrom(source, operand)
        return next((ref for ref in found if ref._inner.target == target), None)

    def getFlowReferencesFrom(self, address: int) -> list[Reference]:
        found = self.getReferencesFrom(address)
        return [ref for ref in found if ref.getReferenceType().isFlow()]

    def hasFlowReferencesFrom(self, address: int) -> bool:
        return bool(self.getFlowReferencesFrom(address))

    def getReferenceSourceIterator(self, start: Any, forward: bool) -> JavaIterator:
        return self._walk(self._inner.sources(), start, forward)

    def getReferenceDestinationIterator(self, start: Any, forward: bool) -> JavaIterator:
        return self._walk(self._inner.destinations(), start, forward)

    def addMemoryReference(
        self, source: int, target: int, kind: RefType, origin: SourceType, operand: int
    ) -> Reference:
        made = self._inner.add(source, target, kind, origin.name, operand)
        return Reference(made, self._program)

    def delete(self, reference: Reference) -> None:
        self._inner.remove(reference._inner)

    def setPrimary(self, reference: Reference, primary: bool) -> None:
        self._inner.set_primary(reference._inner, primary)

    def updateRefType(self, reference: Reference, kind: RefType) -> Reference | None:
        updated = self._inner.update_type(reference._inner, kind)
        return None if updated is None else Reference(updated, self._program)

    def removeAllReferencesFrom(self, address: int, end: int | None = None) -> None:
        """Take away the references from `address`, or from each address from it to `end`."""
        if end is None:
            self._inner.remove_all_from(address)
            return
        for source in self._inner.sources():
            if address <= source <= end:
                self._inner.remove_all_from(source)

    def removeAllReferencesTo(self, address: int) -> None:
        for ref in self._inner.to(address):
            self._inner.remove(ref)


class Register(Bean, java="ghidra.program.model.lang.Register"):
    """A register of the language, as Ghidra's `Register` answers: its name, and the bytes
    of the register space it takes."""

    def __init__(self, name: str, address: Address, size: int) -> None:
        self._name = name
        self._address = address
        self._size = size

    def getName(self) -> str:
        return self._name

    toString = getName
    __str__ = getName

    def getAddress(self) -> Address:
        return self._address

    def getOffset(self) -> int:
        return java.cast(self._address, 32)

    def getBitLength(self) -> int:
        return 8 * self._size

    def getMinimumByteSize(self) -> int:
        return self._size

    def _key(self) -> tuple[str, int, int]:
        return (self._name, self._size, int(self._address))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Register) and other._key() == self._key()

    def hashCode(self) -> int:
        return self.getOffset()

    __hash__ = hashCode


class Language(
    Bean,
    java="ghidra.program.model.lang.Language",
    interface=True,
    impl="ghidra.app.plugin.processors.sleigh.SleighLanguage",
):
    """The program's language, as Ghidra's `Language` finds its registers."""

    def __init__(self, program: Program) -> None:
        self._program = program

    def getRegister(self, where: str | Address, size: int | None = None) -> Register | None:
        """The register of a name, in Ghidra's case; or the smallest that holds `size`
        bytes at an address."""
        if isinstance(where, str):
            return self._program._register(where)
        if size is None:
            raise UnsupportedOperationException(
                "ouro finds a register at an address only with the size asked for"
            )
        return self._program._register_at(where.space.space.index, int(where), size)


class SequenceNumber(Bean, java="ghidra.program.model.pcode.SequenceNumber"):
    """Where an operation of p-code is, as Ghidra's `SequenceNumber` says: its instruction's
    address, and its place among the instruction's operations."""

    def __init__(self, target: Address, time: int) -> None:
        self._target = target
        self._time = time

    def getTarget(self) -> Address:
        return self._target

    def getTime(self) -> int:
        return self._time

    def getOrder(self) -> int:
        return 0

    def toString(self) -> str:
        space = self._target.space.getName()
        return f"({space}, 0x{int(self._target):x}, {self._time}, 0)"

    __str__ = toString


class Varnode(Bean, java="ghidra.program.model.pcode.Varnode"):
    """A place p-code reads or writes, as Ghidra's `Varnode` answers: an address in one of
    the language's spaces, and a size."""

    def __init__(self, address: Address, size: int) -> None:
        self._address = address
        self._size = size

    def getAddress(self) -> Address:
        return self._address

    def getOffset(self) -> int:
        return self._address.getOffset()

    def getSize(self) -> int:
        return self._size

    def getSpace(self) -> int:
        return self._address.space.getSpaceID()

    def isAddress(self) -> bool:
        return self._address.space.getType() == 1

    def isRegister(self) -> bool:
        return self._address.space.isRegisterSpace()

    def isConstant(self) -> bool:
        return self._address.space.isConstantSpace()

    def isUnique(self) -> bool:
        return self._address.space.isUniqueSpace()

    def toString(self, language: Language | None = None) -> str:
        """As Ghidra writes it: `(space, 0xoffset, size)`; or for a language, the name of
        the register that holds it, `u_<offset>:<size>` for a temporary, and the number for
        a constant."""
        offset = int(self._address)
        if language is None:
            return f"({self._address.space.getName()}, 0x{offset:x}, {self._size})"
        if self.isAddress() or self.isRegister():
            register = language.getRegister(self._address, self._size)
            if register is not None:
                return register.getName()
        if self.isUnique():
            return f"u_{offset:x}:{self._size}"
        if self.isConstant():
            return f"0x{offset:x}"
        return f"A_{self._address}:{self._size}"

    __str__ = toString

    def _key(self) -> tuple[int, int, int]:
        return (int(self._address), self._size, self.getSpace())

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Varnode) and other._key() == self._key()

    def hashCode(self) -> int:
        offset = int(self._address)
        hashed = 31 * (31 * (31 + java.cast(offset ^ offset >> 32, 32)) + self._size)
        return java.cast(hashed + self.getSpace(), 32)

    __hash__ = hashCode


class PcodeOp(Bean, java="ghidra.program.model.pcode.PcodeOp"):
    """An operation of an instruction's p-code, as Ghidra's `PcodeOp` answers. The class
    holds Ghidra's number for each operation, by Ghidra's name for it (`PcodeOp.INT_ADD`)."""

    def __init__(
        self, code: int, output: Varnode | None, inputs: list[Varnode], seqnum: SequenceNumber
    ) -> None:
        self._code = code
        self._output = output
        self._inputs = inputs
        self._seqnum = seqnum

    def getMnemonic(self: PcodeOp | int) -> str:
        """The operation's name; asked of the class with a number, that number's."""
        code = self if isinstance(self, int) else self._code
        return OPCODES.get(code, "INVALID_OP")

    def getOpcode(self) -> int:
        return self._code

    def getOutput(self) -> Varnode | None:
        return self._output

    def getInputs(self) -> list[Varnode]:
        return list(self._inputs)

    def getInput(self, index: int) -> Varnode | None:
        return self._inputs[index] if 0 <= index < len(self._inputs) else None

    def getNumInputs(self) -> int:
        return len(self._inputs)

    def getSeqnum(self) -> SequenceNumber:
        return self._seqnum

    def isAssignment(self) -> bool:
        return self._output is not None

    def toString(self) -> str:
        output = " --- " if self._output is None else str(self._output)
        return f"{output} {self.getMnemonic()} " + " , ".join(map(str, self._inputs))

    __str__ = toString


# Ghidra's names for the operations, where they are not the names it prints.
_FLOATS = {"INT2FLOAT", "FLOAT2FLOAT", "TRUNC", "CEIL", "FLOOR", "ROUND"}
for _code, _name in OPCODES.items():
    setattr(PcodeOp, "FLOAT_" + _name if _name in _FLOATS else _name, _code)


class Scalar(Bean, java="ghidra.program.model.scalar.Scalar"):
    """A number `bitLength` bits wide, read signed or not, as Ghidra's `Scalar` holds one:
    an operand's, or one a script makes."""

    def __init__(self, bits: int, value: int, signed: bool = True) -> None:
        if not 1 <= bits <= 64:
            raise IllegalArgumentException("Bit length must be >= 1 and <= 64")
        self._bits = bits
        self._value = value & ((1 << bits) - 1)
        self._signed = signed

    def bitLength(self) -> int:
        return self._bits

    def isSigned(self) -> bool:
        return self._signed

    def getSignedValue(self) -> int:
        return java.cast(self._value, self._bits)

    def getUnsignedValue(self) -> int:
        return java.cast(self._value, 64)

    def getValue(self) -> int:
        return self.getSignedValue() if self._signed else self.getUnsignedValue()

    def toString(self) -> str:
        value = self.getSignedValue() if self._signed else self._value
        return f"-0x{-value:x}" if value < 0 else f"0x{value:x}"

    __str__ = toString

    def __eq__(self, other: object) -> bool:
        """Ghidra's rule: the same value, and for a negative one the same signedness. Only a
        value 64 bits wide reads negative unsigned, which is where Ghidra asks it."""
        if not isinstance(other, Scalar) or other.getValue() != self.getValue():
            return False
        return self.getValue() >= 0 or other.isSigned() == self.isSigned()

    def hashCode(self) -> int:
        return java.java_hash(self.getUnsignedValue())

    __hash__ = hashCode


class Instruction(
    Wrapper,
    java="ghidra.program.model.listing.Instruction",
    interface=True,
    impl="ghidra.program.database.code.InstructionDB",
):
    """An instruction of the listing, as Ghidra's `Instruction` answers: what the listing
    keeps of it, and what its decoding says of its operands."""

    _inner: InstructionRow

    def __init__(self, row: InstructionRow, program: Program) -> None:
        super().__init__(row)
        self._program = program

    @functools.cached_property
    def _decoding(self) -> references._Instruction:
        found = references.References(self._program._inner.api)
        return found.instruction(self._inner.address)

    def _at(self, offset: int) -> Address:
        return Address(offset, self._program._space)

    def getAddress(self, index: int | None = None) -> Address | None:
        """The instruction's address, or the address operand `index` stands for: where its
        primary reference goes, else the place in memory its handle names."""
        if index is None:
            return self._at(self._inner.address)
        if not 0 <= index < self.getNumOperands():
            return None
        manager = self._program.getReferenceManager()
        ref = manager.getPrimaryReferenceFrom(self._inner.address, index)
        if ref is not None:
            return ref.getToAddress()
        found = self._decoding.address_of(index)
        return self._at(found[0]) if found else None

    def getMinAddress(self) -> Address:
        return self._at(self._inner.address)

    def getMaxAddress(self) -> Address:
        return self._at(self._inner.address + self._inner.length - 1)

    def getLength(self) -> int:
        return self._inner.length

    def getBytes(self) -> ByteArray:
        api = self._program._inner.api
        return ByteArray(api.getBytes(self._inner.address, self._inner.length))

    def getMnemonicString(self) -> str:
        return self._decoding.decoded.mnemonic()

    def getNumOperands(self) -> int:
        return len(self._decoding.handles)

    def getOpObjects(self, index: int) -> list[Any]:
        found = self._decoding.objects
        return [self._object(one) for one in found[index]] if 0 <= index < len(found) else []

    def _object(self, thing: decoder.Scalar | int | str) -> Any:
        if isinstance(thing, str):
            return self._program._register(thing)
        if isinstance(thing, int):
            return self._at(thing)
        return Scalar(thing.bits, thing.value, thing.signed)

    def _address_text(self, offset: int) -> str:
        """An address in an operand, as Ghidra writes it there."""
        return "0x" + self._at(offset).toString(False)

    def getDefaultOperandRepresentation(self, index: int) -> str:
        texts = decoder.operand_texts(self._decoding.decoded, self._address_text)
        return texts[index] if 0 <= index < len(texts) else "<UNSUPPORTED>"

    def toString(self) -> str:
        return decoder.instruction_text(self._decoding.decoded, self._address_text)

    __str__ = toString

    def getOperandType(self, index: int) -> int:
        """The prototype's type of operand `index`, an address too where a reference is its
        primary one."""
        kind = self._decoding.operand_type(index)
        manager = self._program.getReferenceManager()
        ref = manager.getPrimaryReferenceFrom(self._inner.address, index)
        return kind if ref is None else kind | OperandType.ADDRESS

    def getRegister(self, index: int) -> Register | None:
        name = self._decoding.register(index)
        return None if name is None else self._program._register(name)

    def getOperandRefType(self, index: int) -> RefType | None:
        return self._decoding.operand_ref_type(index)

    def getPcode(self, overrides: bool = False) -> list[PcodeOp]:
        """The instruction's p-code, as Ghidra gives it. `ouro` keeps no flow overrides, so
        with them it is the same."""
        if not isinstance(overrides, bool):
            raise UnsupportedOperationException("ouro gives no p-code of one operand")
        at = self.getMinAddress()
        ops = enumerate(self._decoding.ops)
        return [self._op(op, SequenceNumber(at, time)) for time, op in ops]

    def _varnode(self, place: Place) -> Varnode:
        return Varnode(Address(place.offset, self._program._spaces[place.space]), place.size)

    def _op(self, op: RawPcodeOp, seqnum: SequenceNumber) -> PcodeOp:
        inputs = [self._varnode(one) for one in op.inputs]
        if op.opcode in (LOAD, STORE):
            # `ouro` names the space of a load or store by its index, Ghidra by its number.
            spaces = self._program._spaces
            number = spaces[op.inputs[0].offset].getSpaceID()
            inputs[0] = Varnode(Address(number, spaces[CONST_SPACE]), op.inputs[0].size)
        output = None if op.output is None else self._varnode(op.output)
        return PcodeOp(op.opcode, output, inputs, seqnum)

    def _thing(self, place: Place) -> Any:
        """What a varnode stands for, as Ghidra's prototype gives it: a number for a
        constant, else the register that holds it or its address; None for a temporary."""
        space = self._program._spaces[place.space]
        if space.isConstantSpace():
            return Scalar(min(64, 8 * place.size), place.offset, place.offset >= 1 << 63)
        if space.getType() not in (1, 4):
            return None
        return self._program._register_at(place.space, place.offset, place.size) or Address(
            place.offset, space
        )

    def _memory(self, op: RawPcodeOp) -> Address | None:
        """The address a load or store names outright, where its address is a constant."""
        spaces = self._program._spaces
        if not spaces[op.inputs[1].space].isConstantSpace():
            return None
        return Address(op.inputs[1].offset, spaces[op.inputs[0].offset])

    def _read(self, op: RawPcodeOp) -> list[Any]:
        """What an operation reads, as Ghidra's prototype lists it: nothing of a branch or a
        call, and of a load from an address named outright that address alone."""
        code = op.opcode
        if code in (CALL, BRANCH):
            return []
        memory = self._memory(op) if code == LOAD else None
        if memory is not None:
            return [memory]
        first = 1 if code in (CBRANCH, STORE, LOAD) else 0
        return [self._thing(one) for one in op.inputs[first:]]

    def _written(self, op: RawPcodeOp) -> Any:
        if op.opcode == STORE:
            return self._memory(op)
        return None if op.output is None else self._thing(op.output)

    def _objects(self) -> tuple[java.HashSet, java.HashSet]:
        """What the instruction's p-code reads before it writes it, and what it writes, as
        Ghidra's prototype gathers them."""
        read = java.HashSet()
        written = java.HashSet()
        for op in self._decoding.ops:
            read.addAll(
                one for one in self._read(op) if one is not None and not written.contains(one)
            )
            made = self._written(op)
            if made is not None:
                written.add(made)
        return read, written

    def getInputObjects(self) -> list[Any]:
        """What the p-code reads before it writes it, in the order Java's `HashSet` walks."""
        return list(self._objects()[0])

    def getResultObjects(self) -> list[Any]:
        """What the p-code writes, in the order Java's `HashSet` walks."""
        return list(self._objects()[1])

    def getFallFrom(self) -> Address | None:
        """The instruction just before this one, where its flow goes on to this one, as
        Ghidra finds it."""
        # ponytail: Ghidra steps back over delay slots; no language `ouro` reads has one.
        align = max(self._decoding.language.align, 1)
        try:
            before = self.getMinAddress().subtractNoWrap(align)
        except AddressOverflowException:
            return None
        found = self._program.getListing().getInstructionContaining(before)
        if found is None or found.getFallThrough() != self.getMinAddress():
            return None
        return found.getMinAddress()

    def getScalar(self, index: int) -> Scalar | None:
        found = self._decoding.scalar(index)
        return None if found is None else Scalar(found.bits, found.value, found.signed)

    def getFlowType(self) -> RefType:
        return self._decoding.flow

    def getFlows(self) -> list[Address]:
        """Where the instruction's flow references go, but the indirect ones, in the order
        Java's `HashSet` walks them, as Ghidra gives them."""
        manager = self._program.getReferenceManager()
        found = java.HashSet()
        for ref in manager.getFlowReferencesFrom(self._inner.address):
            if not ref.getReferenceType().isIndirect():
                found.add(ref.getToAddress())
        return list(found)

    def getFallThrough(self) -> Address | None:
        """The address after the instruction, where its flow goes on to it."""
        if not self._decoding.flow.hasFallthrough():
            return None
        try:
            return self.getMinAddress().add(self._inner.length)
        except AddressOutOfBoundsException:
            return None

    def getNext(self) -> Instruction | None:
        return self._program.getListing().getInstructionAfter(self._inner.address)

    def getPrevious(self) -> Instruction | None:
        return self._program.getListing().getInstructionBefore(self._inner.address)

    def getReferencesFrom(self) -> list[Reference]:
        return self._program.getReferenceManager().getReferencesFrom(self._inner.address)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Instruction)
            and other._program._inner.database is self._program._inner.database
            and other._inner.address == self._inner.address
        )

    def hashCode(self) -> int:
        return self.getMinAddress().hashCode()

    __hash__ = hashCode


# The mnemonic Ghidra's listing writes for data of each type.
MNEMONICS = {
    "byte": "db",
    "word": "dw",
    "dword": "ddw",
    "qword": "dq",
    "float": "float",
    "double": "double",
    "char": "char",
    "string": "ds",
    "TerminatedCString": "ds",
    "unicode": "unicode",
    "TerminatedUnicode": "unicode",
    "undefined": "??",
}
# The characters Ghidra writes escaped in a string.
ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}
# By a float's bytes: how `struct` packs it, the digits Ghidra writes its value in (log10(2)
# times its 24 or 53 bits of fraction), and the digits the listing rounds it to first.
FLOATS = {4: ("<f", 7, 8), 8: ("<d", 15, 16)}


def _decimal(value: float, digits: int) -> str:
    """`value` rounded to `digits` digits, half to even, as Java's `BigDecimal` writes it, or
    as Ghidra's `BigFloat` writes no number, an infinity and a zero."""
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "-Infinity" if value < 0 else "+Infinity"
    if value == 0:
        return "-0.0" if math.copysign(1, value) < 0 else "0.0"
    context = decimal.Context(prec=digits, rounding=decimal.ROUND_HALF_EVEN)
    return str(context.plus(decimal.Decimal(value)))


def _cut(text: str, zero: bool = False) -> str | None:
    """Decimal text with the last digit after its point taken off, where two or more are
    there (and, with `zero`, where that digit is 0); its exponent stays."""
    number, mark, exponent = text.partition("E")
    point = number.find(".")
    if point < 0 or len(number) - point - 1 <= 1 or (zero and number[-1] != "0"):
        return None
    return number[:-1] + mark + exponent


def _float_text(value: float, size: int) -> str:
    """A float as Ghidra's listing writes it: rounded to the digits the listing shows, cut
    short while it still reads as the same float, without the zeros at its end, and with a
    point.

    ponytail: a single float's text is read through a double, which rounds it twice; Java
    rounds once, and the two differ only for text that is within a hair of halfway between
    two floats.
    """
    form, _, digits = FLOATS[size]
    text = _decimal(value, digits)
    if not math.isfinite(value) or value == 0:
        return text
    encoding = struct.pack(form, value)
    if len(decimal.Decimal(text).as_tuple().digits) > 2:
        while (shorter := _cut(text)) is not None and _encodes(shorter, form, encoding):
            text = shorter
    while (shorter := _cut(text, zero=True)) is not None:
        text = shorter
    return text if "." in text else text + ".0"


def _encodes(text: str, form: str, encoding: bytes) -> bool:
    """Whether decimal text reads as the float with this encoding."""
    return struct.pack(form, float(decimal.Decimal(text))) == encoding


class BigFloat(Bean, java="ghidra.pcode.floatformat.BigFloat"):
    """A float's exact value, as Ghidra's `BigFloat` gives a float data's: written in the
    digits its bits of fraction are worth."""

    def __init__(self, value: float, size: int) -> None:
        self._value = value
        self._size = size

    def toString(self) -> str:
        return _decimal(self._value, FLOATS[self._size][1])

    __str__ = toString


class DataType(
    Bean,
    java="ghidra.program.model.data.DataType",
    interface=True,
    impl="ghidra.program.model.data.BuiltInDataType",
):
    """A type of data that Ghidra has built in, as its `DataType` answers: a string's has
    no length of its own."""

    def __init__(self, name: str) -> None:
        self._name = name

    def getName(self) -> str:
        return self._name

    getDisplayName = getName

    def getPathName(self) -> str:
        return "/" + self._name

    def getLength(self) -> int:
        return -1 if self._name in flat.STRING_TYPES else flat.TYPES.get(self._name, 1)

    __str__ = getName


class Data(
    Wrapper,
    java="ghidra.program.model.listing.Data",
    interface=True,
    impl="ghidra.program.database.code.DataDB",
):
    """Data of the listing, or a byte nothing defines, as Ghidra's `Data` answers: where it
    is, its type, its value and how the listing writes it. `ouro` makes no pointers,
    structures or arrays, so no data has parts."""

    _inner: flat.Data

    def __init__(self, data: flat.Data, program: Program) -> None:
        super().__init__(data)
        self._program = program

    def _at(self, offset: int) -> Address:
        return Address(offset, self._program._space)

    def getAddress(self) -> Address:
        return self._at(self._inner.address)

    getMinAddress = getAddress

    def getMaxAddress(self) -> Address:
        return self._at(self._inner.address + self._inner.length - 1)

    def getLength(self) -> int:
        return self._inner.length

    def getDataType(self) -> DataType:
        return DataType(self._inner.datatype)

    def isDefined(self) -> bool:
        return self._inner.defined

    def hasStringValue(self) -> bool:
        return self._inner.datatype in flat.STRING_TYPES

    def getMnemonicString(self) -> str:
        return MNEMONICS[self._inner.datatype]

    def getBytes(self) -> ByteArray:
        api = self._program._inner.api
        return ByteArray(api.getBytes(self._inner.address, self._inner.length))

    def isPointer(self) -> bool:
        return False

    isStructure = isPointer
    isArray = isPointer

    def getNumComponents(self) -> int:
        return 0

    def getValue(self) -> Scalar | BigFloat | str | None:
        """A number as a `Scalar` of the data's bits (signed for a byte nothing defines), a
        float as a `BigFloat`, a character or a string's text; None with no bytes from the
        file."""
        value = self._inner.value
        if isinstance(value, float):
            return BigFloat(value, self._inner.length)
        if isinstance(value, int):
            undefined = self._inner.datatype == "undefined"
            return Scalar(8 * self._inner.length, value, signed=undefined)
        return value

    def getDefaultValueRepresentation(self) -> str:
        """The value as the listing writes it: a number in hexadecimal with an `h` after it
        (two digits for a byte nothing defines), a float in decimal, a character and a
        string quoted (a string of two-byte characters after a `u`).

        ponytail: a character that cannot be printed is written as its byte, and one in a
        string by the escapes of `ESCAPES` or as it is, where Ghidra writes some as bytes
        after the quotes.
        """
        value, datatype = self._inner.value, self._inner.datatype
        if value is None:
            return "??"
        if isinstance(value, float):
            return _float_text(value, self._inner.length)
        if isinstance(value, int):
            return f"{value & 0xFF:02X}h" if datatype == "undefined" else f"{value:X}h"
        if datatype == "char":
            return f"'{value}'" if value.isprintable() else f"{ord(value):02X}h"
        prefix = "u" if flat.STRING_TYPES[datatype] == 2 else ""
        return prefix + '"' + "".join(ESCAPES.get(one, one) for one in value) + '"'

    def __str__(self) -> str:
        return f"{self.getMnemonicString()} {self.getDefaultValueRepresentation()}"

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Data)
            and other._program._inner.database is self._program._inner.database
            and other._inner == self._inner
        )

    def hashCode(self) -> int:
        return self.getAddress().hashCode()

    __hash__ = hashCode


class Bookmark(
    Wrapper,
    java="ghidra.program.model.listing.Bookmark",
    interface=True,
    impl="ghidra.program.database.bookmark.BookmarkDB",
):
    """A bookmark, as Ghidra's `Bookmark` answers: where it is, its kind by name, its
    category and its note."""

    def __init__(self, bookmark: flat.Bookmark, program: Program) -> None:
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

    _inner: flat.Equate

    def __init__(self, equate: flat.Equate, program: Program) -> None:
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
            spans = _unwrapped(where)
        program = self._api.program
        walked = spans if forward else spans[::-1]
        rows = (row for low, end in walked for row in program.instructions(low, end, forward))
        return JavaIterator(Instruction(row, self._program) for row in rows)

    def _data(self, found: flat.Data | None) -> Data | None:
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
            forward, spans = where, [(flat.LOWEST, flat.HIGHEST)]
        elif isinstance(where, int):
            spans = [(where, flat.HIGHEST) if forward else (flat.LOWEST, where)]
        else:
            spans = [(low, stop - 1) for low, stop in _unwrapped(where)]
        walked = spans if forward else spans[::-1]
        found = (one for low, high in walked for one in self._defined(low, high, forward))
        return JavaIterator(Data(one, self._program) for one in found)

    def _defined(self, low: int, high: int, forward: bool) -> Iterator[flat.Data]:
        api = self._api
        at = low if forward else high
        found = api.getDataAt(at) or (api.getDataAfter(at) if forward else api.getDataBefore(at))
        while found is not None and low <= found.address <= high:
            yield found
            found = api.getDataAfter(found) if forward else api.getDataBefore(found)


# The methods whose numbers are addresses, and those whose numbers are read from memory,
# with the bits each reads, which Java reads signed.
ADDRESSES = frozenset({"find", "findBytes"})
# The methods of Ghidra's flat interface that `Objects` has itself, for references.
REFERENCE_METHODS = (
    "createMemoryReference",
    "getReference",
    "getReferencesFrom",
    "getReferencesTo",
    "removeReference",
    "setReferencePrimary",
)
SIGNED = {"getByte": 8, "getShort": 16, "getInt": 32, "getLong": 64}


def _unwrapped(value: Any) -> Any:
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


class Objects:
    """The methods a script calls by name, as Ghidra's flat interface has them: they take
    and give Ghidra's objects where `api/flat.py`'s take and give records and numbers."""

    def __init__(self, program: flat.Program | Program | None) -> None:
        if isinstance(program, flat.Program):
            program = Program(program)
        self.program = program

    def wrap(self, value: Any) -> Any:
        """A record or object of `ouro`'s as Ghidra's object; anything else as it is."""
        if isinstance(value, list):
            return [self.wrap(one) for one in value]
        if isinstance(value, flat.Program):
            if self.program is not None and value is self.program._inner:
                return self.program
            return Program(value)
        if isinstance(value, FunctionRecord) and self.program is not None:
            return Function(value, self.program)
        if isinstance(value, flat.Symbol) and self.program is not None:
            return Symbol(value, self.program)
        if isinstance(value, Segment) and self.program is not None:
            return MemoryBlock(value, self.program._space, self.program._inner.api)
        if isinstance(value, InstructionRow) and self.program is not None:
            return Instruction(value, self.program)
        if isinstance(value, flat.Data) and self.program is not None:
            return Data(value, self.program)
        if isinstance(value, flat.Equate) and self.program is not None:
            return Equate(value, self.program)
        if isinstance(value, flat.Bookmark) and self.program is not None:
            return Bookmark(value, self.program)
        if isinstance(value, bytes):
            return ByteArray(value)
        return value

    def _address(self, value: Any) -> Any:
        if isinstance(value, list):
            return [self._address(one) for one in value]
        if isinstance(value, int) and self.program is not None:
            return Address(value, self.program._space)
        return value

    def method(
        self, name: str, method: Callable[..., Any], unwrap: bool = True
    ) -> Callable[..., Any]:
        """`method` as a script calls it: what it gives as Ghidra's objects, and what it is
        given as `ouro`'s records, unless `unwrap` is false (`println` prints what it is
        given)."""
        bits = SIGNED.get(name)

        @functools.wraps(method)
        def call(*args: Any, **kwargs: Any) -> Any:
            if unwrap:
                args = tuple(map(_unwrapped, args))
                kwargs = {key: _unwrapped(one) for key, one in kwargs.items()}
            value = method(*args, **kwargs)
            if bits is not None:
                return _signed(value, bits)
            if name in ADDRESSES:
                return self._address(value)
            return self.wrap(value)

        return call

    def toAddr(self, value: int | str) -> Address | None:
        """An address from a number, or from text as Ghidra's `AddressEvaluator` reads it
        (`evaluate`): None for text that is no address. PyGhidra gives every number to
        `toAddr(int)`, which reads it unsigned, and refuses one wider than an `int`;
        `ouro` reads that as `toAddr(long)` does."""
        # A script is given `toAddr` only with a program.
        assert self.program is not None
        space = self.program._space
        if isinstance(value, str):
            return evaluate(self.program, value)
        if -(1 << 31) <= value < 0:
            value += 1 << 32
        return space.getAddress(value)

    def _references(self) -> ReferenceManager:
        # A script is given these only with a program.
        assert self.program is not None
        return self.program.getReferenceManager()

    def getReferencesFrom(self, address: int) -> list[Reference]:
        return self._references().getReferencesFrom(address)

    def getReferencesTo(self, address: int) -> list[Reference]:
        """The references to `address`, at most as many as Ghidra's flat interface gives."""
        found = self._references().getReferencesTo(address)
        return list(itertools.islice(found, FlatProgramAPI.MAX_REFERENCES_TO))

    def getReference(self, unit: Any, target: int) -> Reference | None:
        """The first reference from an instruction or data to `target`."""
        found = self.getReferencesFrom(unit.address)
        return next((ref for ref in found if ref._inner.target == target), None)

    def createMemoryReference(self, unit: Any, *rest: Any) -> Reference:
        """A reference made by the user from an instruction's operand
        (`instruction, operand, to, type`) or from data (`data, to, type`, on its operand
        0), as Ghidra's flat interface makes one."""
        operand, target, kind = rest if len(rest) == 3 else (0, *rest)
        manager = self._references()
        return manager.addMemoryReference(
            unit.address, target, kind, SourceType.USER_DEFINED, operand
        )

    def removeReference(self, reference: Reference) -> None:
        self._references().delete(reference)

    def setReferencePrimary(self, reference: Reference, primary: bool = True) -> None:
        self._references().setPrimary(reference, primary)


class FlatProgramAPI(Bean, java="ghidra.program.flatapi.FlatProgramAPI"):
    """Ghidra's flat interface, as a script makes one for a program
    (`FlatProgramAPI(currentProgram)`): `api/flat.py`'s for that program, taking and giving
    Ghidra's objects as the script's own names do."""

    __slots__ = ("_made",)
    MAX_REFERENCES_TO: ClassVar[JInt] = JInt(0x1000)

    def __init__(self, program: Program, monitor: object = None) -> None:
        self._made = Objects(program)

    def getCurrentProgram(self) -> Program:
        assert self._made.program is not None
        return self._made.program

    def toAddr(self, value: int | str) -> Address | None:
        return self._made.toAddr(value)

    def __getattr__(self, name: str) -> Any:
        if name in REFERENCE_METHODS:
            return getattr(self._made, name)
        api = self.getCurrentProgram()._inner.api
        method = getattr(api, name, None) if name[:1].islower() and name != "close" else None
        if callable(method):
            return self._made.method(name, method)
        return super().__getattr__(name)


class ProgramLocation(Bean, java="ghidra.program.util.ProgramLocation"):
    """A place in a program, as Ghidra's `ProgramLocation` gives a script's
    `currentLocation`: an address, at the first row and column of what is shown there."""

    __slots__ = ("_address", "_program")

    def __init__(self, program: Program, address: Address) -> None:
        self._program, self._address = program, address

    def getProgram(self) -> Program:
        return self._program

    def getAddress(self) -> Address:
        return self._address

    getByteAddress = getAddress

    def toString(self) -> str:
        return f"ProgramLocation@{self._address}, row=0, col=0, charOffset=0"

    __str__ = toString


class GhidraState(Bean, java="ghidra.app.script.GhidraState"):
    """What a script runs on, as Ghidra's `GhidraState` gives it (`getState()`): the project
    and the program, and the place in the program, its first address. A headless run selects
    and highlights nothing."""

    __slots__ = ("_program", "_project")

    def __init__(self, program: Program | None, project: object = None) -> None:
        self._program = program
        self._project = project

    def getProject(self) -> object:
        return self._project

    def getCurrentProgram(self) -> Program | None:
        return self._program

    def getCurrentAddress(self) -> Address | None:
        return None if self._program is None else self._program.getMinAddress()

    def getCurrentLocation(self) -> ProgramLocation | None:
        address = self.getCurrentAddress()
        if self._program is None or address is None:
            return None
        return ProgramLocation(self._program, address)

    def getCurrentSelection(self) -> None:
        return None

    def getCurrentHighlight(self) -> None:
        return None


# The classes a script imports from Ghidra's packages and Java's, by package and name.
PACKAGES: dict[str, dict[str, type]] = {
    "ghidra.program.flatapi": {"FlatProgramAPI": FlatProgramAPI},
    "ghidra.program.model.address": {
        "Address": Address,
        "AddressFactory": AddressFactory,
        "AddressFormatException": AddressFormatException,
        "AddressOutOfBoundsException": AddressOutOfBoundsException,
        "AddressOverflowException": AddressOverflowException,
        "AddressRange": AddressRange,
        # The class Ghidra makes a range of; `AddressRange` is its interface.
        "AddressRangeImpl": AddressRange,
        "AddressSet": AddressSet,
        "AddressSpace": AddressSpace,
    },
    "ghidra.program.model.mem": {
        "Memory": Memory,
        "MemoryAccessException": MemoryAccessException,
        "MemoryBlock": MemoryBlock,
        "MemoryConflictException": MemoryConflictException,
    },
    "ghidra.program.model.lang": {
        "Language": Language,
        "OperandType": OperandType,
        "Register": Register,
    },
    "ghidra.program.model.pcode": {
        "PcodeOp": PcodeOp,
        "SequenceNumber": SequenceNumber,
        "Varnode": Varnode,
    },
    "ghidra.pcode.floatformat": {"BigFloat": BigFloat},
    "ghidra.program.model.data": {"DataType": DataType},
    "ghidra.program.model.listing": {
        "Bookmark": Bookmark,
        "Data": Data,
        "Function": Function,
        "FunctionManager": FunctionManager,
        "Instruction": Instruction,
        "Listing": Listing,
        "Program": Program,
    },
    "ghidra.program.model.scalar": {"Scalar": Scalar},
    "ghidra.program.model.symbol": {
        "Equate": Equate,
        "EquateReference": EquateReference,
        "RefType": RefType,
        "Reference": Reference,
        "ReferenceManager": ReferenceManager,
        "SourceType": SourceType,
        "Symbol": Symbol,
        "SymbolTable": SymbolTable,
        "SymbolType": SymbolType,
    },
    "ghidra.program.util": {"ProgramLocation": ProgramLocation},
    "ghidra.util.exception": {
        "DuplicateNameException": DuplicateNameException,
        "InvalidInputException": InvalidInputException,
    },
    "java.lang": {
        "ArithmeticException": ArithmeticException,
        "Boolean": java.Boolean,
        "Class": java.Class,
        "ClassNotFoundException": java.ClassNotFoundException,
        "Exception": java.JavaException,
        "IllegalArgumentException": IllegalArgumentException,
        "IllegalStateException": IllegalStateException,
        "IndexOutOfBoundsException": IndexOutOfBoundsException,
        "Integer": java.Integer,
        "Long": java.Long,
        "NumberFormatException": java.NumberFormatException,
        "Object": java.Object,
        "RuntimeException": java.RuntimeException,
        "String": java.String,
        "Throwable": java.Throwable,
        "UnsupportedOperationException": UnsupportedOperationException,
    },
    "java.util": {
        "ArrayList": java.ArrayList,
        "Arrays": java.Arrays,
        "ConcurrentModificationException": ConcurrentModificationException,
        "HashMap": java.HashMap,
        "HashSet": java.HashSet,
        "Iterator": JavaIterator,
        "LinkedHashMap": java.LinkedHashMap,
        "LinkedHashSet": java.LinkedHashSet,
        "LinkedList": java.LinkedList,
        "NoSuchElementException": java.NoSuchElementException,
        "TreeMap": java.TreeMap,
        "TreeSet": java.TreeSet,
    },
}


@contextmanager
def importable(more: Mapping[str, ModuleType] | None = None) -> Generator[None]:
    """Ghidra's packages, as `PACKAGES` has them, JPype's `jpype` (`api/jpype.py`) and the
    modules `more` names (PyGhidra's `pyghidra`, which is above this module), importable
    while this lasts. A package or class that is not there is not found, by its name."""
    made: dict[str, ModuleType] = {}
    for package, classes in PACKAGES.items():
        name = ""
        for part in package.split("."):
            parent, name = made.get(name), f"{name}.{part}" if name else part
            if name not in made:
                made[name] = ModuleType(name)
                made[name].__dict__["__path__"] = []
                if parent is not None:
                    setattr(parent, part, made[name])
        for named, one in classes.items():
            setattr(made[package], named, one)
    made.update({"jpype": jpype, "jpype.imports": jpype.imports, "jpype.types": jpype.types})
    made.update(more or {})
    kept = {name: sys.modules.get(name) for name in made}
    sys.modules.update(made)
    try:
        yield
    finally:
        for name, module in kept.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
