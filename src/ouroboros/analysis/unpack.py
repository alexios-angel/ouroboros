"""Recover code a program decrypts or decompresses into itself at run time.

A packer leaves, in the file, code that is not the code that runs: a small
stub writes the real instructions into memory and jumps to them. `ouro` never
runs the program, so the stub is followed in the bounded emulator
(`emulation/vm.py`) over the binary's own bytes. What the stub writes is
captured, and when control is about to enter a written address the written
region is the recovered code. It is stored as an overlay (section 20 of
CLAUDE.md) so the ordinary disassembler and decompiler read it like any other
code, and a finding records where it came from.

Packers, licence checks and installers all do this, so a finding describes
what the program does to its own code and never judges it.
"""

from __future__ import annotations

from dataclasses import dataclass

from ouroboros.analysis.flow import function_containing
from ouroboros.analysis.session import Analysis
from ouroboros.emulation.vm import CALLED, INDIRECT, VM

UNPACKED = "code unpacked at run time"
PACKED = "packed, not unpacked"
# How many layers of a stub-unpacks-a-stub chain to follow.
LAYERS = 4
# The most bytes one recovered region may hold.
LARGEST = 0x10000

# Every byte a run wrote, by address; None where the value was not known.
Written = dict[int, int | None]


@dataclass(frozen=True, slots=True)
class Recovered:
    """One piece of code the program wrote and then ran."""

    address: int
    data: bytes
    entry: int
    writer: int

    @property
    def name(self) -> str:
        return f"unpacked_{self.entry:#x}"


def written_region(written: Written, entry: int) -> tuple[int, bytes] | None:
    """The unbroken run of written bytes around `entry`, or None if one is unknown."""
    low = entry
    while low - 1 in written:
        low -= 1
    data = bytearray()
    while (byte := written.get(low + len(data), -1)) != -1 and len(data) < LARGEST:
        if byte is None:
            return None
        data.append(byte)
    return (low, bytes(data)) if low <= entry < low + len(data) else None


def _follow(analysis: Analysis, start: int) -> tuple[Written, int | None]:
    """Emulate from `start`; give what was written and the written address control entered."""
    written: Written = {}
    entered: list[int] = []

    def note(vm: VM, address: int, size: int) -> None:
        for at in range(address, address + size):
            written[at] = vm.read_memory(at, 1)

    def before(vm: VM, pc: int) -> bool:
        # Stop when the next instruction is one the program itself wrote.
        if pc in written:
            entered.append(pc)
        return pc not in written

    vm = VM(analysis)
    vm.trust_writable = True
    vm.on_store = note
    vm.pre.append(before)
    why = vm.run(start)
    if entered:
        return written, entered[0]
    # A call or computed jump stops the run first, with the destination in `target`.
    if why in (CALLED, INDIRECT) and vm.target in written:
        return written, vm.target
    return written, None


def recover(analysis: Analysis, start: int, layers: int = LAYERS) -> list[Recovered]:
    """Follow the unpacker at `start` and store each piece of code it writes then runs.

    Each piece becomes an overlay of the project file and a function queued
    for disassembly, with a finding that names its writer and its entry.
    """
    program = analysis.program
    found: list[Recovered] = []
    seen = {start}
    for _ in range(layers):
        written, entry = _follow(analysis, start)
        if entry is None:
            break
        region = written_region(written, entry)
        if region is None:
            program.add_finding(start, PACKED, f"the code at {entry:#x} is written with unknowns")
            break
        writer = function_containing(analysis, start) or start
        piece = Recovered(*region, entry, writer)
        program.add_recovered(piece.address, piece.data, source=start, writer=writer)
        program.add_finding(
            entry, UNPACKED, f"{len(piece.data)} bytes written by {writer:#x}, entered here"
        )
        program.add_symbol(entry, piece.name, "function")
        program.add_entry(entry, piece.name)
        # A call target in data may already be a function named after the
        # buffer it is written into; now that it holds code, it is named as code.
        if not program.add_function(entry, piece.name):
            program.rename_function(entry, piece.name)
        analysis.schedule("disassemble", entry)
        analysis.schedule("function", entry)
        found.append(piece)
        if entry in seen:
            break
        seen.add(entry)
        # The recovered code may itself unpack another layer.
        start = entry
    return found


def unpack_all(analysis: Analysis) -> list[Recovered]:
    """Unpack from every function that calls or jumps into writable memory.

    Code is not in the file there, so something has to write it first. Other
    functions are not emulated, which keeps this cheap.
    """
    rows = analysis.program.execute(
        "SELECT DISTINCT b.function FROM xrefs x"
        " JOIN blocks b ON b.start <= x.source AND x.source < b.stop"
        " JOIN segments g ON g.start <= x.target AND x.target < g.start + g.size"
        " WHERE x.kind IN ('call', 'jump') AND g.writable = 1 AND b.function IS NOT NULL"
        " ORDER BY b.function"
    ).fetchall()
    return [piece for (function,) in rows for piece in recover(analysis, function)]
