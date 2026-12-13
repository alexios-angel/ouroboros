"""The emulator engine: a processor, its memory, hooks and a record of events.

The interface follows Unicorn's (map, read, write, registers, hooks, start,
stop, save and restore) so that the idea carries over; none of its code is
used. The program under analysis is never run on the host: every instruction
is p-code interpreted here, and whatever it asks of an operating system is
answered by a model (see `os`), never by the real one.

Three ways to extend it, none of which needs a change here:

- a *hook* is a function called when something happens (an instruction, a
  memory access, a fault, a user-defined operation);
- a *gate* is an address that is a Python function instead of code: control
  that arrives there calls it, and it says where to go next;
- an *observer* (a plugin) is told of every event and may add its own.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ouroboros.core.interfaces import Observer
from ouroboros.core.registry import registry
from ouroboros.emulation.cpu import Processor
from ouroboros.emulation.memory import EXECUTE, READ, WRITE, Fault, Memory, Region, Source
from ouroboros.emulation.vm import BAD, BUDGET, CALLED, INDIRECT, RETURNED, UNKNOWN, Value
from ouroboros.sleigh.types import RawPcodeOp

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

# The kinds of hook, and what each is called with after the engine.
CODE = "code"  # (address) before each instruction
READS = "read"  # (address, size) a data read
WRITES = "write"  # (address, size) a data write
FAULT = "fault"  # (Fault) an access the map refuses; return True once it is put right
USEROP = "userop"  # (name, operation) a user-defined operation; return its result

# Why a run ended, besides the machine's own reasons.
REACHED = "reached the address asked for"
STOPPED = "stopped"
REASONS = {
    BUDGET: "the step budget ran out",
    UNKNOWN: "a branch depends on a value nobody knows",
    BAD: "bytes that are not an instruction",
    INDIRECT: "a jump to an address nobody knows",
    RETURNED: "a return to an address nobody knows",
    CALLED: "a call of an address nobody knows",
}

Gate = Callable[["Engine"], int | None]


@dataclass(slots=True, frozen=True)
class Event:
    """One thing the machine did that a reader would want to know."""

    step: int
    address: int
    kind: str
    detail: str
    # The ATT&CK technique this is evidence of, when the kind has one.
    technique: str = ""


class Engine:
    def __init__(self, analysis: Analysis, observers: list[Observer] | None = None) -> None:
        self.analysis = analysis
        self.memory = Memory()
        self.cpu = Processor(analysis, self.memory)
        self.cpu.on_userop = self._userop
        self.cpu.pre.append(self._before)
        self.events: list[Event] = []
        self.observers: list[Observer] = (
            [type(one)() for one in registry.all("observers")] if observers is None else observers
        )
        self.gates: dict[int, Gate] = {}
        self._hooks: dict[str, dict[int, tuple[Callable[..., Any], int, int]]] = {}
        self._handles = 0
        self._stop: str | None = None
        # With `strict`, running memory that is not executable ends the run, as hardware would.
        self.strict = False
        for observer in self.observers:
            observer.watch(self)
        # Where a call that a gate answered goes on: the instruction after it.
        self.after = 0

    # Memory and registers

    def map(
        self,
        start: int,
        size: int,
        permissions: int = READ | WRITE,
        name: str = "",
        source: Source | None = None,
    ) -> Region:
        return self.memory.map(start, size, permissions, name, source)

    def read(self, address: int, size: int) -> bytes:
        """Bytes as the machine holds them, whatever the permissions say."""
        return self.memory.read(address, size, 0xFF)

    def write(self, address: int, data: bytes) -> None:
        self.memory.write(address, data, force=True)

    def reg_read(self, name: str) -> Value:
        return self.cpu.get_register(name)

    def reg_write(self, name: str, value: Value) -> None:
        self.cpu.set_register(name, value)

    def text_at(self, address: Value, limit: int = 256) -> str | None:
        """The printable, NUL-ended text at `address`, when that is what is there."""
        if address is None or self.memory.region_at(address) is None:
            return None
        try:
            data = self.memory.read(address, limit, READ, short=True)
        except Fault:
            return None
        text = data.split(b"\0", 1)[0]
        if (
            len(text) < 2
            or len(text) == len(data)
            or not all(32 <= b < 127 or b in b"\t\n\r" for b in text)
        ):
            return None
        return text.decode("ascii")

    # Hooks, gates and events

    def hook_add(
        self, kind: str, callback: Callable[..., Any], begin: int = 0, end: int = -1
    ) -> int:
        """Call `callback` for events of `kind` at addresses `begin` to `end`. Gives a handle."""
        self._handles += 1
        self._hooks.setdefault(kind, {})[self._handles] = (callback, begin, end)
        if kind in (READS, WRITES):
            self.cpu.on_access = self._access
        return self._handles

    def hook_del(self, handle: int) -> None:
        for hooks in self._hooks.values():
            hooks.pop(handle, None)

    def _fire(self, kind: str, address: int, *told: Any) -> list[Any]:
        return [
            callback(self, *told)
            for callback, begin, end in list(self._hooks.get(kind, {}).values())
            if begin <= address and (end < 0 or address <= end)
        ]

    def emit(self, kind: str, detail: str, technique: str = "") -> None:
        event = Event(self.cpu.steps, self.cpu.pc, kind, detail, technique)
        self.events.append(event)
        for observer in self.observers:
            observer.see(self, event)

    def _before(self, _vm: object, address: int) -> bool:
        self._fire(CODE, address, address)
        return self._stop is None

    def _access(self, address: int, size: int, wrote: bool) -> None:
        self._fire(WRITES if wrote else READS, address, address, size)

    def _userop(self, op: RawPcodeOp) -> Value:
        name = self.analysis.language.userop_name(op.inputs[0].offset)
        answers = [a for a in self._fire(USEROP, self.cpu.pc, name, op) if a is not None]
        return answers[0] if answers else None

    # Running

    def stop(self, reason: str = STOPPED) -> None:
        """End the run at the next instruction."""
        self._stop = self._stop or reason

    def start(self, begin: int, until: int | None = None, steps: int = 1_000_000) -> str:
        """Run from `begin` and say, in words, why the run ended."""
        cpu = self.cpu
        cpu.budget = cpu.steps + steps
        self._stop = None
        pc = begin
        first = True
        while True:
            if pc == until and not first:
                return self._ended(REACHED)
            first = False
            gate = self.gates.get(pc)
            if gate is not None:
                cpu.steps += 1
                went = gate(self)
                if self._stop is not None or cpu.steps > cpu.budget:
                    return self._ended(self._stop or REASONS[BUDGET])
                pc = self.after if went is None else went
                continue
            try:
                why = cpu.run(pc, frozenset() if until is None else {until})
            except Fault as fault:
                if any(self._fire(FAULT, fault.address, fault)):
                    pc = cpu.pc
                    continue
                region = self.memory.region_at(fault.address)
                if fault.access == EXECUTE and region is not None and not self.strict:
                    # A real processor would stop here. A reader wants to see what the
                    # program meant to run, so it is said once and the run goes on.
                    self.emit(
                        "ran data",
                        f"control reached {fault.address:#x} in {region.name}, "
                        "which is not executable",
                        "T1027.002",
                    )
                    self.memory.protect(region.start, region.permissions | EXECUTE)
                    pc = fault.address
                    continue
                return self._ended(str(fault))
            if self._stop is not None:
                return self._ended(self._stop)
            if why in (CALLED, INDIRECT, RETURNED) and cpu.target is not None:
                if why == CALLED:
                    self.after = cpu.pc + cpu.fetch(cpu.pc)[0]
                pc = cpu.target
                continue
            return self._ended(REACHED if cpu.pc == until else REASONS.get(why, why))

    def _ended(self, reason: str) -> str:
        self.emit("end", reason)
        for observer in self.observers:
            observer.finish(self)
        return reason

    # Saving and restoring

    def snapshot(self) -> Any:
        """The whole machine, to go back to with `restore`."""
        cpu = self.cpu
        return (
            dict(cpu._cells),
            set(cpu.unknown),
            set(cpu.written),
            self.memory.snapshot(),
            cpu.steps,
        )

    def restore(self, saved: Any) -> None:
        cells, unknown, written, memory, steps = saved
        cpu = self.cpu
        cpu._cells, cpu.unknown, cpu.written, cpu.steps = (
            dict(cells),
            set(unknown),
            set(written),
            steps,
        )
        cpu._decoded.clear()
        cpu._decoded_on.clear()
        self.memory.restore(memory)
