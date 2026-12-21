"""Computer-science abstractions over C: what `ouro decompile --abstract` prints.

The `c` dialect says how a function does its work, as C writes it. This one names what a
piece of that work is, in the words programmers use for it: the larger of two numbers, two
places exchanged, a rotation, a count of the bits that are set. A pass that finds one puts
it where the C that did the work was, and the printer writes it as the language asked for
writes it: `max(a, b)` in C, `std::max(a, b)` in C++.

What each abstraction takes, gives and is called is a row of `ABSTRACTIONS`: what it works
out for numbers, which the interpreter of `c` runs, and its names, by language and
version. An abstraction is added as a row, with a pass that finds it. Where C has no name
of its own, the name is the one C programmers use most: the Linux kernel's `min`, `max`,
`abs`, `swap` and `gcd`, and `rotl32` or `popcount64` with the width in the name, as C has
no overloading; a reader who wants to compile the output defines them.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import Attribute, Dialect, SSAValue
from xdsl.irdl import (
    IRDLOperation,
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
from ouroboros.dialects import c

# What an abstraction works out: from its values, each as its type holds it, and the width
# in bits of the first, the number it gives, before it is made to fit the type it gives.
Work = Callable[[list[int], int], int]


def _rotated(values: list[int], bits: int, left: bool) -> int:
    value = values[0] & ((1 << bits) - 1)
    # A count is taken modulo the width, as C++ takes it: a rotation by -1 is one by 31.
    count = (values[1] if left else -values[1]) % bits
    return (value << count | value >> (bits - count)) & ((1 << bits) - 1)


@dataclass(frozen=True, slots=True)
class Abstraction:
    """A piece of work as programmers name it: how many values it takes, what it gives,
    and its names in C and in C++, each with the first version that has it. A name may
    hold `{bits}`, the width of the first value."""

    name: str
    arity: int
    work: Work
    c: tuple[tuple[str, str], ...]
    cxx: tuple[tuple[str, str], ...]

    def spelled(self, target: Target, bits: int) -> str:
        """Its name in `target`: the one of the latest version not after the target's."""
        names = self.cxx if target.language == "c++" else self.c
        found = [name for since, name in names if not since or target.at_least(since)]
        return found[-1].format(bits=bits)


ABSTRACTIONS = {
    row.name: row
    for row in (
        Abstraction("min", 2, lambda v, bits: min(v), (("", "min"),), (("", "std::min"),)),
        Abstraction("max", 2, lambda v, bits: max(v), (("", "max"),), (("", "std::max"),)),
        Abstraction("abs", 1, lambda v, bits: abs(v[0]), (("", "abs"),), (("", "std::abs"),)),
        Abstraction(
            "rotl",
            2,
            lambda v, bits: _rotated(v, bits, left=True),
            (("", "rotl{bits}"),),
            (("", "rotl{bits}"), ("c++20", "std::rotl")),
        ),
        Abstraction(
            "rotr",
            2,
            lambda v, bits: _rotated(v, bits, left=False),
            (("", "rotr{bits}"),),
            (("", "rotr{bits}"), ("c++20", "std::rotr")),
        ),
        Abstraction(
            "popcount",
            1,
            lambda v, bits: (v[0] % (1 << bits)).bit_count(),
            (("", "popcount{bits}"), ("c23", "stdc_count_ones")),
            (("", "popcount{bits}"), ("c++20", "std::popcount")),
        ),
        Abstraction(
            "gcd",
            2,
            lambda v, bits: math.gcd(*v),
            (("", "gcd"),),
            (("", "gcd"), ("c++17", "std::gcd")),
        ),
        Abstraction(
            "clz",
            1,
            lambda v, bits: bits - (v[0] % (1 << bits)).bit_length(),
            (("", "clz{bits}"), ("c23", "stdc_leading_zeros")),
            (("", "clz{bits}"), ("c++20", "std::countl_zero")),
        ),
    )
}


@irdl_op_definition
class ApplyOp(IRDLOperation):
    """An abstraction worked out on values, written as a call of its name: `max(a, b)`,
    `rotl32(x, r)`. It changes nothing and reads no memory."""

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
class SwapOp(IRDLOperation):
    """Two places exchange what they hold: `swap(a, b)`. It gives nothing."""

    name = "cs.swap"

    first = operand_def(c.LValueType)
    second = operand_def(c.LValueType)
    result = result_def(c.VoidType)

    def verify_(self) -> None:
        if c.held(self.first) != c.held(self.second):
            raise VerifyException("a swap exchanges two places of one type")


def applied(name: str, arguments: list[SSAValue], kind: Attribute) -> ApplyOp:
    """The abstraction `name` of `arguments`, giving a value of type `kind`."""
    properties = {"abstraction": StringAttr(name)}
    return ApplyOp(operands=[arguments], properties=properties, result_types=[kind])


CS = Dialect("cs", [ApplyOp, SwapOp], [])
