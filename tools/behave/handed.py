"""What a code hands over on the stack: what is behind the addresses there that it passes.

Each code puts its variables where it likes. So the two are only held against each other from
such an address on, and from each address on that both have in what was found so far."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from heapq import heappop, heappush
from itertools import groupby, pairwise

from .program import PAGE
from .start import STACK, STACK_END


@dataclass(frozen=True, slots=True)
class Frame:
    """What is on the stack when a code calls somebody."""

    pages: Mapping[int, bytes]
    # The byte that is everywhere where nobody has written.
    blank: bytes

    def at(self, address: int, size: int) -> bytes:
        first = address & -PAGE
        pages = range(first, address + size, PAGE)
        held = b"".join(self.pages.get(page, self.blank * PAGE) for page in pages)
        return held[address - first :][:size]

    def changed(self, places: Mapping[int, int]) -> Frame:
        """The same with another byte in each of some places."""
        pages = {page: bytearray(self.at(page, PAGE)) for page in {at & -PAGE for at in places}}
        for at, byte in places.items():
            pages[at & -PAGE][at % PAGE] = byte
        return replace(self, pages={**self.pages, **{at: bytes(one) for at, one in pages.items()}})

    def replaced(self, old: bytes, new: bytes) -> Frame:
        """The same with other bytes in the place of some, wherever those are."""
        return replace(self, pages={at: one.replace(old, new) for at, one in self.pages.items()})


def _cut(first: int, last: int) -> Iterator[tuple[int, int]]:
    """From where to where each word goes in a part of memory."""
    if first < last:
        yield from pairwise([first, *range((first | 7) + 1, last, 8), last])


class Handed:
    """What is behind some addresses that the original and the C pass, each as one argument."""

    def __init__(
        self,
        one: Frame,
        other: Frame,
        passed: Mapping[int, tuple[int, int]],
        plain: Callable[[int], object],
    ) -> None:
        self.one, self.other, self.passed, self.plain = one, other, passed, plain
        # Where somebody can come to who is passed those, each with where the C has the same.
        self.places: dict[int, int] = {}
        self._follow()
        # Where the C has something else than what the original has written, and what.
        self.differences = {
            at: byte
            for mine, after in pairwise([*sorted(self.places), STACK_END])
            for word in self._words(mine, after)
            for at, byte in self._unlike(*word)
        }

    def _follow(self) -> None:
        """Find the places. Of two that the C could have for one, the nearer counts: what is
        far behind an address may belong to something else in each of the two."""
        waiting = [(0, *both) for both in sorted(self.passed.values())]
        while waiting:
            far, mine, its = heappop(waiting)
            if mine in self.places or not all(STACK <= at < STACK_END for at in (mine, its)):
                continue
            self.places[mine] = its
            for word, *both in self._words(mine, STACK_END):
                this, that = (int.from_bytes(each, "little") for each in both)
                heappush(waiting, (far + word - mine, this, that))

    def _words(self, mine: int, stop: int) -> Iterator[tuple[int, bytes, bytes]]:
        """The words from a place on that the original may have written: the place of each, what
        is there, and what the C has."""
        more = self.places[mine] - mine
        for page in sorted(self.one.pages):
            first, last = max(page, mine), min(page + PAGE, stop)
            this, that = self.one.at(first, last - first), self.other.at(first + more, last - first)
            for low, high in _cut(first, last):
                yield low, this[low - first : high - first], that[low - first : high - first]

    def _unlike(self, word: int, this: bytes, that: bytes) -> Iterator[tuple[int, int]]:
        """Where in a word the C has something else, and what. Nowhere if both lead to the same."""
        one, other = (self.plain(int.from_bytes(each, "little")) for each in (this, that))
        if one != other:
            both = enumerate(zip(this, that, strict=True), word)
            yield from ((at, b) for at, (a, b) in both if a not in (b, *self.one.blank))

    def words(self) -> Iterator[dict[int, int]]:
        """The differences, those in one word together."""
        for _, near in groupby(self.differences, lambda at: at & -8):
            yield {at: self.differences[at] for at in near}

    def told(self, word: Mapping[int, int]) -> str:
        """What somebody finds who looks at a word that differs."""
        first = min(word)
        start = max(at for at in self.places if at <= first)
        passed = [f"argument {at}" for at, (one, _) in self.passed.items() if one == start]
        place = max(first & -8, start)
        this, that = (each.at(place, 8)[::-1].hex() for each in (self.one, self.one.changed(word)))
        where = f"{place - start:#x} behind {', '.join(passed) or 'an address there'}"
        return f"{this} {where}, and with the C {that}"
