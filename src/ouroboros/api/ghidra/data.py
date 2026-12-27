"""Ghidra's data, for scripts: a place in memory with its type, and its value written as Ghidra's
listing writes it.
"""

from __future__ import annotations

import decimal
import math
import struct
from typing import TYPE_CHECKING

from ouroboros.api import flat_data
from ouroboros.api.ghidra.addresses import Address
from ouroboros.api.ghidra.beans import Bean, Wrapper
from ouroboros.api.ghidra.instructions import Scalar
from ouroboros.api.java import ByteArray

if TYPE_CHECKING:
    from ouroboros.api.ghidra.program import Program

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
        return -1 if self._name in flat_data.STRING_TYPES else flat_data.TYPES.get(self._name, 1)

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

    _inner: flat_data.Data

    def __init__(self, data: flat_data.Data, program: Program) -> None:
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
        return self._inner.datatype in flat_data.STRING_TYPES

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
        prefix = "u" if flat_data.STRING_TYPES[datatype] == 2 else ""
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
