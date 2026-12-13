"""Recover code a program decrypts or decompresses into itself at run time.

A packer leaves, in the file, code that is not the code that runs: a small
stub writes the real instructions into memory and jumps to them. `ouro` never
runs the program, so the stub is followed in the bounded emulator
(`emulation/vm.py`) over the binary's own bytes. What the stub writes is
captured, and when control is about to enter a written address the written
region is the recovered code. It is stored as an overlay (section 20 of
CLAUDE.md) so the ordinary disassembler and decompiler read it like any other
code, and a finding records where it came from.

This is generic unpacking for analysis on harmless fixtures; packers, benign
licence checks and installers all do it, so a finding describes what the
program does to its own code and never judges it (section 11 item 8).
"""

from __future__ import annotations

from ouroboros.analysis.flow import function_containing
from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.emulation.vm import CALLED, INDIRECT, VM

UNPACKED = "code unpacked at run time"
PACKED = "packed, not unpacked"
# How many layers of a stub-unpacks-a-stub chain to follow.
DEPTH = 4
# The most bytes one recovered region may hold.
MOST = 0x10000


def _region(written: dict[int, int | None], entry: int) -> tuple[int, bytes] | None:
    """The contiguous written bytes around `entry`, or None if any byte is unknown."""
    low = entry
    while low - 1 in written:
        low -= 1
    data = bytearray()
    at = low
    while at in written and len(data) < MOST:
        byte = written[at]
        if byte is None:
            return None
        data.append(byte)
        at += 1
    return (low, bytes(data)) if low <= entry < at else None


def recover(analysis: Analysis, entry: int, depth: int = DEPTH) -> list[tuple[int, bytes]]:
    """Emulate the unpacker at `entry` and return each (address, bytes) it writes then runs.

    Each recovered region is stored as an overlay and scheduled for
    disassembly; a finding records the writer and the entry into it.
    """
    program = analysis.program
    found: list[tuple[int, bytes]] = []
    start = entry
    seen: set[int] = set()
    for _ in range(depth):
        vm = VM(analysis)
        vm.trust_writable = True
        written: dict[int, int | None] = {}
        entered: list[int] = []

        def note(_vm: VM, address: int, size: int, store: dict[int, int | None] = written) -> None:
            for index in range(size):
                store[address + index] = _vm.read_memory(address + index, 1)

        def arrived(
            _vm: VM, pc: int, store: dict[int, int | None] = written, seen: list[int] = entered
        ) -> bool:
            # Control about to run a byte the program itself wrote: unpacked code.
            if pc in store:
                seen.append(pc)
                return False
            return True

        vm.on_store = note
        vm.pre.append(arrived)
        why = vm.run(start)
        # A branch into the code is caught by the hook; a call or computed jump
        # stops the run first, with the destination in `target`.
        if entered:
            target = entered[0]
        elif why in (CALLED, INDIRECT) and vm.target is not None and vm.target in written:
            target = vm.target
        else:
            break
        region = _region(written, target)
        if region is None:
            program.add_finding(start, PACKED, f"the code at {target:#x} is written with unknowns")
            break
        base, data = region
        program.add_recovered(base, data, source=start, writer=start)
        writer = function_containing(analysis, start)
        program.add_finding(
            target, UNPACKED, f"{len(data)} bytes written by {writer or start:#x}, entered here"
        )
        name = f"unpacked_{target:#x}"
        program.add_symbol(target, name, "function")
        program.add_entry(target, name)
        # A call target in data may already be a function named after the data
        # symbol (e.g. the buffer it is written into); its name is now the code.
        if not program.add_function(target, name):
            program.rename_function(target, name)
        analysis.schedule("disassemble", target)
        analysis.schedule("function", target)
        found.append((base, data))
        if target in seen:
            break
        seen.add(target)
        start = target
    return found


@register_analyzer
class Unpack:
    """Recovers code written and then run, for functions that write and jump indirectly."""

    name = "unpack"
    priority = 58

    def seed(self, analysis: Analysis) -> None:
        # Emulating a function is not cheap, so plain analysis does not unpack;
        # `ouro unpack` asks for it. This keeps section 12's "nothing slows
        # plain decompilation" rule.
        pass

    def run(self, analysis: Analysis, address: int) -> None:
        pass


def unpack_all(analysis: Analysis) -> list[tuple[int, bytes]]:
    """Try to unpack from every function that transfers control through a value.

    A function with only ordinary calls and jumps writes nothing it runs, so
    `recover` returns at once; the cost falls on the few that compute a target.
    """
    program = analysis.program
    found: list[tuple[int, bytes]] = []
    candidates = {
        row[0]
        for row in program.execute(
            # A call or jump to an address in a writable segment: real code
            # is not in the file there, so something writes it first.
            "SELECT b.function FROM instructions i"
            " JOIN blocks b ON b.start <= i.address AND i.address < b.stop"
            " JOIN xrefs x ON x.source = i.address AND x.kind IN ('call', 'jump')"
            " JOIN segments g ON g.start <= x.target AND x.target < g.start + g.size"
            " WHERE g.writable = 1"
        ).fetchall()
        if row[0] is not None
    }
    for function in sorted(candidates):
        found.extend(recover(analysis, function))
    return found
