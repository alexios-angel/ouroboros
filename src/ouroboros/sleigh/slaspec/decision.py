"""Builds the tree that picks a constructor from the bits of an instruction.

An inner node reads a few bits of the instruction or of the context and has
one child per value. A leaf lists constructors with the full pattern each one
needs; the decoder takes the first that matches, so a pattern that demands
more comes before one that demands less.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import log

from ouroboros.sleigh.slaspec.patterns import Case

Pair = tuple[int, Case]
WIDEST = 8


@dataclass(slots=True)
class Node:
    on_context: bool = False
    start: int = 0
    size: int = 0
    children: list[Node] | None = None
    pairs: list[Pair] | None = None
    count: int = 0


def _bins(pairs: list[Pair], on_context: bool, start: int, size: int) -> list[list[Pair]]:
    bins: list[list[Pair]] = [[] for _ in range(1 << size)]
    full = (1 << size) - 1
    for pair in pairs:
        block = pair[1].context if on_context else pair[1].instruction
        mask, value = block.bits(start, size)
        if mask == full:
            bins[value].append(pair)
        else:
            # Bits the pattern leaves open send it down every branch they allow.
            for choice in range(1 << size):
                if choice & mask == value:
                    bins[choice].append(pair)
    return bins


def _score(fields: list[tuple[int, int]], start: int, size: int, width: int) -> tuple[int, float]:
    """How many patterns fix every bit of a field, and how evenly it spreads those.

    The score is below zero when the field tells nothing apart.
    """
    down = width - start - size
    full = (1 << size) - 1
    counts: dict[int, int] = {}
    for mask, value in fields:
        if (mask >> down) & full == full:
            key = (value >> down) & full
            counts[key] = counts.get(key, 0) + 1
    total = sum(counts.values())
    if not total or max(counts.values()) >= len(fields):
        return total, -1.0
    # Summed in order of the field's value and divided at the end, as the reference
    # does, so that two fields that tie there tie here.
    score = 0.0
    for key in sorted(counts):
        share = counts[key] / total
        score -= share * log(share)
    return total, score / log(2.0)


def _choose(pairs: list[Pair]) -> tuple[bool, int, int] | None:
    """The field to branch on, chosen the way the reference compiler chooses.

    Single bits are tried first: a bit more patterns fix wins over one fewer
    fix, and among equals the more even split wins. Wider fields, up to a
    byte, are then taken when they split more evenly and no fewer patterns
    fix them. The context is looked at before the instruction, and the first
    of two equal fields is kept.
    """
    sides = []
    for on_context in (True, False):
        blocks = [p[1].context if on_context else p[1].instruction for p in pairs]
        size = max(block.size for block in blocks)
        fields = [(b.mask, b.value) for b in (block.widened(size) for block in blocks)]
        fixed = [
            sum((mask >> (8 * size - 1 - bit)) & 1 for mask, _ in fields) for bit in range(8 * size)
        ]
        sides.append((on_context, 8 * size, fields, fixed))
    best: tuple[bool, int, int] | None = None
    high = 0.0
    most = 1
    for on_context, width, fields, fixed in sides:
        for start in range(width):
            count = fixed[start]
            if count < most:
                continue
            _, score = _score(fields, start, 1, width)
            if (count > most and score > 0) or score > high:
                high, most, best = score, max(count, most), (on_context, start, 1)
    for on_context, width, fields, fixed in sides:
        for size in range(2, WIDEST + 1):
            for start in range(width - size + 1):
                # A field is fixed by no more patterns than its scarcest bit.
                if min(fixed[start : start + size]) < most:
                    continue
                count, score = _score(fields, start, size, width)
                if count >= most and score > high:
                    high, best = score, (on_context, start, size)
    return best if high > 0 else None


def _ordered(pairs: list[Pair]) -> list[Pair]:
    """Constructor order, but with a pattern ahead of the first one it is a special case of."""
    result: list[Pair] = []
    for pair in pairs:
        place = len(result)
        for index, other in enumerate(result):
            if pair[1].specializes(other[1]):
                place = index
                break
        result.insert(place, pair)
    return result


def build(pairs: list[Pair]) -> Node:
    chosen = _choose(pairs) if len(pairs) > 1 else None
    if chosen is None:
        return Node(pairs=_ordered(pairs), count=len(pairs))
    on_context, start, size = chosen
    children = [build(entries) for entries in _bins(pairs, on_context, start, size)]
    return Node(on_context, start, size, children, None, len(pairs))
