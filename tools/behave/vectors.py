"""What the instructions do that the emulator does not know: those on vectors, with a VEX prefix,
and those that ask the processor for something.

The emulator refuses those on 256 bits. Of those on 128 it takes some for older ones that have an
operand less, and says nothing. So none is left to it: each is taken apart here, and what it makes
is worked out on whole numbers. One that is in no table below ends the run.

`tools/ask_processor.py` asks a real processor what each of them does.
"""

from __future__ import annotations

import operator
import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import cache, partial
from itertools import chain
from typing import Any

import capstone  # ty: ignore[import-not-found]

from .program import Program

# What an instruction on vectors starts with, and what may stand before that. The second kind of
# prefix, EVEX, is not taken apart here.
VEX, EVEX = (b"\xc4", b"\xc5"), b"\x62"
BEFORE = b"\x26\x2e\x36\x3e\x64\x65\x67"
# How many bits the widest register has, and how many vectors a VEX prefix can name.
WIDEST, VECTORS = 512, 16
# The flags that say something of a number.
STATUS = 0x8D5


def same(number: int) -> int:
    """The number as it is."""
    return number


def cut(bits: int) -> Callable[[int], int]:
    """Takes the lowest bits of a number."""
    return lambda number: number & (1 << bits) - 1


def repeated(size: int) -> Callable[[int], int]:
    """Fills a vector with the lowest bytes of a number."""
    ones = sum(1 << at for at in range(0, WIDEST, 8 * size))
    return lambda number: cut(8 * size)(number) * ones


def signs(number: int) -> int:
    """The highest bit of each byte, next to each other."""
    return sum((number >> 8 * at + 7 & 1) << at for at in range(WIDEST // 8))


# What is made of each lane, and what kind of number a lane is, as `struct` has it: a small letter
# is for one with a sign. A lane that is true is full of ones.
BY_LANE: dict[str, tuple[str, Callable[..., int]]] = {
    "vpaddb": ("B", operator.add),
    "vpcmpeqb": ("B", lambda a, b: -(a == b)),
    "vpcmpeqd": ("I", lambda a, b: -(a == b)),
    "vpcmpgtb": ("b", lambda a, b: -(a > b)),
    "vpminub": ("B", min),
    "vpminud": ("I", min),
}
# What is made of all the bits at once.
AT_ONCE: dict[str, Callable[..., int]] = {
    "vmovd": cut(32),
    "vmovdqa": same,
    "vmovdqu": same,
    "vmovntdq": same,
    "vmovq": cut(64),
    "vpand": operator.and_,
    "vpandn": lambda a, b: ~a & b,
    "vpbroadcastb": repeated(1),
    "vpbroadcastd": repeated(4),
    "vpmovmskb": signs,
    "vpor": operator.or_,
    "vpxor": operator.xor,
}
# How many bits these leave in each vector.
LEAVES = {"vzeroall": 0, "vzeroupper": 128}
# What takes no address that the size of what is there does not divide.
ALIGNED = {"vmovdqa", "vmovntdq"}


@dataclass(frozen=True, slots=True)
class Place:
    """Where an instruction finds a number or puts one: in a register or in memory."""

    bits: int
    register: str = ""
    # The registers that an address in memory is the sum of, and how often each counts.
    parts: tuple[tuple[str, int], ...] = ()
    # What else is in that sum.
    number: int = 0
    # Whether the size of what is there has to divide the address.
    aligned: bool = False


@dataclass(frozen=True, slots=True)
class Step:
    """One number that an instruction makes of others."""

    to: Place
    takes: tuple[Place, ...]
    what: Callable[..., int]

    def made(self, *numbers: int) -> int:
        return cut(self.to.bits)(self.what(*numbers))


@dataclass(frozen=True, slots=True)
class Instruction:
    """An instruction, taken apart. It has no steps if nothing here says what it does."""

    name: str
    size: int
    steps: tuple[Step, ...]
    # Whether it is one of the `QUESTIONS`. What comes back is where the steps find `ANSWER`.
    asks: bool = False


def only_zero(flags: int, zero: int) -> int:
    """The flags with that for zero as it is given, and all others that say something of a number
    cleared."""
    return flags & ~STATUS | zero << 6


# Where the flags are, and what the processor answered.
FLAGS, ANSWER = Place(32, "eflags"), Place(64, "answer")
# Those that ask it for something.
ASKS = {
    b"\x0f\x01\xd6": Instruction("xtest", 3, (Step(FLAGS, (FLAGS, ANSWER), only_zero),), asks=True)
}


def lanes(number: int, kind: str, bits: int) -> tuple[int, ...]:
    """The numbers of a kind that a vector consists of, the lowest first."""
    data = number.to_bytes(bits // 8, "little")
    return struct.unpack(f"<{len(data) // struct.calcsize(kind)}{kind}", data)


def by_lane(kind: str, what: Callable[..., int], bits: int, *numbers: int) -> int:
    """The vector that has in each lane what is made of that lane of each number."""
    width, vector = 8 * struct.calcsize(kind), 0
    for at, one in enumerate(map(what, *(lanes(number, kind, bits) for number in numbers))):
        vector |= cut(width)(one) << width * at
    return vector


def whole(register: str) -> str:
    """The register that another is the lowest part of. What is put into the part clears the
    rest."""
    if register[1:3] == "mm":
        return f"z{register[1:]}"
    return f"r{register[1:]}" if register.startswith("e") else register.removesuffix("d")


def _memory(one: Any, bits: int, held: Any) -> Place:
    """Where in memory an operand of an instruction is."""
    parts = [
        (one.reg_name(register), times)
        for register, times in ((held.base, 1), (held.index, held.scale))
        if register
    ]
    number = held.disp
    if parts and parts[0][0] == "rip":
        # Counted from what comes behind the instruction.
        number += one.address + one.size
        parts = []
    return Place(bits, "", tuple(parts), number, one.mnemonic in ALIGNED)


def _places(one: Any) -> Iterator[Place]:
    """The operands of an instruction, in the order in which they are written."""
    for held in one.operands:
        bits = 8 * held.size
        if held.type == capstone.CS_OP_REG:
            yield Place(bits, one.reg_name(held.reg))
        else:
            yield _memory(one, bits, held.mem)


def _steps(one: Any) -> Iterator[Step]:
    """What an instruction does, nothing if it is in no table."""
    name = one.mnemonic
    if name in LEAVES:
        for at in range(VECTORS):
            vector = Place(WIDEST, f"zmm{at}")
            yield Step(vector, (vector,), cut(LEAVES[name]))
    elif name in BY_LANE or name in AT_ONCE:
        to, *takes = _places(one)
        what = AT_ONCE.get(name) or partial(by_lane, *BY_LANE[name], to.bits)
        yield Step(replace(to, register=whole(to.register)), tuple(takes), what)


def taken_apart(code: bytes, address: int) -> Instruction | None:
    """The instruction that some bytes are, or None if the emulator knows it."""
    if code.lstrip(BEFORE)[:1] not in (*VEX, EVEX):
        return ASKS.get(code)
    reader = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    reader.detail = True
    one = next(reader.disasm(code, address), None)
    if one is None:
        return Instruction(code.hex(" "), len(code), ())
    if one.mnemonic[0] not in "vk":
        # It works on common registers.
        return None
    return Instruction(one.mnemonic, one.size, tuple(_steps(one) if code[:1] in VEX else ()))


@cache
def unknown_in(program: Program, entry: int) -> dict[int, Instruction]:
    """The instructions of a function that the emulator does not know, by their addresses."""
    query = "SELECT address, length FROM instructions WHERE address >= ? AND address < ?"
    rows = chain.from_iterable(program.db.execute(query, span) for span in program.own(entry))
    found = {at: taken_apart(program.db.read(at, length), at) for at, length in rows}
    return {at: one for at, one in found.items() if one is not None}
