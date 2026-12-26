"""A function of the program, run by itself in the emulator to see what it gives.

It may store nowhere but on its own stack, and what it reads of memory that the file does
not fix is noted. Its number of arguments is read from which argument registers its code
reads before it writes them.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from ouroboros.db.program import ProgramDB
from ouroboros.emulation.threads import STACK_TOP
from ouroboros.emulation.vm import VM
from ouroboros.passes.machine.evaluate import Memory
from ouroboros.sleigh.types import OPCODES, Varnode

# Where a run of a function may store: its own stack.
STACK_FLOOR = STACK_TOP - 0x10_0000
STACK_CEILING = STACK_TOP + 0x1000


class Impure(Exception):
    """A run stored outside its own stack."""


class Probe(VM):
    """The emulator, noting each byte a run reads outside its stack that the file does not
    fix."""

    __slots__ = ("read",)

    def begin(self, arguments: Sequence[int], memory: Memory, budget: int) -> Memory:
        """Make ready to run a function on `arguments` over a copy of `memory`, which is
        given back."""
        conventions = self.analysis.conventions
        copy = memory.copied()
        self.read = set()
        self._memory = copy
        self.budget = budget
        self.set_register(conventions.stack_pointer, STACK_TOP - self.analysis.pointer_size)
        for name, value in zip(conventions.default.integer_arguments, arguments, strict=False):
            self.set_register(name, value)
        return copy

    def read_memory(self, address: int, size: int) -> int | None:
        # ponytail: whether the file fixes a read is asked of its first byte only.
        if not STACK_FLOOR <= address < STACK_CEILING and unfixed(self.analysis.program, address):
            self.read.update(range(address, address + size))
        return super().read_memory(address, size)


def stored(vm: VM, address: int, size: int) -> None:
    if not STACK_FLOOR <= address < STACK_CEILING:
        raise Impure


def unfixed(program: ProgramDB, address: int) -> bool:
    """Whether a byte may be other than the file has it: writable, or in no segment."""
    segment = program.segment_at(address)
    return segment is None or segment.writable


def first_reads(registers: list[Varnode], code: Iterable[tuple[int, list[Any]]]) -> int:
    """One more than the last of `registers` read before it is written, in `code`."""
    written: set[int] = set()
    read: set[int] = set()
    for _, ops in code:
        for op in ops:
            read |= {i for i in overlapped(registers, inputs(op)) if i not in written}
            written |= set(overlapped(registers, [op.output] if op.output else []))
    return max(read) + 1 if read else 0


def inputs(op: Any) -> Sequence[Varnode]:
    """What an operation reads: nothing for a register taken from itself or exclusive-ored
    with itself, which is how a compiler writes zero."""
    zeroing = OPCODES[op.opcode] in ("INT_XOR", "INT_SUB")
    return () if zeroing and len(op.inputs) == 2 and op.inputs[0] == op.inputs[1] else op.inputs


def overlapped(registers: list[Varnode], varnodes: Sequence[Varnode]) -> list[int]:
    """Which of `registers` share a byte with one of `varnodes`."""
    return [
        index
        for index, register in enumerate(registers)
        if any(
            varnode.space == register.space
            and varnode.offset < register.offset + register.size
            and register.offset < varnode.offset + varnode.size
            for varnode in varnodes
        )
    ]
