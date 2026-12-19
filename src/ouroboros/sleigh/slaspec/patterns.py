"""Bit patterns over the instruction bytes and the context register.

A block is a mask and a value over a run of bytes, held as integers whose
most significant byte is the first byte of the run. A pattern is a list of
alternatives, each one an instruction block and a context block that must
both match.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Block:
    """A mask and a value over `size` bytes."""

    size: int = 0
    mask: int = 0
    value: int = 0

    def widened(self, size: int) -> Block:
        if size <= self.size:
            return self
        shift = 8 * (size - self.size)
        return Block(size, self.mask << shift, self.value << shift)

    def shifted(self, count: int) -> Block:
        """The same block starting `count` bytes later."""
        return Block(self.size + count, self.mask, self.value) if self.mask else self

    def both(self, other: Block) -> Block | None:
        """The block that matches when both do, or nothing if they cannot."""
        size = max(self.size, other.size)
        a, b = self.widened(size), other.widened(size)
        if (a.value ^ b.value) & a.mask & b.mask:
            return None
        return Block(size, a.mask | b.mask, a.value | b.value)

    def common(self, other: Block) -> Block:
        """What both blocks demand alike."""
        size = max(self.size, other.size)
        a, b = self.widened(size), other.widened(size)
        mask = a.mask & b.mask & ~(a.value ^ b.value)
        return Block(size, mask, a.value & mask)

    def specializes(self, other: Block) -> bool:
        """Whether everything this block matches, `other` matches too."""
        size = max(self.size, other.size)
        a, b = self.widened(size), other.widened(size)
        return b.mask & ~a.mask == 0 and (a.value ^ b.value) & b.mask == 0

    def bits(self, start: int, count: int) -> tuple[int, int]:
        """Mask and value of `count` bits from bit `start`, counted from the first byte's top."""
        down = 8 * self.size - start - count
        field = (1 << count) - 1
        if down >= 0:
            return (self.mask >> down) & field, (self.value >> down) & field
        return (self.mask << -down) & field, (self.value << -down) & field

    def trimmed(self) -> tuple[int, int, int, int]:
        """Byte offset of the first masked byte, the byte count to the last, mask and value."""
        if not self.mask:
            return 0, 0, 0, 0
        raw = self.mask.to_bytes(self.size, "big")
        first = next(i for i, byte in enumerate(raw) if byte)
        last = max(i for i, byte in enumerate(raw) if byte)
        down = 8 * (self.size - 1 - last)
        return first, last - first + 1, self.mask >> down, self.value >> down


EMPTY = Block()


@dataclass(frozen=True, slots=True)
class Case:
    """One alternative: what the instruction bytes and the context must hold."""

    instruction: Block = EMPTY
    context: Block = EMPTY
    # What it was built from: "i" instruction bits only, "c" context bits only, "b" both.
    # The reference keeps this apart from the bits, and it decides how a case that
    # demands nothing is written.
    kind: str = "i"

    def both(self, other: Case, shift: int = 0) -> Case | None:
        instruction = self.instruction.both(other.instruction.shifted(shift))
        context = self.context.both(other.context)
        if instruction is None or context is None:
            return None
        return Case(instruction, context, self.kind if self.kind == other.kind else "b")

    def common(self, other: Case) -> Case:
        kinds = self.kind + other.kind
        kind = "i" if "i" in kinds else "c" if "c" in kinds else "b"
        return Case(
            self.instruction.common(other.instruction), self.context.common(other.context), kind
        )

    def simplified(self) -> Case:
        """A case built from both that demands nothing of one side is of the other kind."""
        if self.kind != "b" or (self.instruction.mask and self.context.mask):
            return self
        return Case(
            self.instruction,
            self.context,
            "c" if self.instruction.mask == 0 != self.context.mask else "i",
        )

    def specializes(self, other: Case) -> bool:
        return self.instruction.specializes(other.instruction) and self.context.specializes(
            other.context
        )


@dataclass(frozen=True, slots=True)
class Pattern:
    """Alternatives, with the tokens they are known to cover.

    `tokens` names each token read, with its size in bytes. An ellipsis says
    more may sit on that side, so nothing can be placed after (or before) it
    by counting.
    """

    cases: tuple[Case, ...] = (Case(),)
    tokens: tuple[tuple[str, int], ...] = ()
    left: bool = False
    right: bool = False

    @property
    def length(self) -> int:
        """The least number of instruction bytes."""
        return sum(size for _, size in self.tokens)

    def _overlaid(self, other: Pattern, cases: tuple[Case, ...]) -> Pattern:
        """Both patterns start at the same byte; the longer one says how far they reach."""
        if len(self.tokens) == len(other.tokens):
            right = self.right or other.right
        else:
            right = self.right if len(self.tokens) > len(other.tokens) else other.right
        tokens = self.tokens if len(self.tokens) >= len(other.tokens) else other.tokens
        return Pattern(cases, tokens, self.left or other.left, right)

    def simplified(self) -> Pattern:
        cases = tuple(case.simplified() for case in self.cases)
        return Pattern(cases, self.tokens, self.left, self.right)

    def and_(self, other: Pattern) -> Pattern:
        cases = tuple(
            made for a in self.cases for b in other.cases if (made := a.both(b)) is not None
        )
        return self._overlaid(other, cases)

    def or_(self, other: Pattern) -> Pattern:
        return self._overlaid(other, self.cases + other.cases)

    def then(self, other: Pattern) -> Pattern:
        if self.right or other.left:
            # Where the right side starts is not known, so it cannot narrow the match.
            return Pattern(self.cases, self.tokens, self.left, True)
        cases = tuple(
            made
            for a in self.cases
            for b in other.cases
            if (made := a.both(b, self.length)) is not None
        )
        return Pattern(cases, self.tokens + other.tokens, self.left, other.right)

    def common(self, other: Pattern) -> Pattern:
        """One alternative that every alternative of both satisfies."""
        merged = self.cases[0] if self.cases else Case()
        for case in (*self.cases[1:], *other.cases):
            merged = merged.common(case)
        shared = 0
        for mine, theirs in zip(self.tokens, other.tokens, strict=False):
            if mine != theirs:
                break
            shared += 1
        right = self.right or other.right
        if shared < len(self.tokens) or shared < len(other.tokens):
            right = True
        return Pattern((merged,), self.tokens[:shared], self.left or other.left, right)


def token_block(size: int, big: bool, low: int, high: int, value: int) -> Block:
    """The block for bits `low` to `high` of a token of `size` bytes holding `value`."""
    mask = 0
    found = 0
    for bit in range(low, high + 1):
        byte = size - 1 - bit // 8 if big else bit // 8
        place = 8 * (size - 1 - byte) + bit % 8
        mask |= 1 << place
        found |= ((value >> (bit - low)) & 1) << place
    return Block(size, mask, found)


def context_block(low: int, high: int, value: int) -> Block:
    """The block for context bits `low` to `high`, bit 0 being the register's top bit."""
    size = high // 8 + 1
    width = high - low + 1
    down = 8 * size - 1 - high
    field = (1 << width) - 1
    return Block(size, field << down, (value & field) << down)
