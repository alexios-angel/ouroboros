"""Computer-science abstractions over `clike`: what `ouro decompile --abstract` prints.

The `clike` dialect says how a function does its work, step by step. This one names what a
piece of that work is, in the words programmers use for it: the larger of two numbers, two
places exchanged, a rotation, a count of the bits that are set, the length of a string. A
pass that finds one puts it where the C that did the work was, and the printer writes it
as the language asked for writes it: `max(a, b)` in C, `std::max(a, b)` in C++.

What each abstraction takes, gives and is called is a row of `ABSTRACTIONS`: what it works
out for numbers, and of memory where it reads some, which `evaluate.py` runs, and
its names, by language and version. An abstraction is added as a row, with a pass that
finds it. Where C has no name of its own, the name is the one C programmers use most: the
Linux kernel's `min`, `max`, `clamp`, `abs`, `swap` and `gcd`, and `rotl32`, `popcount64`
or `fnv1a32` with the width in the name, as C has no overloading; a listing of a whole
program defines those it uses (`codegen/helpers.py`).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import Attribute, Dialect, SSAValue
from xdsl.irdl import (
    irdl_op_definition,
    operand_def,
    prop_def,
    result_def,
    traits_def,
    var_operand_def,
)
from xdsl.traits import Pure
from xdsl.utils.exceptions import VerifyException

from ouroboros.core.languages import Target
from ouroboros.dialects import clike

# A byte of memory, by its address; None where nobody knows it.
Load = Callable[[int], int | None]
# What an abstraction works out: from its values, each as its type holds it, the width in
# bits of the first, and memory, the number it gives, before it is made to fit the type it
# gives; or None where it reads a byte nobody knows.
Work = Callable[[list[int], int, Load], int | None]
# How far a string is read for its end before it is taken to have none.
LONGEST = 1 << 16


def _rotated(values: list[int], bits: int, left: bool) -> int:
    value = values[0] & ((1 << bits) - 1)
    # A count is taken modulo the width, as C++ takes it: a rotation by -1 is one by 31.
    count = (values[1] if left else -values[1]) % bits
    return (value << count | value >> (bits - count)) & ((1 << bits) - 1)


def _trailing_zeros(value: int, bits: int) -> int:
    """The zeros below the lowest one of `value`, negative or not, which are all `bits`
    of them where it is 0: `value & -value` is its lowest one either way."""
    return (value & -value).bit_length() - 1 if value else bits


def _byteswapped(value: int, bits: int) -> int:
    """`value`, of `bits` bits, with its bytes in the other order."""
    return int.from_bytes(value.to_bytes(bits // 8, "little"), "big")


def _string(address: int, bits: int, load: Load) -> bytes | None:
    """The bytes of the string at `address`, to its zero byte; None where one of them is
    not known, or no zero comes within `LONGEST` bytes. An address wraps at `bits`, as
    adding to a pointer that wide does."""
    found = bytearray()
    for offset in range(LONGEST):
        byte = load((address + offset) % (1 << bits))
        if byte is None or byte == 0:
            return None if byte is None else bytes(found)
        found.append(byte)
    return None


def _of_string(work: Callable[[bytes], int]) -> Work:
    """The work that is `work` of the string the first value points at."""

    def worked(values: list[int], bits: int, load: Load) -> int | None:
        text = _string(values[0], bits, load)
        return None if text is None else work(text)

    return worked


def _fnv1a32(text: bytes) -> int:
    """The 32-bit FNV-1a hash of `text`: from the offset basis, each byte joined in by an
    exclusive or, then a multiply by the FNV prime."""
    value = 0x811C9DC5
    for byte in text:
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return value


def kind_of(given: Attribute) -> str:
    """What follows the name of a function that is defined for each type of number and gives
    one of this type: nothing where an `int` holds every such number, and else as `_u32`."""
    if not isinstance(given, clike.IntType) or given.bits.data + (not given.signed.data) <= 32:
        return ""
    return f"_{'i' if given.signed.data else 'u'}{given.bits.data}"


@dataclass(frozen=True, slots=True)
class Abstraction:
    """A piece of work as programmers name it: how many values it takes, what it gives,
    its names in each language, each with the first version that has it, and whether it
    reads memory, as `strlen` reads a string. A name may hold `{bits}`, the width of the
    first value, `{kind}`, what `kind_of` says of what it gives, and `{long}`, an `ll` where that
    is more than an `int` has: a `long` is no wider than one on Windows."""

    name: str
    arity: int
    work: Work
    names: dict[str, tuple[tuple[str, str], ...]]
    reads: bool = False

    def spelled(self, target: Target, bits: int, kind: str = "") -> str:
        """Its name in `target`: the one of the latest version not after the target's."""
        names = self.names[target.language]
        found = [name for since, name in names if not since or target.at_least(since)]
        long = "ll" if bits > 32 else ""
        return found[-1].format(bits=bits, kind=kind, long=long)


ABSTRACTIONS = {
    row.name: row
    for row in (
        Abstraction(
            "min",
            2,
            lambda v, bits, load: min(v),
            {"c": (("", "min{kind}"),), "c++": (("", "std::min"),)},
        ),
        Abstraction(
            "max",
            2,
            lambda v, bits, load: max(v),
            {"c": (("", "max{kind}"),), "c++": (("", "std::max"),)},
        ),
        Abstraction(
            "abs",
            1,
            lambda v, bits, load: abs(v[0]),
            {"c": (("", "{long}abs"),), "c++": (("", "std::abs"),)},
        ),
        Abstraction(
            "clamp",
            3,
            lambda v, bits, load: min(max(v[0], v[1]), v[2]),
            {"c": (("", "clamp{kind}"),), "c++": (("", "clamp{kind}"), ("c++17", "std::clamp"))},
        ),
        Abstraction(
            "rotl",
            2,
            lambda v, bits, load: _rotated(v, bits, left=True),
            {"c": (("", "rotl{bits}"),), "c++": (("", "rotl{bits}"), ("c++20", "std::rotl"))},
        ),
        Abstraction(
            "rotr",
            2,
            lambda v, bits, load: _rotated(v, bits, left=False),
            {"c": (("", "rotr{bits}"),), "c++": (("", "rotr{bits}"), ("c++20", "std::rotr"))},
        ),
        Abstraction(
            "popcount",
            1,
            lambda v, bits, load: (v[0] % (1 << bits)).bit_count(),
            {
                "c": (("", "popcount{bits}"), ("c23", "stdc_count_ones")),
                "c++": (("", "popcount{bits}"), ("c++20", "std::popcount")),
            },
        ),
        Abstraction(
            "gcd",
            2,
            # The function the listing defines for it takes no negative numbers.
            lambda v, bits, load: math.gcd(*v) if min(v) >= 0 else None,
            {"c": (("", "gcd"),), "c++": (("", "gcd"), ("c++17", "std::gcd"))},
        ),
        Abstraction(
            "clz",
            1,
            lambda v, bits, load: bits - (v[0] % (1 << bits)).bit_length(),
            {
                "c": (("", "clz{bits}"), ("c23", "stdc_leading_zeros")),
                "c++": (("", "clz{bits}"), ("c++20", "std::countl_zero")),
            },
        ),
        Abstraction(
            "ctz",
            1,
            lambda v, bits, load: _trailing_zeros(v[0], bits),
            {
                "c": (("", "ctz{bits}"), ("c23", "stdc_trailing_zeros")),
                "c++": (("", "ctz{bits}"), ("c++20", "std::countr_zero")),
            },
        ),
        Abstraction(
            "bswap",
            1,
            lambda v, bits, load: _byteswapped(v[0], bits),
            {"c": (("", "bswap{bits}"),), "c++": (("", "bswap{bits}"), ("c++23", "std::byteswap"))},
        ),
        Abstraction(
            "strlen",
            1,
            _of_string(len),
            {"c": (("", "strlen"),), "c++": (("", "std::strlen"),)},
            reads=True,
        ),
        Abstraction(
            "fnv1a32",
            1,
            _of_string(_fnv1a32),
            {"c": (("", "fnv1a32"),), "c++": (("", "fnv1a32"),)},
            reads=True,
        ),
    )
}


@irdl_op_definition
class ApplyOp(clike.Plain):
    """An abstraction worked out on values, written as a call of its name: `max(a, b)`,
    `rotl32(x, r)`. It changes nothing, and reads memory only where its row says it does,
    as `strlen` reads a string."""

    name = "cs.apply"

    abstraction = prop_def(StringAttr)
    arguments = var_operand_def()
    result = result_def()

    traits = traits_def(Pure())

    @property
    def row(self) -> Abstraction:
        return ABSTRACTIONS[self.abstraction.data]

    def verify_(self) -> None:
        found = ABSTRACTIONS.get(self.abstraction.data)
        if found is None:
            raise VerifyException(f"no abstraction is named {self.abstraction.data}")
        if len(self.arguments) != found.arity:
            raise VerifyException(f"{found.name} takes {found.arity} values")


@irdl_op_definition
class SwapOp(clike.Effect):
    """Two places exchange what they hold: `swap(a, b)`. It gives nothing."""

    name = "cs.swap"

    first = operand_def(clike.LValueType)
    second = operand_def(clike.LValueType)
    result = result_def(clike.VoidType)

    def verify_(self) -> None:
        if clike.held(self.first) != clike.held(self.second):
            raise VerifyException("a swap exchanges two places of one type")


def applied(name: str, arguments: list[SSAValue], kind: Attribute) -> ApplyOp:
    """The abstraction `name` of `arguments`, giving a value of type `kind`."""
    properties = {"abstraction": StringAttr(name)}
    return ApplyOp(operands=[arguments], properties=properties, result_types=[kind])


CS = Dialect("cs", [ApplyOp, SwapOp], [])
