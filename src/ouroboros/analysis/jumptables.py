"""Finds where a computed jump can go by running the code before it for each index.

A `switch` compiles to a bounds check and a jump through a table. The targets
are found without knowing the table's layout: the emulator runs from the
bounds check to the jump once for every index, and the check itself says when
the table has ended.
"""

from __future__ import annotations

from ouroboros.analysis.dataflow.graph import function_graph
from ouroboros.analysis.flow import function_containing
from ouroboros.analysis.session import Analysis
from ouroboros.analysis.vsa import jump_targets as value_set_targets
from ouroboros.core.registry import register_analyzer
from ouroboros.emulation.vm import INDIRECT, STOPPED, VM
from ouroboros.sleigh.types import Varnode
from ouroboros.symbolic.call import jump_targets

# How many instructions before the jump may belong to the switch.
LOOKBACK = 12
MAX_CASES = 1024
# Stand-in values for registers whose real contents are unknown.
FAKE_BASE = 0x7FF000000000
FAKE_STEP = 0x100000


def _linear_predecessors(analysis: Analysis, address: int) -> list[int]:
    """The instructions that run straight into `address`, nearest first."""
    program = analysis.program
    found = []
    while len(found) < LOOKBACK:
        row = program.instruction_containing(address - 1)
        if row is None or row.address + row.length != address or not row.fallthrough:
            break
        found.append(row.address)
        address = row.address
    return found


def _record(analysis: Analysis, address: int, targets: list[int]) -> None:
    program = analysis.program
    for target in targets:
        program.add_xref(address, target, "jump")
        analysis.schedule("disassemble", target)
    row = program.execute(
        "SELECT function FROM blocks WHERE start <= ? ORDER BY start DESC LIMIT 1", (address,)
    ).fetchone()
    if row is not None:
        analysis.schedule("function", row[0])


@register_analyzer
class ValueSetJumps:
    """Resolves a computed jump from the values its address can hold.

    It runs after the functions are known, on the jumps the emulating
    analyzer above could not bound: an index limited by a mask, say, with no
    comparison to start from.
    """

    name = "valuesets"
    priority = 21

    def seed(self, analysis: Analysis) -> None:
        pass

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        if any(x.kind == "jump" for x in program.xrefs_from(address)):
            return
        entry = function_containing(analysis, address)
        function = None if entry is None else program.function_at(entry)
        if entry is None or function is None or function.thunk is not None:
            # A thunk's jump goes where the loader says, not through a table.
            return
        targets = value_set_targets(analysis, function_graph(analysis, entry)).get(address)
        if not targets:
            # Last, walk the function with unknown arguments and ask the solver.
            targets = jump_targets(analysis, entry, address)
            executable = all(
                (segment := program.segment_at(t)) is not None and segment.executable
                for t in targets or ()
            )
            targets = targets if executable else None
        if targets and 2 <= len(targets) <= MAX_CASES:
            _record(analysis, address, targets)


@register_analyzer
class JumpTableAnalyzer:
    name = "jumptable"
    priority = 15

    def seed(self, analysis: Analysis) -> None:
        pass

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        if any(x.kind == "jump" for x in program.xrefs_from(address)):
            return
        targets = self.targets(analysis, address)
        if len(targets) < 2:
            # Left for the value sets, once the function around the jump is known.
            analysis.schedule("valuesets", address)
            return
        _record(analysis, address, targets)

    def targets(self, analysis: Analysis, address: int) -> list[int]:
        """The distinct addresses the computed jump at `address` can reach, in index order."""
        program = analysis.program
        before = _linear_predecessors(analysis, address)
        # Start from each conditional branch behind the jump, nearest first,
        # and from the instruction before it, which is usually the comparison.
        starts = []
        for index, candidate in enumerate(before):
            row = program.instruction_at(candidate)
            if row is not None and "b" in row.flow:
                starts.extend(reversed(before[index : index + 3]))
        ram = analysis.language.default_space.index
        for start in dict.fromkeys(starts):
            inside = {a for a in before if a >= start} | {address}
            # First see which registers the code reads without setting them.
            # One of them may be the index.
            base = VM(analysis)
            base.budget = 400
            probe = base.fork()
            probe.unknown_reads = []
            probe.run(start, _Leaves(inside))
            registers = [v for v in probe.unknown_reads if v.space != ram]
            for candidate in registers + [self._widen(analysis, v) for v in registers]:
                found = self._enumerate(base, start, address, inside, candidate)
                if len(found) >= 2:
                    return found
            # Otherwise the index is in memory, at an address built from those
            # registers: unoptimised code keeps it on the stack. Give each
            # register a made-up value so that the address becomes known.
            for number, register in enumerate(registers):
                base.assign(self._widen(analysis, register), FAKE_BASE + number * FAKE_STEP)
            probe = base.fork()
            probe.unknown_reads = []
            probe.run(start, _Leaves(inside))
            for candidate in probe.unknown_reads:
                found = self._enumerate(base, start, address, inside, candidate)
                if len(found) >= 2:
                    return found
        return []

    def _widen(self, analysis: Analysis, register: Varnode) -> Varnode:
        """The pointer sized register that holds `register`."""
        size = analysis.pointer_size
        if register.size >= size:
            return register
        return Varnode(register.space, register.offset - register.offset % size, size)

    def _enumerate(
        self, base: VM, start: int, jump: int, inside: set[int], index: Varnode
    ) -> list[int]:
        """Where the jump goes for each number of `index`, from the least the check lets by.

        That is most often zero. Where the number is still to be made one from zero up, as
        `x + 3` of a `switch` whose first case is -3, there are cases below zero as well.
        """
        found, _ = self._walk(base, start, jump, inside, index, range(MAX_CASES))
        if found:
            below, ended = self._walk(base, start, jump, inside, index, range(-1, -MAX_CASES, -1))
            # Without a check there, what is before the table was read as part of it.
            found = [*reversed(below), *found] if ended else found
        return list(dict.fromkeys(found))

    def _walk(
        self, base: VM, start: int, jump: int, inside: set[int], index: Varnode, numbers: range
    ) -> tuple[list[int], bool]:
        """Where the jump goes for these numbers of `index`, up to the first for which it goes
        nowhere, and whether that one was turned away before the jump."""
        program = base.analysis.program
        found: list[int] = []
        for number in numbers:
            vm = base.fork()
            vm.assign(index, number % (1 << 8 * index.size))
            outcome = vm.run(start, _Leaves(inside))
            if outcome != INDIRECT or vm.pc != jump or vm.target is None:
                return found, outcome == STOPPED
            segment = program.segment_at(vm.target)
            if segment is None or not segment.executable:
                break
            found.append(vm.target)
        return found, False


class _Leaves(frozenset[int]):
    """A stop set that holds every address outside the given ones."""

    def __new__(cls, inside: set[int]) -> _Leaves:
        return super().__new__(cls, inside)

    def __contains__(self, address: object) -> bool:
        return not super().__contains__(address)
