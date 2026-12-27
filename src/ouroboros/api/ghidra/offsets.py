"""Addresses and numbers read from text as Java and Ghidra read them, and refused in their words."""

from __future__ import annotations

import unicodedata

from ouroboros.api.ghidra.errors import AddressFormatException, AddressOutOfBoundsException
from ouroboros.sleigh.language import Space

MASK64 = (1 << 64) - 1


def space_offset(space: Space, offset: int) -> int:
    """The offset of the address of `space` at `offset`, as Ghidra's `getAddress(long)`
    takes it: a negative one is a Java `long`, taken back from sign extension; one past the
    space is refused in Ghidra's words."""
    top = space.mask
    if -top - 1 <= offset < 0:
        offset += top + 1
    if not 0 <= offset <= top:
        raise AddressOutOfBoundsException(
            f"Offset must be between 0x0 and 0x{top:x}, got 0x{offset & MASK64:x} instead!"
        )
    return offset


def parse_offset(text: str, space: Space) -> int | None:
    """The offset `text` writes in `space` (`10000`, `0x10000` or `ram:10000`), as Ghidra's
    `AddressSpace.getAddress(String)` reads it: None for text that names another space, and
    text that is no address of the space refused in Ghidra's words."""
    digits = text
    if ":" in text:
        name, _, digits = text.rpartition(":")
        if name != space.name:
            return None
    if digits[:2] in ("0x", "0X"):
        digits = digits[2:]
    try:
        offset = java_hex(digits)
    except ValueError:
        raise AddressFormatException(f"{text} contains invalid address hex offset") from None
    # Java's `BigInteger.bitLength`, then the `long` it gives.
    if (offset if offset >= 0 else ~offset).bit_length() > 64:
        raise AddressFormatException(f"unsupported address offset: {digits}")
    try:
        return space_offset(space, java_long(offset))
    except AddressOutOfBoundsException as error:
        raise AddressFormatException(error.getMessage()) from None


def java_hex(text: str) -> int:
    """`text` read as Java's `new BigInteger(text, 16)` reads it: a sign, then digits, each
    one `Character.digit` takes (`hex_digit`); ValueError where Java's refuses it."""
    sign = text[:1] if text[:1] in ("+", "-") else ""
    digits = [hex_digit(one) for one in text[len(sign) :]]
    if not digits or -1 in digits:
        raise ValueError(f"no hexadecimal number: {text!r}")
    value = 0
    for digit in digits:
        value = value * 16 + digit
    return -value if sign == "-" else value


def hex_digit(one: str) -> int:
    """What Java's `Character.digit(one, 16)` gives: a decimal digit of any script, or `A` to
    `F` of either case, plain or full width; else -1. Java reads text in 16-bit units, so a
    character past them is two that are no digit."""
    if ord(one) > 0xFFFF:
        return -1
    if (value := unicodedata.decimal(one, -1)) >= 0:
        return value
    for first in "Aa\uff21\uff41":
        if 0 <= ord(one) - ord(first) < 6:
            return ord(one) - ord(first) + 10
    return -1


def java_long(value: int) -> int:
    """`value` in 64 bits, as a Java `long` holds it, and so as SQLite stores it."""
    return (value + (1 << 63)) % (1 << 64) - (1 << 63)
