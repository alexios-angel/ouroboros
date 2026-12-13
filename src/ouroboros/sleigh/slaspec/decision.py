"""Builds the tree that picks a constructor from the bits of an instruction.

An inner node reads a few bits of the instruction or of the context and has
one child per value. A leaf lists constructors with the full pattern each one
needs; the decoder takes the first that matches, so a pattern that demands
more comes before one that demands less.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import log2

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
    """How many patterns fix every bit of a field, and how evenly it spreads those."""
    down = width - start - size
    full = (1 << size) - 1
    counts: dict[int, int] = {}
    for mask, value in fields:
        if (mask >> down) & full == full:
            key = (value >> down) & full
            counts[key] = counts.get(key, 0) + 1
    total = sum(counts.values())
    if not total:
        return 0, -1.0
    return total, -sum(n / total * log2(n / total) for n in counts.values())


def _choose(pairs: list[Pair]) -> tuple[bool, int, int] | None:
    """The field to branch on: one fixed by the most patterns, then the most even."""
    sides = []
    for on_context in (False, True):
        blocks = [p[1].context if on_context else p[1].instruction for p in pairs]
        size = max(block.size for block in blocks)
        fields = [(b.mask, b.value) for b in (block.widened(size) for block in blocks)]
        fixed = [
            sum((mask >> (8 * size - 1 - bit)) & 1 for mask, _ in fields) for bit in range(8 * size)
        ]
        sides.append((on_context, 8 * size, fields, fixed))
    most = max((max(fixed, default=0) for _, _, _, fixed in sides), default=0)
    best: tuple[float, bool, int, int] | None = None
    for on_context, width, fields, fixed in sides:
        for start in range(width):
            for size in range(1, min(WIDEST, width - start) + 1):
                # A wider field is fixed by no more patterns than its scarcest bit.
                if fixed[start + size - 1] < most:
                    break
                count, score = _score(fields, start, size, width)
                if count >= most and score > 0 and (best is None or score > best[0]):
                    best = (score, on_context, start, size)
    return None if best is None else best[1:]


def _ordered(pairs: list[Pair]) -> list[Pair]:
    """Constructor order, but with a pattern ahead of every one it is a special case of."""
    result: list[Pair] = []
    for pair in pairs:
        if pair in result:
            continue
        place = len(result)
        for index, other in enumerate(result):
            if pair[1].specializes(other[1]) and not other[1].specializes(pair[1]):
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
