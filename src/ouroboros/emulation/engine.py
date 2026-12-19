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
from ouroboros.emulation.cpu import Processor, Writers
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
# A gate's answer when the bytes at its address are to be run as they stand.
OWN = -1


# How many checkpoints a run keeps.
KEPT = 64
# A step no run reaches.
NEVER = 1 << 63
# How often one event from one place is listed before it is only counted.
REPEATS = 32
# The bytes printable text is made of.
TEXT = bytes(range(32, 127)) + b"\t\n\r"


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
        # Asked before an instruction where a code hook may have something to say, and
        # wherever it is due (`_due`).
        self.cpu.ask, self.cpu.watch = self._before, self._watched
        self.events: list[Event] = []
        # How often each event was seen, by where and what; see `emit`.
        self.repeats: dict[tuple[int, str, str], int] = {}
        self.observers: list[Observer] = (
            [type(one)() for one in registry.all("observers")] if observers is None else observers
        )
        self.gates: dict[int, Gate] = {}
        self._hooks: dict[str, dict[int, tuple[Callable[..., Any], int, int]]] = {}
        # The hooks of each kind as they are called, made again when one is added or taken
        # away; and the addresses outside which no read hook and no write hook can fire.
        self._listed: dict[str, tuple[tuple[Callable[..., Any], int, int], ...]] = {}
        self._spans: dict[str, tuple[int, float]] = {}
        # Those called before every instruction, which is the list asked for most.
        self._code: tuple[tuple[Callable[..., Any], int, int], ...] = ()
        # Where each of those may have something to say, and which say nothing before an
        # instruction this run did not store.
        self._watching: tuple[tuple[int, int, bool], ...] = ()
        self._written_only: set[int] = set()
        self._handles = 0
        self._stop: str | None = None
        # Whether the last run was stopped by `pause`, to be gone on with, and not by its end.
        self.paused = False
        # The calls the program is inside: the function called and where it returns to.
        # and the stack pointer just after the call.
        self.calls: list[tuple[int, int, int]] = []
        # Take a checkpoint every this many steps (0: never), to go back in time by.
        self.every = 0
        # How many kept moments there may be before the older ones are thinned out.
        self.kept = KEPT
        self.checkpoints: list[tuple[int, int, Any]] = []
        # The step of the first call that had no model (0: none yet). No moment is kept
        # after it, so a kept machine holds no answer that a new model would change.
        self.held = 0
        self._marked = 0
        # Where the run loop is: the gate being answered, or where the processor set off from.
        self.at = 0
        # With threads: called when the running one's turn is over, with where it stopped,
        # and gives where to go on; and the step count at which the turn is over.
        self.on_slice: Callable[[int], int] | None = None
        self.slice_end = 0
        self._yield = False
        # Things beside the processor that a snapshot must hold: each has save() and reload().
        self.parts: list[Any] = []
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

    def wide_at(self, address: Value, limit: int = 512) -> str | None:
        """The printable UTF-16 text at `address`, ended by a zero, when that is what is there."""
        if address is None or self.memory.region_at(address) is None:
            return None
        try:
            # Most places hold no text, and the first two letters say so: each is a
            # printable byte and then a zero.
            head = self.memory.read(address, 4, READ, short=True)
            if len(head) == 4 and not (
                32 <= head[0] < 127 and 32 <= head[2] < 127 and head[1] == head[3] == 0
            ):
                return None
            data = self.memory.read(address, limit, READ, short=True)
        except Fault:
            return None
        # The first pair of zeros that starts at an even place.
        end = data.find(b"\0\0")
        while end >= 0 and end % 2:
            end = data.find(b"\0\0", end + 1)
        if end < 4:
            return None
        text = data[:end].decode("utf-16-le", "replace")
        return text if text.isprintable() and text.isascii() else None

    def text_at(self, address: Value, limit: int = 256) -> str | None:
        """The printable, NUL-ended text at `address`, when that is what is there."""
        if address is None or self.memory.region_at(address) is None:
            return None
        try:
            # Most places hold no text, and the first two bytes say so.
            head = self.memory.read(address, 2, READ, short=True)
            if len(head) == 2 and head.translate(None, TEXT):
                return None
            data = self.memory.read(address, limit, READ, short=True)
        except Fault:
            return None
        text = data.split(b"\0", 1)[0]
        # What is left when the bytes text is made of are taken away must be nothing.
        if len(text) < 2 or len(text) == len(data) or text.translate(None, TEXT):
            return None
        return text.decode("ascii")

    # Hooks, gates and events

    def hook_add(
        self,
        kind: str,
        callback: Callable[..., Any],
        begin: int = 0,
        end: int = -1,
        *,
        written: bool = False,
    ) -> int:
        """Call `callback` for events of `kind` at addresses `begin` to `end`. Gives a handle.

        A code hook that does nothing before an instruction whose first byte this run did
        not store says so with `written`, and the engine need not ask it anywhere else.
        """
        self._handles += 1
        self._hooks.setdefault(kind, {})[self._handles] = (callback, begin, end)
        if written:
            self._written_only.add(self._handles)
        self._list()
        if kind in (READS, WRITES):
            self.cpu.on_access = self._access
        return self._handles

    def hook_del(self, handle: int) -> None:
        for hooks in self._hooks.values():
            hooks.pop(handle, None)
        self._list()

    def _list(self) -> None:
        for kind, hooks in self._hooks.items():
            listed = tuple(hooks.values())
            self._listed[kind] = listed
            ends = [float("inf") if end < 0 else end for _, _, end in listed]
            self._spans[kind] = (min((b for _, b, _ in listed), default=1), max(ends, default=0))
        self._code = self._listed.get(CODE, ())
        watching = tuple(
            (begin, end, handle in self._written_only)
            for handle, (_, begin, end) in self._hooks.get(CODE, {}).items()
        )
        if watching != self._watching:
            self._watching = watching
            self.cpu.watched_anew()

    def _watched(self, address: int) -> bool:
        """Whether a code hook may have something to say before the instruction at `address`."""
        return any(
            begin <= address
            and (end < 0 or address <= end)
            and (not written or address in self.cpu.written)
            for begin, end, written in self._watching
        )

    def _due(self) -> None:
        """Set the step from which the question before an instruction is asked everywhere.

        Before it, `_before` has nothing to do but where a code hook is: no checkpoint is
        due, no thread's turn is over, and nothing asked the run to stop or give way.
        """
        due = 0 if self._stop is not None or self._yield else NEVER
        if self.every and not self.held:
            due = min(due, self._marked + self.every)
        if self.on_slice is not None:
            due = min(due, self.slice_end)
        self.cpu.due = due

    def _fire(self, kind: str, address: int, *told: Any) -> list[Any]:
        # A hook added or taken away by one of these is in the next list, not this one.
        answers = [
            callback(self, *told)
            for callback, begin, end in self._listed.get(kind, ())
            if begin <= address and (end < 0 or address <= end)
        ]
        if answers:
            # What was called may have changed what the next instruction is to be asked.
            self.cpu.due = 0
        return answers

    def emit(self, kind: str, detail: str, technique: str = "") -> None:
        event = Event(self.cpu.steps, self.cpu.pc, kind, detail, technique)
        # A program that waits in a loop says the same thing from the same place for ever.
        # The first `REPEATS` are listed; after that they are counted, so a long run's
        # record stays small. Observers are still told of every one.
        # ponytail: events that differ each time (a clock read) are all kept; give the
        # record to the project file in pieces if a run of those is ever too long.
        key = (event.address, kind, detail)
        seen = self.repeats.get(key, 0) + 1
        self.repeats[key] = seen
        if seen <= REPEATS:
            self.events.append(event)
        for observer in self.observers:
            observer.see(self, event)

    def _before(self, _vm: object, address: int) -> bool:
        if self.every and not self.held and self.cpu.steps - self._marked >= self.every:
            self.checkpoint(address)
        # As `_fire` does it: a hook one of these adds is in the next list, not this one.
        for callback, begin, end in self._code:
            if begin <= address and (end < 0 or address <= end):
                callback(self, address)
        if self.on_slice is not None and self.cpu.steps >= self.slice_end:
            self._yield = True
        self._due()
        return self._stop is None and not self._yield

    def _access(self, address: int, size: int, wrote: bool) -> None:
        kind = WRITES if wrote else READS
        low, high = self._spans.get(kind, (1, 0))
        if low <= address <= high:
            self._fire(kind, address, address, size)

    def _userop(self, op: RawPcodeOp) -> Value:
        name = self.analysis.language.userop_name(op.inputs[0].offset)
        answers = [a for a in self._fire(USEROP, self.cpu.pc, name, op) if a is not None]
        return answers[0] if answers else None

    # Running

    def stop(self, reason: str = STOPPED) -> None:
        """End the run at the next instruction."""
        self._stop = self._stop or reason
        self.cpu.due = 0

    def give_way(self) -> None:
        """Have the running thread's turn end before the next instruction."""
        self._yield = True
        self.cpu.due = 0

    def pause(self) -> None:
        """Stop before the next instruction, quietly: the run is to be gone on with."""
        self._stop, self.paused = self._stop or STOPPED, True
        self.cpu.due = 0

    def _returned(self, to: int) -> None:
        """Leave every call that was to return to `to`."""
        for index in range(len(self.calls) - 1, -1, -1):
            if self.calls[index][1] == to:
                del self.calls[index:]
                return

    def start(self, begin: int, until: int | None = None, steps: int = 1_000_000) -> str:
        """Run from `begin` and say, in words, why the run ended."""
        cpu = self.cpu
        self.paused = False
        cpu.budget = cpu.steps + steps
        self._stop = None
        pc = begin
        first = True
        while True:
            if pc == until and not first:
                return self._ended(REACHED)
            first = False
            gate = self.gates.get(pc)
            self.at = pc
            went = None if gate is None else gate(self)
            if gate is not None and went != OWN:
                cpu.steps += 1
                if self._stop is not None or cpu.steps > cpu.budget:
                    return self._ended(self._stop or REASONS[BUDGET])
                pc = self.after if went is None else went
                self._returned(pc)
                if self.on_slice is not None and (self._yield or cpu.steps >= self.slice_end):
                    self._yield = False
                    pc = self.on_slice(pc)
                    if self._stop is not None:
                        return self._ended(self._stop)
                self._yield = False
                continue
            self._due()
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
            if self._yield:
                # The turn ended before the instruction at `cpu.pc`, which has not been run.
                self._yield = False
                if self.on_slice is not None:
                    pc = self.on_slice(cpu.pc)
                    if self._stop is not None:
                        return self._ended(self._stop)
                    continue
            if why in (CALLED, INDIRECT, RETURNED) and cpu.target is not None:
                if why == CALLED:
                    self.after = cpu.pc + cpu.fetch(cpu.pc)[0]
                    sp = self.reg_read(self.analysis.conventions.stack_pointer)
                    self.calls.append((cpu.target, self.after, sp or 0))
                elif why == RETURNED:
                    self._returned(cpu.target)
                pc = cpu.target
                continue
            return self._ended(REACHED if cpu.pc == until else REASONS.get(why, why))

    def _ended(self, reason: str) -> str:
        if self.paused:
            return reason
        self.emit("end", reason)
        for observer in self.observers:
            observer.finish(self)
        return reason

    # Saving and restoring

    def checkpoint(self, pc: int) -> None:
        """Keep the machine as it is now, about to run `pc`, to rewind to."""
        if len(self.checkpoints) >= self.kept:
            # Thin the old ones out, so a long run keeps a spread of its whole past.
            del self.checkpoints[1::2]
        self._marked = self.cpu.steps
        self.checkpoints.append((self.cpu.steps, pc, self.snapshot()))

    def rewind(self, step: int) -> str:
        """Put the machine back as it was at `step`, by re-running from the checkpoint before it."""
        before = [held for held in self.checkpoints if held[0] <= step]
        if not before:
            raise ValueError(f"no checkpoint at or before step {step}")
        taken, pc, saved = before[-1]
        self.checkpoints = [held for held in self.checkpoints if held[0] <= taken]
        self.restore(saved)
        self._marked = taken
        return self.start(pc, steps=step - taken) if step > taken else "rewound"

    def writer(self, address: int) -> int | None:
        """The instruction that last stored the byte at `address`, if this run stored it."""
        return self.cpu.written.get(address)

    def snapshot(self) -> Any:
        """The whole machine, to go back to with `restore`."""
        cpu = self.cpu
        return (
            cpu.registers.hold(),
            set(cpu.unknown),
            cpu.written.held(),
            self.memory.snapshot(),
            cpu.steps,
            len(self.events),
            self.after,
            list(self.calls),
            [part.save() for part in self.parts],
            dict(self.repeats),
        )

    def restore(self, saved: Any) -> None:
        cells, unknown, written, memory, steps, events, self.after, calls, parts, *more = saved
        # A machine kept by an older build has no counts; it starts them again.
        self.repeats = dict(more[0]) if more else {}
        self.calls = list(calls)
        del self.events[events:]
        for part, held in zip(self.parts, parts, strict=True):
            part.reload(held)
        cpu = self.cpu
        cpu.registers.take(cells)
        cpu.unknown, cpu.written, cpu.steps = set(unknown), Writers(written), steps
        cpu.forget()
        self.memory.restore(memory)
