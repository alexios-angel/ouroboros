"""A debugger for the model: a run replayed under commands, forwards and backwards.

`rr` records a real process once and replays it exactly. A run in this engine
already repeats exactly, so going back is restoring a checkpoint and running
forward again to an earlier moment. A moment is the count of steps taken; the
machine stops only between instructions.

`Debugger.command` takes one line and gives back text, so a terminal, a file
of commands and Python code all drive it the same way. Nothing here attaches
to a process of this machine: the program is only ever interpreted.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import TYPE_CHECKING

from ouroboros.emulation.engine import CODE, READS, WRITES, Engine
from ouroboros.emulation.memory import EXECUTE, READ, WRITE, Fault

if TYPE_CHECKING:
    from ouroboros.emulation.os.process import Process

# A checkpoint this often keeps going back cheap: at most this many steps are run again.
EVERY = 2_000
HELP = """\
break WHERE          stop when control reaches an address or a function's name
watch ADDRESS [SIZE] stop after a store there        rwatch: after a load
catch KIND           stop after an event of this kind (for example: environment check)
delete N             remove stop number N            stops: list them
continue, c          run on                          reverse-continue, rc
step, s [N]          one instruction                 reverse-step, rs [N]
next, n              one instruction, calls whole    reverse-next, rn
finish               until this function returns     reverse-finish: to its call
goto STEP            the machine as it was at a step
where, bt            where the machine is and who called
registers [NAME...]  values of registers
x ADDRESS [COUNT]    bytes of memory                 text ADDRESS: as text
writes ADDRESS       which instruction stored the byte there (info writes)
events [N]           the last N events               maps: the memory map
"""


class Debugger:
    def __init__(self, engine: Engine, process: Process, entry: int, steps: int = 1_000_000):
        self.engine, self.process = engine, process
        self.program = engine.analysis.program
        self.pc = entry
        self.limit = engine.cpu.steps + steps
        self.ended: str | None = None
        self.stops: dict[int, tuple[str, int, int]] = {}  # number -> (kind, address, size)
        self.catches: dict[int, str] = {}
        self._numbers = 0
        self._resumed = -1
        self._until: int | None = None
        self._test: Callable[[int], str | None] = lambda _address: None
        self._collected: list[int] | None = None
        self._touched: str | None = None
        self._seen = 0
        engine.every = EVERY
        engine.checkpoint(entry)
        engine.hook_add(CODE, self._code)
        engine.hook_add(WRITES, lambda _e, address, size: self._access("watch", address, size))
        engine.hook_add(READS, lambda _e, address, size: self._access("rwatch", address, size))

    @property
    def now(self) -> int:
        return self.engine.cpu.steps

    # What makes the machine stop

    def _access(self, kind: str, address: int, size: int) -> None:
        for number, (wanted, start, length) in self.stops.items():
            if wanted == kind and address < start + length and start < address + size:
                verb = "stored to" if kind == "watch" else "read"
                self._touched = (
                    f"stop {number}: {self.engine.cpu.pc:#x} {verb} {max(address, start):#x}"
                )

    def _stops(self, address: int) -> str | None:
        """Why the machine should stop before the instruction at `address`, if it should."""
        if self._touched:
            return self._touched
        for number, (kind, start, _) in self.stops.items():
            if kind == "break" and start == address:
                return f"stop {number}: reached {self.name(address)}"
        for event in self.engine.events[self._seen :]:
            for number, kind in self.catches.items():
                if event.kind == kind:
                    return f"stop {number}: {event.kind}: {event.detail}"
        return None

    def _code(self, engine: Engine, address: int) -> None:
        now = engine.cpu.steps
        if self._until is not None and now >= self._until:
            engine.pause()
            return
        why = self._test(address)
        self._touched, self._seen = None, len(engine.events)
        if self._collected is not None:
            if why:
                self._collected.append(now)
        elif why and now != self._resumed:
            self.reason = why
            engine.pause()

    # Moving

    def _run(self) -> None:
        engine = self.engine
        self._resumed, self._seen, self._touched = self.now, len(engine.events), None
        ended = engine.start(self.pc, steps=max(self.limit - self.now, 0))
        self.pc = engine.cpu.pc
        self.ended = None if engine.paused else ended

    def forward(self, test: Callable[[int], str | None]) -> str:
        if self.ended:
            return f"the program has ended ({self.ended}); go back with rc, rs or goto"
        self._test, self.reason = test, ""
        self._run()
        return (f"ended: {self.ended}\n" if self.ended else f"{self.reason}\n") + self.where(1)

    def goto(self, step: int) -> str:
        """Put the machine as it was at `step` (or at the first moment after it)."""
        engine = self.engine
        taken, pc, _ = max(
            (held for held in engine.checkpoints if held[0] <= step),
            default=engine.checkpoints[0],
        )
        engine.rewind(taken)
        self.pc, self.ended = pc, None
        if step > taken:
            self._until, self._test = step, lambda _address: None
            self._run()
            self._until = None
        return self.where(1)

    def back(self, test: Callable[[int], str | None]) -> str:
        """Go to the last earlier moment `test` names, by running each stretch of the past again."""
        engine, edge = self.engine, self.now
        first = engine.checkpoints[0][0]
        while True:
            taken, pc, _ = max(
                (held for held in engine.checkpoints if held[0] < edge),
                default=engine.checkpoints[0],
            )
            engine.rewind(taken)
            self.pc, self.ended = pc, None
            self._collected, self._until, self._test = [], edge, test
            self._run()
            found = [moment for moment in self._collected if moment < edge]
            self._collected = self._until = None
            if found:
                return self.goto(found[-1])
            if taken <= first:
                return "nothing earlier; at the start of the recording\n" + self.goto(first)
            edge = taken

    # Looking

    def name(self, address: int) -> str:
        function = self.program.function_containing(address)
        gate = self.process.import_gates.get(address) if function is None else None
        if function is None:
            return f"{address:#x}" + (f" <{gate}>" if gate else "")
        offset = address - function.entry
        return f"{address:#x} <{function.name}" + (f"+{offset:#x}>" if offset else ">")

    def where(self, depth: int = 64) -> str:
        row = self.program.instruction_at(self.pc)
        lines = [f"step {self.now}  {self.name(self.pc)}" + (f"  {row.text}" if row else "")]
        for callee, returns, _ in reversed(self.engine.calls[-(depth - 1) :] if depth > 1 else []):
            lines.append(f"  in {self.name(callee)}, to return to {self.name(returns)}")
        return "\n".join(lines)

    def address(self, text: str) -> int:
        function = self.program.function_named(text)
        if function is not None:
            return function.entry
        register = self.engine.reg_read(text.lstrip("$")) if text.startswith("$") else None
        return register if register is not None else int(text, 0)

    def _add(self, kind: str, address: int, size: int = 1) -> str:
        self._numbers += 1
        self.stops[self._numbers] = (kind, address, size)
        return f"stop {self._numbers}: {kind} {self.name(address)}"

    def command(self, line: str) -> str:
        """Do one command and give back what it says."""
        words = shlex.split(line, comments=True)
        if not words:
            return ""
        verb, rest = words[0], words[1:]
        engine = self.engine
        depth = len(engine.calls)
        count = int(rest[0], 0) if rest and verb in ("step", "s", "reverse-step", "rs") else 1
        try:
            match verb:
                case "break" | "b":
                    return self._add("break", self.address(rest[0]))
                case "watch" | "rwatch":
                    return self._add(
                        verb, self.address(rest[0]), int(rest[1], 0) if rest[1:] else 1
                    )
                case "catch":
                    self._numbers += 1
                    self.catches[self._numbers] = " ".join(rest)
                    return f"stop {self._numbers}: catch {' '.join(rest)}"
                case "delete":
                    number = int(rest[0])
                    gone = self.stops.pop(number, None) or self.catches.pop(number, None)
                    return f"deleted stop {number}" if gone else f"no stop {number}"
                case "stops":
                    kept = [f"{n}: {k} {self.name(a)}" for n, (k, a, _) in self.stops.items()]
                    return "\n".join(kept + [f"{n}: catch {k}" for n, k in self.catches.items()])
                case "continue" | "c":
                    return self.forward(self._stops)
                case "reverse-continue" | "rc":
                    return self.back(self._stops)
                case "step" | "s":
                    return [self.forward(lambda _a: "stepped") for _ in range(count)][-1]
                case "reverse-step" | "rs":
                    return [self.back(lambda _a: "step") for _ in range(count)][-1]
                case "next" | "n":
                    return self.forward(
                        lambda _a: "stepped" if len(engine.calls) <= depth else None
                    )
                case "reverse-next" | "rn":
                    return self.back(lambda _a: "next" if len(engine.calls) <= depth else None)
                case "finish":
                    return self.forward(
                        lambda a: (
                            f"returned to {self.name(a)}" if len(engine.calls) < depth else None
                        )
                    )
                case "reverse-finish":
                    return self.back(lambda _a: "call" if len(engine.calls) < depth else None)
                case "goto":
                    return self.goto(int(rest[0], 0))
                case "where" | "bt":
                    return self.where()
                case "registers":
                    conventions = engine.analysis.conventions
                    names = rest or [
                        conventions.stack_pointer,
                        *conventions.default.integer_arguments,
                    ]
                    return "\n".join(
                        f"{name:<8} "
                        + ("unknown" if (v := engine.reg_read(name)) is None else f"{v:#x}")
                        for name in names
                    )
                case "x":
                    start, size = self.address(rest[0]), int(rest[1], 0) if rest[1:] else 16
                    data = engine.read(start, size)
                    return "\n".join(
                        f"{start + at:#x}  {data[at : at + 16].hex(' ')}"
                        for at in range(0, size, 16)
                    )
                case "text":
                    start = self.address(rest[0])
                    return repr(engine.text_at(start) or engine.wide_at(start))
                case "writes":
                    start = self.address(rest[0])
                    by = engine.writer(start)
                    return f"{start:#x}: " + (
                        "not stored to in this run" if by is None else f"stored by {self.name(by)}"
                    )
                case "events":
                    shown = engine.events[-(int(rest[0]) if rest else 10) :]
                    return "\n".join(
                        f"{e.step:>8}  {e.address:#x}  {e.kind}: {e.detail}" for e in shown
                    )
                case "maps":
                    flags = ((READ, "r"), (WRITE, "w"), (EXECUTE, "x"))
                    return "\n".join(
                        f"{r.start:#014x}-{r.stop:#014x} "
                        + "".join(c if r.permissions & bit else "-" for bit, c in flags)
                        + f"  {r.name}"
                        for r in sorted(engine.memory.snapshot()[0], key=lambda r: r.start)
                    )
                case "help":
                    return HELP
        except (ValueError, IndexError, Fault) as error:
            return f"{verb}: {error or 'needs an argument'}"
        return f"{verb}: no such command; try help"
