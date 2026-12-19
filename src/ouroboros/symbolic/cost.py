"""What symbolic execution of each block costs, in counts and not in seconds.

Every p-code operation has a weight: a copy is cheap, a multiply or a write to
memory makes formulas the solver pays for later. A run adds up, per block, how
often it was entered, the operations stepped, their weight and the questions
asked of the solver. Counts are the same on every machine, so the ranking of
blocks repeats exactly. The idea is the LIFT paper's (Wang et al., arXiv:2507.04931).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ouroboros.sleigh.types import OPCODE_NUMBERS

# What one question to the solver is taken to cost, in operation weights.
QUERY = 50
_WEIGHTS = {
    "INT_MULT": 8, "INT_DIV": 12, "INT_SDIV": 12, "INT_REM": 12, "INT_SREM": 12,
    "LOAD": 4, "STORE": 6, "CALLOTHER": 4,
    "INT_LEFT": 2, "INT_RIGHT": 2, "INT_SRIGHT": 2, "POPCOUNT": 3, "LZCOUNT": 3,
}  # fmt: skip
WEIGHT = {
    OPCODE_NUMBERS[name]: weight for name, weight in _WEIGHTS.items() if name in OPCODE_NUMBERS
}


@dataclass(slots=True)
class Block:
    address: int
    entered: int = 0
    operations: int = 0
    weight: int = 0
    queries: int = 0

    @property
    def cost(self) -> int:
        return self.weight + QUERY * self.queries


@dataclass(slots=True)
class Profile:
    """Counts for one run, by the address of the block they were spent in."""

    blocks: dict[int, Block] = field(default_factory=dict)

    def at(self, address: int) -> Block:
        return self.blocks.setdefault(address, Block(address))

    def costliest(self) -> list[Block]:
        """The blocks, dearest first; equal cost in address order."""
        return sorted(self.blocks.values(), key=lambda block: (-block.cost, block.address))

    @property
    def total(self) -> int:
        return sum(block.cost for block in self.blocks.values())
