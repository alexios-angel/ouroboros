"""What both codes start from, made up from a number."""

from __future__ import annotations

import random
import struct
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from .listing import Kind
from .program import PAGE

# Where the addresses that are made up lead to, and how much memory is there.
FRESH, FRESH_SIZE = 0x6200_0000_0000, 64 * PAGE
# Numbers at which something often changes.
ODD = (0x7F, 0x80, 0xFF, 0x7FFF_FFFF, 0x8000_0000, 0xFFFF_FFFF)


def word(dice: random.Random, hints: Sequence[int] = ()) -> int:
    """A number of 64 bits. Half of them are addresses, so that what is read can be followed.
    `hints` are numbers that the function compares something with, or so it seems."""
    chance = dice.random()
    if hints and dice.random() < 0.2:
        return (dice.choice(hints) + dice.choice((-1, 0, 0, 1))) & (1 << 64) - 1
    if chance < 0.5:
        return FRESH + dice.randrange(FRESH_SIZE // 16) * 16
    if chance < 0.7:
        return dice.randrange(16)
    if chance < 0.8:
        return dice.randrange(16) | dice.randrange(16) << 32
    return 0 if chance < 0.85 else dice.getrandbits(64)


def filled(seed: int, start: int, hints: Sequence[int] = ()) -> bytes:
    """What a page holds that nobody has written to."""
    dice = random.Random(f"memory {seed} {start}")
    return struct.pack(f"<{PAGE // 8}Q", *(word(dice, hints) for _ in range(PAGE // 8)))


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
