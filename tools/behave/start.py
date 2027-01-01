"""What both codes start from, made up from a number."""

from __future__ import annotations

import random
import struct
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache, lru_cache

from .listing import Kind
from .program import PAGE

# How many words a page has.
WORDS = PAGE // 8
# Where the addresses that are made up lead to, and how much memory is there.
FRESH, FRESH_SIZE = 0x6200_0000_0000, 64 * PAGE
# The stack: its lowest address, where it is at the start, and where it ends. There is room
# for C that has arrays of many GiB in its frame and uses little of them. A caller has it at
# a number that can be divided by 16 and then pushes the address to return to, and compilers
# count on that.
STACK, TOP, STACK_END = 0x6F00_0000_0000, 0x7000_0080_0008, 0x7000_0081_0000
# Numbers at which something often changes.
ODD = (0x7F, 0x80, 0xFF, 0x7FFF_FFFF, 0x8000_0000, 0xFFFF_FFFF)


def is_stack(address: int) -> bool:
    return STACK <= address < STACK_END


def word(dice: random.Random, hints: Sequence[int] = ()) -> int:
    """A number of 64 bits. Half of them are addresses, so that what is read can be followed.
    `hints` are numbers that the function compares something with, or so it seems."""
    if hints and dice.random() < 0.2:
        return near(dice, hints)
    chance = dice.random()
    if chance < 0.5:
        return FRESH + dice.randrange(FRESH_SIZE // 16) * 16
    if chance < 0.7:
        return dice.randrange(16)
    if chance < 0.8:
        # Two of 32 bits, some of them below zero.
        return dice.randrange(-8, 16) & 0xFFFF_FFFF | (dice.randrange(-8, 16) & 0xFFFF_FFFF) << 32
    return 0 if chance < 0.85 else dice.getrandbits(64)


def near(dice: random.Random, hints: Sequence[int]) -> int:
    """A number that the function knows, or one beside it."""
    return (dice.choice(hints) + dice.choice((-1, 0, 0, 1))) & (1 << 64) - 1


@cache
def store(seed: int) -> list[bytes]:
    """The pages that the memory of a start is put together from. To make up each word of
    every page would take most of the time there is."""
    dice = random.Random(f"memory {seed}")
    return [struct.pack(f"<{WORDS}Q", *(word(dice) for _ in range(WORDS))) for _ in range(16)]


@lru_cache(maxsize=4096)
def filled(seed: int, start: int, hints: tuple[int, ...] = ()) -> bytes:
    """What a page holds that nobody has written to: one of the store, begun at some word of
    it, and here and there a number that the function knows."""
    dice = random.Random(f"memory {seed} {start}")
    page, turn = dice.choice(store(seed)), 8 * dice.randrange(WORDS)
    data = bytearray(page[turn:] + page[:turn])
    for _ in range(WORDS // 5 if hints else 0):
        at = 8 * dice.randrange(WORDS)
        data[at : at + 8] = near(dice, hints).to_bytes(8, "little")
    return bytes(data)


def packed(number: float, kind: Kind) -> int:
    """The bits of a real number."""
    return int.from_bytes(struct.pack("<f" if kind.bits == 32 else "<d", number), "little")


def made_up(dice: random.Random, kind: Kind, hints: Sequence[int] = ()) -> int:
    """A value of a kind, as it is in a register: what is above it can be anything."""
    if kind.real:
        return packed(dice.choice((0.0, 1.0, -1.5, 3.25, 1e6, dice.uniform(-100, 100))), kind)
    if kind.bits > 32:
        high = word(dice, hints) << 64 if kind.bits == 128 else 0
        return high | (FRESH + dice.randrange(256) * 16 if kind.leads else word(dice, hints))
    number = dice.choice(
        (
            dice.randrange(8),
            dice.randrange(20),
            dice.choice(ODD) ^ dice.randrange(8),
            dice.getrandbits(32),
            dice.choice(hints or ODD) + dice.choice((-1, 0, 1)),
        )
    )
    # Who calls makes a smaller number one of 32 bits, with its sign if it has one.
    number &= (1 << kind.bits) - 1
    if kind.signed and number >> kind.bits - 1:
        number |= -(1 << kind.bits) & 0xFFFF_FFFF
    return dice.getrandbits(32) << 32 | number


@dataclass(frozen=True, slots=True)
class Start:
    """What both codes start from."""

    seed: int
    given: tuple[int, ...]
    hints: tuple[int, ...] = ()
    # The pages that somebody has written to before, and where the stack is.
    memory: Mapping[int, bytes] = field(default_factory=dict)
    top: int = TOP
    # What is in the frame of the function that the code is a piece of, by its place.
    frame: Mapping[int, int] = field(default_factory=dict)

    @classmethod
    def of(cls, seed: int, takes: Sequence[Kind], hints: tuple[int, ...] = ()) -> Start:
        dice = random.Random(f"given {seed}")
        return cls(seed, tuple(made_up(dice, kind, hints) for kind in takes), hints)


def places(takes: Sequence[Kind | None]) -> Iterator[tuple[str, int]]:
    """Where a caller puts each argument (System V's rules): the kind of place, and which."""
    counts = Counter[str]()
    for kind in takes:
        size = 2 if kind and kind.bits == 128 else 1
        where = "real" if kind and kind.real else "whole"
        if counts[where] + size > (8 if where == "real" else 6):
            where = "above"
            counts[where] += counts[where] % size
        yield where, counts[where]
        counts[where] += size
