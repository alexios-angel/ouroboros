"""How C and C++ spell what a function is made of: a type, a constant, a name, a structure.

Both printers of C use it, the one from the graph of blocks (`c_printer.py`) and the one from
the syntax tree (`c_writer.py`), and so does what writes a whole program as one file.
"""

from __future__ import annotations

from collections.abc import Container
from typing import Any

from ouroboros.codegen.names import RESERVED
from ouroboros.codegen.spelling import INDENT, number
from ouroboros.core.languages import Target

# What the listing calls the operations C has no sign for, with the width after it.
HELPERS = {
    "INT_CARRY": "carry", "INT_SCARRY": "scarry", "INT_SBORROW": "sborrow",
    "POPCOUNT": "popcount", "LZCOUNT": "lzcount",
}  # fmt: skip

# How many bits wide the whole numbers are that C has types for.
WIDTHS = (8, 16, 32, 64, 128)


def c_type(bits: int, signed: bool = False) -> str:
    if bits == 1:
        return "bool"
    # A number of any other width is kept in the next wider one C has.
    bits = next((width for width in WIDTHS if width >= bits), bits)
    return f"{'' if signed else 'u'}int{bits}_t"


def c_literal(value: int, bits: int, signed: bool = False) -> str:
    """A whole number of `bits` bits as C writes it. C takes the digits of a constant for
    a number no wider than they need, and hexadecimal ones for an unsigned one."""
    value &= (1 << bits) - 1
    if signed and value >> (bits - 1):
        under = (1 << bits) - value
        if value << 1 == 1 << bits and bits in (32, 64):
            return f"INT{bits}_MIN"
        # A minus sign before an unsigned constant would leave it a large number.
        return f"-{number(under, bits)}{'LL' if under >> 31 and bits > 32 else ''}"
    if value >> 64:
        high, low = number(value >> 64, 64), number(value & (1 << 64) - 1, 64)
        return f"((uint128_t){high} << 64 | {low})"
    return number(value, bits)


def identifier(name: str) -> str:
    """A name as C can write it: the one the program gives, with what C has no letter for
    left out."""
    made = "".join(char if char.isalnum() or char == "_" else "_" for char in name)
    return f"{made}_" if made in RESERVED else f"_{made}" if made[:1].isdigit() else made


REAL_TYPES = {32: "float", 64: "double", 80: "long double"}
# What ends a constant, or the name of a function of `math.h`, of each such type.
REAL_ENDS = {32: "f", 64: "", 80: "l"}


def real_type(bits: int) -> str:
    return REAL_TYPES.get(bits, f"_Float{bits}")


def real_from_bits(text: str, bits: int) -> str:
    """The number whose bits a whole number holds. C has no word for it: a reader who
    wants to compile the output defines these, by a `union` or by `memcpy`."""
    return f"as_{real_type(bits).replace(' ', '_')}({text})"


def bits_of_real(text: str, bits: int) -> str:
    return f"as_uint{bits}({text})"


def math_name(name: str, bits: int) -> str:
    """A function of `math.h` for numbers of `bits` bits; `isnan` is one macro for all."""
    return name if name == "isnan" else f"{name}{REAL_ENDS.get(bits, '')}"


def real_number(digits: str, bits: int) -> str:
    """A constant of `bits` bits. The letter of the widest is a capital, as a small one
    looks like a digit."""
    return f"{digits}{REAL_ENDS.get(bits, '').replace('l', 'L')}"


def thread_local(target: Target) -> str:
    """The word that gives each thread its own copy of a variable.

    C99 has none of its own, so the compilers' word is used there.
    """
    if target.language == "c++" or target.at_least("c23"):
        return "thread_local"
    return "_Thread_local" if target.at_least("c11") else "__thread"


def structure_lines(notes: dict[str, Any]) -> list[str]:
    """The declarations of the structures in a function's notes, from the offset and
    width of each field, and which of them hold floating-point numbers."""
    out = []
    for name, layout in sorted(notes.get("structures", {}).items()):
        reals = notes.get("real_fields", {}).get(name, ())
        out += [f"struct {name} {{", *field_lines(layout, reals), "};", ""]
    return out


def field_lines(layout: list[tuple[int, int]], reals: Container[int] = ()) -> list[str]:
    out = []
    end = 0
    for offset, width in layout:
        if offset > end:
            # Bytes nothing here reads; they keep the next field in its place.
            out.append(f"{INDENT}uint8_t pad_{end:x}[{offset - end}];")
        # A field of no width is where the structure ends: an element of an array.
        if width:
            kind = real_type(8 * width) if offset in reals else c_type(8 * width)
            out.append(f"{INDENT}{kind} field_{offset:x};")
        end = offset + width
    return out
