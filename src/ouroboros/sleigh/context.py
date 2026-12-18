"""The decoder state that is not in the instruction bytes.

SLEIGH calls it the context register: Thumb mode on ARM, address and operand
size on x86. It is kept as one integer whose most significant bit is bit zero
of the first context word, which is how the specification numbers its bits.
"""

from __future__ import annotations

from bisect import bisect_right, insort


class ContextDatabase:
    """The context value at every address.

    Starts as one default value. An instruction can commit a new value from
    some address on; it holds until the next address that has its own.
    """

    __slots__ = ("_starts", "_values", "changes", "default")

    def __init__(self, default: int) -> None:
        self.default = default
        self._starts: list[int] = []
        self._values: dict[int, int] = {}
        # How many values were set.
        self.changes = 0

    def get(self, address: int) -> int:
        at = bisect_right(self._starts, address)
        return self._values[self._starts[at - 1]] if at else self.default

    def everywhere(self) -> int | None:
        """The value at every address, while no address has one of its own."""
        return None if self._starts else self.default

    def set(self, address: int, mask: int, value: int) -> None:
        """From `address` on, the bits of `mask` take the bits of `value`."""
        current = self.get(address)
        if address not in self._values:
            insort(self._starts, address)
        self._values[address] = (current & ~mask) | (value & mask)
        self.changes += 1
