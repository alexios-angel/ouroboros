"""What the instructions do that the emulator does not know: those on vectors, with a VEX prefix or
an EVEX prefix, and those that ask the processor for something.

The emulator refuses those on 256 bits, and all with the second prefix, which AVX-512 has. Of those
on 128 it takes some for older ones that have an operand less, and says nothing. So none is left to
it: each is taken apart here, and what it makes is worked out on whole numbers. One that is in no
table below ends the run.

A vector consists of lanes, numbers next to each other. A mask is a register of its own, `k0` to
`k7`, with a bit for each lane: an instruction can take one that says which lanes it works on, or
make one.

One on common registers is here too, `bzhi`. Where it is to leave all the bits of a number, the
emulator clears the highest one.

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

# What an instruction on vectors starts with, and what may stand before that.
VEX, EVEX = (b"\xc4", b"\xc5"), b"\x62"
BEFORE = b"\x26\x2e\x36\x3e\x64\x65\x67"
# How many bits the widest register has, how many vectors there are, how many of them a VEX prefix
# can name, and how many masks there are.
WIDEST, VECTORS, OLDER, MASKS = 512, 32, 16, 8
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


def shuffled(number: int, places: int) -> int:
    """Each byte is the one of the 16 around it that `places` has the number of there. It is 0 if
    that has its highest bit set."""
    data, picks = (one.to_bytes(WIDEST // 8, "little") for one in (number, places))
    made = (0 if pick & 0x80 else data[at & -16 | pick & 15] for at, pick in enumerate(picks))
    return int.from_bytes(bytes(made), "little")


def looked_up(table: int, *numbers: int) -> int:
    """Each bit is the one of `table` that the bits of three numbers at its place count up to."""
    made = 0
    for at in range(8):
        if table >> at & 1:
            first, second, third = (
                one if at & bit else ~one for one, bit in zip(numbers, (4, 2, 1), strict=True)
            )
            made |= first & second & third
    return made


def below(number: int, count: int) -> int:
    """The lowest bits of a number, as many as the lowest byte of `count` says."""
    return cut(count & 0xFF)(number)


def only_zero(flags: int, zero: int) -> int:
    """The flags with that for zero as it is given, and all others that say something of a number
    cleared."""
    return flags & ~STATUS | zero << 6


def none_or_all(bits: int, flags: int, one: int, other: int) -> int:
    """The flags with that for zero set if two masks have no bit, and the carry if they have all."""
    both = one | other
    return only_zero(flags, both == 0) | (both == cut(bits)(-1))


def below_flags(bits: int, flags: int, number: int, count: int) -> int:
    """The flags for what `below` makes: zero and the sign, the carry if that was to be all of the
    number, and whether the ones in its lowest byte are even, as a processor of AMD says it."""
    made = below(number, count)
    even = (made & 0xFF).bit_count() % 2 == 0
    return only_zero(flags, made == 0) | made >> bits - 1 << 7 | even << 2 | (count & 0xFF >= bits)


# What is made of each lane, and what kind of number a lane is, as `struct` has it: a small letter
# is for one with a sign. A lane that is true is full of ones.
BY_LANE: dict[str, tuple[str, Callable[..., int]]] = {
    "vpaddb": ("B", operator.add),
    "vpcmpeqb": ("B", lambda a, b: -(a == b)),
    "vpcmpeqd": ("I", lambda a, b: -(a == b)),
    "vpcmpequb": ("B", lambda a, b: -(a == b)),
    "vpcmpgtb": ("b", lambda a, b: -(a > b)),
    "vpcmpleub": ("B", lambda a, b: -(a <= b)),
    "vpcmpltub": ("B", lambda a, b: -(a < b)),
    "vpcmpneqb": ("B", lambda a, b: -(a != b)),
    "vpcmpneqd": ("I", lambda a, b: -(a != b)),
    "vpcmpnequb": ("B", lambda a, b: -(a != b)),
    "vpcmpnleub": ("B", lambda a, b: -(a > b)),
    "vpcmpnltub": ("B", lambda a, b: -(a >= b)),
    "vpminub": ("B", min),
    "vpminud": ("I", min),
    "vpsubb": ("B", operator.sub),
    "vptestmb": ("B", lambda a, b: -(a & b != 0)),
    "vptestnmb": ("B", lambda a, b: -(a & b == 0)),
    "vptestnmd": ("I", lambda a, b: -(a & b == 0)),
}
# What is made of all the bits at once.
AT_ONCE: dict[str, Callable[..., int]] = {
    "bzhi": below,
    "kmovd": same,
    "kmovq": same,
    "kord": operator.or_,
    "kxnorq": lambda a, b: ~(a ^ b),
    "vbroadcastss": repeated(4),
    "vmovaps": same,
    "vmovd": cut(32),
    "vmovdqa": same,
    "vmovdqa64": same,
    "vmovdqu": same,
    "vmovdqu64": same,
    "vmovdqu8": same,
    "vmovntdq": same,
    "vmovq": cut(64),
    "vmovups": same,
    "vpand": operator.and_,
    "vpandn": lambda a, b: ~a & b,
    "vpbroadcastb": repeated(1),
    "vpbroadcastd": repeated(4),
    "vpmovmskb": signs,
    "vpor": operator.or_,
    "vpshufb": shuffled,
    "vpxor": operator.xor,
    "vpxorq": operator.xor,
}
# The one that has a table for its last operand, and keeps what it makes in its first.
TERNARY = "vpternlogd"
# How wide the lanes are that a mask chooses from, for those that do not go by lanes themselves.
WIDTHS = {"vmovdqu8": 8, TERNARY: 32}
# What is said in the flags, by those that say something there of the two numbers they take.
FLAGGED = {"bzhi": below_flags, "kortestd": none_or_all, "kortestq": none_or_all}
# How many bits these leave in each vector.
LEAVES = {"vzeroall": 0, "vzeroupper": 128}
# What takes no address that the size of what is there does not divide.
ALIGNED = {"vmovaps", "vmovdqa", "vmovdqa64", "vmovntdq"}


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
    steps: tuple[Step, ...] = ()
    # Whether it is one of the `QUESTIONS`. What comes back is where the steps find `ANSWER`.
    asks: bool = False


# Where the flags are, and what the processor answered.
FLAGS, ANSWER = Place(32, "eflags"), Place(64, "answer")
# The time is given in two halves.
HALVES = (
    Step(Place(64, "rax"), (ANSWER,), cut(32)),
    Step(Place(64, "rdx"), (ANSWER,), lambda ticks: ticks >> 32),
)
# Those that ask it for something, or tell it something.
ASKS = {
    b"\x0f\x01\xd6": Instruction("xtest", 3, (Step(FLAGS, (FLAGS, ANSWER), only_zero),), asks=True),
    b"\x0f\x01\xd5": Instruction("xend", 3, asks=True),
    b"\x0f\x31": Instruction("rdtsc", 2, HALVES, asks=True),
    b"\x0f\x0b": Instruction("invalidInstructionException", 2, asks=True),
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


def by_bit(kind: str, what: Callable[..., int], bits: int, *numbers: int) -> int:
    """The mask that has a bit for each lane, set where that is true."""
    each = map(what, *(lanes(number, kind, bits) for number in numbers))
    return sum((one & 1) << at for at, one in enumerate(each))


def chosen(what: Callable[..., int], width: int, mask: int, old: int, *numbers: int) -> int:
    """What is made in the lanes that a mask has a bit for, and what was there in the others."""
    ones = sum(cut(width)(-1) << width * at for at in range(WIDEST // width) if mask >> at & 1)
    return what(*numbers) & ones | old & ~ones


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
    if one.bytes[:1] == EVEX and one.disp_size == 1:
        # One byte counts in steps as wide as what is there. The reader takes others for `vmovq`.
        number = int.from_bytes(one.bytes[one.disp_offset :][:1], signed=True) * (bits // 8)
    if parts and parts[0][0] == "rip":
        # Counted from what comes behind the instruction.
        number += one.address + one.size
        parts = []
    return Place(bits, "", tuple(parts), number, one.mnemonic in ALIGNED)


def _register(one: Any, held: Any) -> Place:
    """The register that an operand of an instruction is."""
    name, bits = one.reg_name(held.reg), 8 * held.size
    if name.startswith("k"):
        # The reader says 16 for each mask. How much of it is meant is in the name of what works on
        # masks alone, and all others make a whole one.
        bits = 32 if one.mnemonic[0] == "k" and one.mnemonic[-1] == "d" else 64
    return Place(bits, name)


def _places(one: Any) -> Iterator[Place]:
    """The operands of an instruction that are somewhere, in the order in which they are written."""
    for held in one.operands:
        if held.type == capstone.CS_OP_REG:
            yield _register(one, held)
        elif held.type == capstone.CS_OP_MEM:
            yield _memory(one, 8 * held.size, held.mem)


def _how(one: Any, to: Place, bits: int) -> tuple[Callable[..., int], int]:
    """How an instruction makes what it makes, and how wide each lane of that is. For one that does
    not go by lanes, and that nobody has asked with a mask, it is 0."""
    name = one.mnemonic
    if name == TERNARY:
        return partial(looked_up, one.operands[-1].imm), WIDTHS[name]
    if name in AT_ONCE:
        return AT_ONCE[name], WIDTHS.get(name, 0)
    kind, what = BY_LANE[name]
    if to.register.startswith("k"):
        return partial(by_bit, kind, what, bits), 1
    return partial(by_lane, kind, what, bits), 8 * struct.calcsize(kind)


def _made(one: Any, last: int) -> Iterator[Step]:
    """The step that makes a vector, a mask or a number. `last` is the last byte of an EVEX prefix:
    which mask chooses the lanes, if one does, and whether the others are cleared."""
    to, *takes = _places(one)
    if last & 7:
        # The reader has the mask here too.
        del takes[0]
    if one.mnemonic == TERNARY:
        takes = [to, *takes]
    what, width = _how(one, to, takes[0].bits)
    if last & 7 and width:
        old = replace(to, bits=0) if last & 0x80 or width == 1 else to
        what, takes = partial(chosen, what, width), [Place(64, f"k{last & 7}"), old, *takes]
    if width or not last & 7:
        yield Step(replace(to, register=whole(to.register)), tuple(takes), what)


def _steps(one: Any, last: int) -> Iterator[Step]:
    """What an instruction does, nothing if it is in no table."""
    name = one.mnemonic
    if name in LEAVES:
        for at in range(OLDER):
            vector = Place(WIDEST, f"zmm{at}")
            yield Step(vector, (vector,), cut(LEAVES[name]))
    if name in FLAGGED:
        both = [*_places(one)][-2:]
        yield Step(FLAGS, (FLAGS, *both), partial(FLAGGED[name], both[0].bits))
    if name in BY_LANE or name in AT_ONCE or name == TERNARY:
        yield from _made(one, last)


def taken_apart(code: bytes, address: int) -> Instruction | None:
    """The instruction that some bytes are, or None if the emulator knows it."""
    if code.lstrip(BEFORE)[:1] not in (*VEX, EVEX):
        return ASKS.get(code)
    reader = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    reader.detail = True
    one = next(reader.disasm(code, address), None)
    if one is None:
        return Instruction(code.hex(" "), len(code), ())
    if one.mnemonic[0] not in "vk" and one.mnemonic not in AT_ONCE:
        # It works on common registers.
        return None
    last = code[3] if code[:1] == EVEX else 0
    # What stands before a prefix is not looked at here, nor is a number in memory that is meant for
    # every lane.
    is_told = code[:1] in (*VEX, EVEX) and not last & 0x10
    return Instruction(one.mnemonic, one.size, tuple(_steps(one, last) if is_told else ()))


@cache
def unknown_in(program: Program, entry: int) -> dict[int, Instruction]:
    """The instructions of a function that the emulator does not know, by their addresses."""
    query = "SELECT address, length FROM instructions WHERE address >= ? AND address < ?"
    rows = chain.from_iterable(program.db.execute(query, span) for span in program.own(entry))
    found = {at: taken_apart(program.db.read(at, length), at) for at, length in rows}
    return {at: one for at, one in found.items() if one is not None}
