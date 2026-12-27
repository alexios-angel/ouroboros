"""A process, as a program sees one: its image, a stack, and answers to what it asks.

Nothing here reaches the host. A file opened is a number handed back, a
connection made is a line in the record, and the time is the step count. Each
answer is a model's, and the event says what the program was told.

A service (a call into the kernel) and a library function are each a Python
function in a table; it is given the process and the arguments and returns the
result, or None for "nobody knows". One with no model is answered with an
unknown and recorded as such.
"""

from __future__ import annotations

from collections import ChainMap
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Literal

import ouroboros.emulation.os.machine as machine
from ouroboros.abi.syscalls import ARITY
from ouroboros.emulation.engine import OWN, READS, USEROP, WRITES, Engine
from ouroboros.emulation.memory import EXECUTE, READ, WRITE
from ouroboros.emulation.os.descriptors import Descriptors
from ouroboros.emulation.os.threads import Again, Threads
from ouroboros.emulation.vm import Value
from ouroboros.sleigh.types import RawPcodeOp

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

SYSTEM_CALL = "system call"
LIBRARY_CALL = "library call"

# Below the page Windows shares with every process at 0x7FFE0000.
STACK_TOP, STACK_SIZE = 0x7FFD_0000, 0x10_0000
HEAP = 0x6000_0000
THREAD = 0x5000_0000
# Where control goes for a system call made through an interrupt, and for a
# call of an import: addresses nothing is mapped at, each a gate.
KERNEL = 0xFFFF_F000
RETURNED = 0xFFFF_E000
# Where control comes back to between the functions of a list being called in turn.
CONTINUE = 0xFFFF_D000
IMPORTS = 0xFFF0_0000
GATES = 0xF_0000
# Functions a program overwrites to blind a scanner or the event log.
SILENCED = frozenset({
    "AmsiScanBuffer", "AmsiScanString", "AmsiOpenSession", "EtwEventWrite", "EtwEventWriteFull",
    "NtTraceEvent",
})  # fmt: skip

Service = Callable[["Process", list[Value]], Value]
# How many questions with two answers one run remembers.
CHOICES = 16


@dataclass(slots=True)
class Choice:
    """A question about its surroundings a program asked, and the machine at that moment."""

    question: str
    count: int
    usual: Value
    # The other answer, or what to do to the machine to give it.
    other: Value | Callable[[], None]
    pc: int
    saved: Any


# A library function's model: how many arguments it takes, and its answer. Here are the
# functions that every system answers alike; what only one has is in `Process.functions`.
LIBRARY: ChainMap[str, tuple[int, Service]] = ChainMap()
# The C library's names for calls the kernel names otherwise.
LIBC = {"pread": "pread64", "pwrite": "pwrite64", "eventfd": "eventfd2", "open64": "open",
        "lseek64": "lseek", "__fstat": "fstat", "_exit": "exit_group"}  # fmt: skip


def library(name: str, count: int) -> Callable[[Service], Service]:
    def register(model: Service) -> Service:
        LIBRARY[name] = (count, model)
        return model

    return register


def table() -> tuple[dict[str, Service], Callable[..., Callable[[Service], Service]]]:
    """A table of services and the decorator that fills it."""
    services: dict[str, Service] = {}

    def service(*names: str) -> Callable[[Service], Service]:
        def register(model: Service) -> Service:
            for name in names:
                services[name] = model
            return model

        return register

    return services, service


# The argument of each call that is a socket address.
ADDRESSED = {"connect": 1, "bind": 1, "sendto": 4, "ConnectEx": 1}


class Process:
    """One process over an engine: what Linux, Windows and macOS programs share.

    A system is a subclass. It names its table of services and says how the
    stack and the thread block look when the program starts.
    """

    system = ""
    services: dict[str, Service] = {}  # noqa: RUF012
    # The models of its library functions. A system that has some of its own puts a table
    # of them before the shared one, so that no other system is given them.
    functions: ClassVar[ChainMap[str, tuple[int, Service]]] = LIBRARY
    # Whether the C library's functions are the system's calls under their own names.
    posix = False
    # The ATT&CK technique a call of a library function is evidence of, by its name.
    techniques: ClassVar[dict[str, str]] = {}

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.analysis: Analysis = engine.analysis
        self.abi = self.analysis.abi
        self.word = self.analysis.pointer_size
        self.files = Descriptors()
        self.handles = 3
        self.top = HEAP
        # What `allocate` handed out and still stands, and what came back, by size.
        self.blocks: dict[int, int] = {}
        self.freed: dict[int, list[int]] = {}
        self.entry = 0
        self.import_names: dict[int, str] = {}
        self.import_gates: dict[str, int] = {}
        # The library each imported name comes from, as the file says it.
        self.import_libraries: dict[str, str] = {}
        self.overwritten: set[str] = set()
        # Functions still to call in turn, where to go after the last, and what to answer.
        self.pending: list[int] = []
        self.passes: list[Value] = []
        self.threads = Threads(self)
        self.waits = False
        # The service being answered, for a model that answers several.
        self.serving = ""
        # The call being answered, to ask again after a wait; and whether this is that asking.
        self.again: Again | None = None
        self.retrying = False
        self.resume = 0
        self.answer: Value = 0
        # The build of the system, where service numbers depend on it.
        self.build = ""
        self.order: Literal["little", "big"] = (
            "big" if self.analysis.language.bigendian else "little"
        )
        self.x86 = str(self.analysis.program.meta("language")).startswith("x86")
        # Functions whose variable arguments all go on the stack, with how many are fixed.
        self.stacked: dict[str, int] = {}
        # Where a library model asked for control to go, in place of returning.
        self.goes: int | None = None
        # What to do with the answer of a function of the program that a model called.
        self.then: Callable[[Value], int | None] | None = None
        # Questions about the surroundings this run asked, how often each, and answers to
        # give in place of the usual one: (question, which asking) to the answer.
        self.choices: list[Choice] = []
        self.asked: dict[str, int] = {}
        self.forced: dict[tuple[str, int], Value] = {}
        # Answers a person gave in place of a model's, by function (`ouro debug`: answer).
        self.patched: dict[str, Value] = {}
        engine.parts.append(self)

    # The process image

    def load(self, arguments: tuple[str, ...] = ("program",)) -> int:
        """Map the program, a stack with its arguments, and the gates. Gives the entry."""
        engine, program = self.engine, self.analysis.program
        # Those with bytes in the file first, so a template sharing a section's address is
        # the one left out, whichever the file lists first.
        for segment in sorted(program.segments(), key=lambda s: not s.file_size):
            permissions = (
                (READ if segment.readable else 0)
                | (WRITE if segment.writable else 0)
                | (EXECUTE if segment.executable else 0)
            )
            # A thread-local template with no bytes in the file takes no addresses of its own.
            if not segment.file_size and engine.memory.region_at(segment.start) is not None:
                continue
            engine.map(segment.start, segment.size, permissions, segment.name, program.read)
        engine.map(STACK_TOP - STACK_SIZE, STACK_SIZE, READ | WRITE, "stack")
        engine.map(HEAP, 0x1000_0000, READ | WRITE, "heap")
        self.entry = int(program.meta("entry", 0))
        self.start(arguments)
        # Where a processor instruction that asks about the machine leaves its answer.
        self.scratch = self.allocate(16)
        # An import's slot holds an address that is a gate, so a call through it is seen.
        for slot, name, library_name in program.imports():
            gate = self.gate_for(name, library_name)
            if engine.memory.region_at(slot) is not None:
                engine.write(slot, gate.to_bytes(self.word, self.order))
        # An import may be a variable, not a function: the gates can be read, and hold
        # zero or what the system's model says the variable holds.
        # The region is as large as gates made later may need (a function found by name).
        # Executable, since a program may write its own code over a function and call it.
        engine.map(IMPORTS, GATES, READ | WRITE | EXECUTE, "imports")
        engine.hook_add(WRITES, self._patched, IMPORTS, IMPORTS + GATES - 1)
        for name, value in self.variables().items():
            if name in self.import_gates:
                engine.write(self.import_gates[name], value.to_bytes(self.word, self.order))
        engine.gates[KERNEL] = self._interrupt
        engine.gates[CONTINUE] = self._continue
        engine.gates[RETURNED] = self._returned
        engine.hook_add(USEROP, self._userop)
        return self.entry

    def save(self) -> tuple[Any, ...]:
        return (
            (deepcopy(self.files), self.handles),
            (self.top, dict(self.blocks), {size: list(at) for size, at in self.freed.items()}),
            dict(self.asked),
            list(self.pending),
            list(self.passes),
            self.threads.save(),
            self.resume,
            self.answer,
            self.then,
        )

    def now(self, answer: Value | Again) -> Value:
        """An answer, or what the call it names gives when asked again without waiting."""
        if not isinstance(answer, Again):
            return answer
        self.retrying = True
        try:
            model = self.services.get(answer.name) or self.functions[answer.name][1]
            return model(self, list(answer.arguments))
        finally:
            self.retrying = False

    def given(self) -> set[str]:
        """Whole lines of text the model put in the program's memory itself."""
        return set()

    def remap(self, held: tuple[Any, ...]) -> None:
        """Before a machine kept in a file is put back: map again what it mapped as it ran."""

    def reload(self, held: tuple[Any, ...]) -> None:
        files, heap, asked, pending, passes, threads, *rest = held
        # A machine kept before freed memory was handed out again holds only the top.
        self.top, blocks, freed = heap if isinstance(heap, tuple) else (heap, {}, {})
        self.blocks = dict(blocks)
        self.freed = {size: list(at) for size, at in freed.items()}
        self.files, self.handles = deepcopy(files[0]), files[1]
        self.resume, self.answer, self.then = rest
        self.asked, self.pending = dict(asked), list(pending)
        self.passes = list(passes)
        self.threads.reload(threads)

    # What is kept apart for each thread

    # The number the thread the program starts as is known by.
    main_thread = 1

    def hold(self) -> tuple[Any, ...]:
        """What of this model belongs to the running thread, to put back at its next turn."""
        return (list(self.pending), list(self.passes), self.resume, self.answer, self.then)

    def take(self, held: tuple[Any, ...]) -> None:
        pending, passes, self.resume, self.answer, self.then = held[:5]
        self.pending, self.passes = list(pending), list(passes)

    def fresh(self) -> tuple[Any, ...]:
        """What `hold` gives for a thread that has not run yet."""
        return ([], [], 0, 0, None)

    def thread_block(self, identity: int, low: int, high: int) -> None:
        """Give the thread being made (its registers are the processor's now) a block of its own."""

    def thread_pointer(self, value: int) -> None:
        """Point the running thread's register for its own storage at `value`."""

    def result(self) -> Value:
        """What the function that just returned gave back."""
        register = self.analysis.conventions.default.integer_result
        return self.engine.reg_read(register) if register else None

    def answer_with(self, value: Value) -> None:
        """Have the call the running thread is coming back from give `value`."""
        register = self.analysis.conventions.default.integer_result
        if register:
            self.engine.reg_write(register, value)

    def choose(self, question: str, usual: Value, other: Value) -> Value:
        """Answer a question about the surroundings, and remember it has another answer.

        The machine is kept as it was when asked, so the run can be done again
        from here with the other answer (`emulation/both.py`).
        """
        engine = self.engine
        count = self.asked.get(question, 0)
        forced = self.forced.get((question, count))
        if forced is None and len(self.choices) < CHOICES:
            # A model asked from a gate is asked again there; one asked by an instruction, at it.
            pc = engine.at if engine.at in engine.gates else engine.cpu.pc
            self.choices.append(Choice(question, count, usual, other, pc, engine.snapshot()))
        self.asked[question] = count + 1
        answer = usual if forced is None else forced
        engine.emit("environment check", f"{question}: told {self.show(answer)}", "T1497")
        return answer

    def _patched(self, engine: Engine, address: int, _size: int) -> None:
        """The program wrote over a library function's first bytes: told once for each.

        From then on a call of it runs those bytes (`_imported`).
        """
        name = self.import_names.get(address & ~15)
        if name and name not in self.overwritten:
            self.overwritten.add(name)
            technique = "T1562.001" if name in SILENCED else "T1574"
            engine.emit("library code written", f"the first bytes of {name}", technique)

    def watch_field(self, address: int, size: int, question: str, other: int) -> None:
        """Treat a read of the field at `address` as a question whose other answer is `other`."""
        engine = self.engine
        seen: set[int] = set()

        def read(engine: Engine, _address: int, _size: int) -> None:
            if engine.cpu.pc in seen:
                return
            seen.add(engine.cpu.pc)
            count = self.asked.get(question, 0)
            self.asked[question] = count + 1
            now = int.from_bytes(engine.read(address, size), "little")
            if len(self.choices) < CHOICES and (question, count) not in self.forced:
                # ponytail: the instruction is run again from its start with the field
                # changed; right when the read is the first thing the instruction does.
                change = lambda: engine.memory.write(  # noqa: E731
                    address, other.to_bytes(size, "little"), force=True
                )
                self.choices.append(
                    Choice(question, count, now, change, engine.cpu.pc, engine.snapshot())
                )
            engine.emit("environment check", f"{question}: read {self.show(now)}", "T1497")

        engine.hook_add(READS, read, address, address + size - 1)

    def allocate(self, size: Value, whole: bool = False) -> int:
        """Fresh zeroed memory of at least `size` bytes.

        Half a page or less is a multiple of 16 bytes cut from a page that blocks of
        its size share, so a program that keeps many small things does not cost a page
        each. More than that, or anything `whole` (memory a program asks the system
        for by the page), is whole pages of its own.
        """
        if size is not None and size <= 0x800 and not whole:
            unit = (max(size, 1) + 15) & ~15
            spare = self.freed.setdefault(unit, [])
            if not spare:
                page = self.allocate(0x1000, whole=True)
                del self.blocks[page]
                spare.extend(range(page + 0x1000 - unit, page - 1, -unit))
            at = spare.pop()
            self.engine.write(at, bytes(unit))
            self.blocks[at] = unit
            return at
        pages = ((size or 0x1000) + 0xFFF) & ~0xFFF
        spare = self.freed.get(pages)
        if spare:
            at = spare.pop()
            self.engine.write(at, bytes(pages))
        else:
            # ponytail: the heap is 256 MiB and its end is not checked; a program that
            # keeps more than that alive ends with a read of unmapped memory.
            at = (self.top + 0xFFF) & ~0xFFF
            self.top = at + pages
        self.blocks[at] = pages
        return at

    def release(self, at: Value) -> None:
        """Take back what `allocate` handed out at `at`, to hand it out again; an address
        it did not hand out, or one already taken back, is left alone."""
        pages = self.blocks.pop(at or 0, None)
        if pages is not None:
            self.freed.setdefault(pages, []).append(at or 0)

    def start(self, arguments: tuple[str, ...]) -> None:
        """Lay out the stack and the thread block as this system starts a program."""
        raise NotImplementedError

    def strings(self, at: int, texts: tuple[str, ...]) -> list[int]:
        """Write `texts` one after another from `at`; give where each is."""
        places = []
        for text in texts:
            places.append(at)
            self.engine.write(at, text.encode() + b"\0")
            at += len(text.encode()) + 1
        return places

    def words(self, at: int, *values: int) -> None:
        self.engine.write(at, b"".join(v.to_bytes(self.word, self.order) for v in values))

    # System calls

    def variables(self) -> dict[str, int]:
        """What each variable a program may import from the system's libraries holds."""
        return {}

    def _userop(self, engine: Engine, name: str, op: RawPcodeOp) -> Value:
        if name.startswith("cpuid"):
            return self._cpuid()
        if name == "rdtsc":
            # The time-stamp counter goes with the step count: a fast, steady machine.
            engine.emit("environment check", "read the time-stamp counter (RDTSC)", "T1497.003")
            return machine.TICKS + self.threads.clock() * 3
        if self.abi is None or name not in self.abi.syscall_userops:
            return None
        if op.output is None:
            self.system_call()
            return None
        # An interrupt gives the place its handler is at; the call that follows goes there.
        return KERNEL

    def _cpuid(self) -> Value:
        """Answer CPUID: four numbers left in memory, in the order the instruction reads them."""
        leaf = self.engine.reg_read("EAX")
        if leaf is None:
            return None
        eax, ebx, edx, ecx = machine.CPUID.get(leaf, (0, 0, 0, 0))
        if leaf == 1:
            ecx |= (self.choose("is a hypervisor present (CPUID)", 0, 1) or 0) << 31
        elif leaf == machine.HYPERVISOR and self.choose("the hypervisor's name (CPUID)", 0, 1):
            eax, ebx, edx, ecx = machine.HYPERVISOR_NAME
        held = b"".join(one.to_bytes(4, "little") for one in (eax, ebx, edx, ecx))
        self.engine.write(self.scratch, held)
        return self.scratch

    def _interrupt(self, engine: Engine) -> int | None:
        self.system_call()

    def system_call(self) -> None:
        engine, abi = self.engine, self.abi
        assert abi is not None
        number = engine.reg_read(abi.syscall_number)
        name = None if number is None else abi.syscall_name(number, self.build)
        if name is None:
            engine.emit(
                SYSTEM_CALL, f"service {number if number is None else hex(number)}: no name"
            )
            engine.reg_write(abi.syscall_result, None)
            return
        engine.reg_write(abi.syscall_result, self.serve(name, self.service_arguments(name)))

    def serve(self, name: str, taken: list[Value]) -> Value:
        """Answer the service `name` from its model, and put the call on the record."""
        model = self.services.get(name)
        self.serving = name
        patched = name in self.patched
        result = self.patched[name] if patched else model(self, taken) if model else None
        told = "nobody knows (no model)" if model is None else self.show(result)
        told = f"{self.show(result)} (patched)" if patched else told
        # A wait that set its thread aside has no answer yet; it is said when it comes.
        told, self.waits = "waits" if self.waits else told, False
        line = f"{name}({', '.join(self.shown(name, taken))}) = {told}"
        self.engine.emit(SYSTEM_CALL, line, self.techniques.get(name, ""))
        return result

    def shown(self, name: str, taken: list[Value]) -> list[str]:
        """The arguments of a call as the record shows them.

        A socket address is shown as the host and port it names, so it is an indicator.
        """
        out, place = [self.show(value) for value in taken], ADDRESSED.get(name)
        at = None if place is None or place >= len(taken) else taken[place]
        if at is not None and self.engine.memory.region_at(at) is not None:
            raw = self.engine.read(at, 8)
            # ponytail: IPv4 only (family 2); other families stay a number.
            if int.from_bytes(raw[:2], "little") == 2 and place is not None:
                port = int.from_bytes(raw[2:4], "big")
                out[place] = f'"{".".join(map(str, raw[4:8]))}:{port}"'
        return out

    def alias(self, name: str) -> str:
        """The name a function is known by, for one a program's file names another way."""
        return name

    def show(self, value: Value) -> str:
        if value is None:
            return "?"
        text = self.engine.text_at(value) or self.engine.wide_at(value)
        if text is not None:
            return '"' + text.encode("unicode_escape").decode().replace('"', '\\"') + '"'
        return str(value) if value < 10 else hex(value)

    # Library calls

    def _imported(self, engine: Engine) -> int | None:
        """A call of a library function: answered by its model, or recorded and left unknown."""
        # macOS marks a variant of a function after a dollar sign (`fstat$INODE64`).
        name = self.import_names.get(engine.at, "?")
        name = name.partition("$")[0] if self.posix else name
        if IMPORTS <= engine.at < IMPORTS + GATES and any(engine.read(engine.at, 16)):
            # The program wrote over this function, and what it wrote is what runs.
            # ponytail: a patch that jumps back into the function it replaced (a detour
            # that calls the original) finds no original bytes there; give each gate
            # bytes of its own that reach the model if a sample needs that.
            engine.emit(LIBRARY_CALL, f"{name}(...) runs the bytes the program wrote over it")
            return OWN
        prototype = self.analysis.conventions.default
        model = self.functions.get(name) or self._libc(name)
        if name in self.patched:
            count = 0 if model is None else model[0]
            taken = [self.argument(index) for index in range(count)]
            result = self.patched[name]
            shown = ", ".join(map(self.show, taken)) if model else "..."
            engine.emit(LIBRARY_CALL, f"{name}({shown}) = {self.show(result)} (patched)")
        elif model is None:
            engine.emit(LIBRARY_CALL, f"{name}(...) = nobody knows (no model)")
            engine.held = engine.held or engine.cpu.steps
            result: Value = None
        else:
            count, answer = model
            fixed = self.stacked.get(name, count)
            taken = [self.argument(index) for index in range(min(count, fixed))]
            taken += [self._stacked(index) for index in range(count - len(taken))]
            result = answer(self, taken)
            if self.goes is not None:
                goes, self.goes = self.goes, None
                engine.emit(LIBRARY_CALL, f"{name}({', '.join(map(self.show, taken))})")
                return goes
            shown = ", ".join(map(self.show, taken))
            # A wait that set its thread aside has no answer yet; it is said when it comes.
            given, self.waits = "waits" if self.waits else self.show(result), False
            engine.emit(
                LIBRARY_CALL,
                f"{name}({shown}) = {given}",
                self.techniques.get(name, ""),
            )
        if prototype.integer_result:
            engine.reg_write(prototype.integer_result, result)
        back = self.leave()
        popped = self.popped(name, None if model is None else model[0])
        if popped:
            sp_name = self.analysis.conventions.stack_pointer
            engine.reg_write(sp_name, (engine.reg_read(sp_name) or 0) + popped)
        return back

    def _libc(self, name: str) -> tuple[int, Service] | None:
        """The system call the C library's function `name` is, answered the library's way.

        The kernel answers an error as a small negative number; the library hands the
        program -1 and leaves the number where `errno` is.
        """
        real = LIBC.get(name, name)
        model, count = self.services.get(real), ARITY.get(real)
        if not self.posix or model is None or count is None:
            return None
        most = (1 << 8 * self.word) - 1

        def answer(os: Process, taken: list[Value]) -> Value:
            os.serving = real
            result = model(os, taken)
            if result is None or result <= most - 4096:
                return result
            os.engine.write(os.errno_at(), (most + 1 - result).to_bytes(4, "little"))
            return most

        return count, answer

    def errno_at(self) -> int:
        """Where the C library keeps the number of the last error."""
        # ponytail: one place for every thread; a place per thread when a program with
        # threads is seen to read another's error.
        self.files.errno_at = self.files.errno_at or self.allocate(16)
        return self.files.errno_at

    def popped(self, name: str, count: int | None) -> int:
        """The bytes of arguments the function called `name` takes off the stack itself."""
        return 0

    def service_arguments(self, name: str) -> list[Value]:
        """The arguments of the system call being made, by this system's convention."""
        abi = self.abi
        assert abi is not None
        return [self.engine.reg_read(r) for r in abi.syscall_arguments[: abi.syscall_arity(name)]]

    def gate_for(self, name: str, library_name: str = "") -> int:
        """The address that stands for the library function `name`; a call of it is seen."""
        name = self.alias(name)
        gate = self.import_gates.get(name)
        if gate is None:
            gate = IMPORTS + len(self.import_gates) * 16
            self.import_gates[name] = gate
            self.import_names[gate] = name
            self.engine.gates[gate] = self._imported
        if library_name:
            self.import_libraries[name] = library_name
        return gate

    def call_each(
        self,
        functions: list[int],
        answer: Value = 0,
        arguments: tuple[Value, ...] = (),
        popped: int = 0,
    ) -> None:
        """From a library model: call `functions` in turn, then return `answer` to its caller.

        Each is given `arguments`. `popped` is the bytes of its own arguments the
        model's function takes off the stack, which must go before anything is called.
        """
        back = self.leave()
        if back is None:
            return
        if popped:
            sp_name = self.analysis.conventions.stack_pointer
            self.engine.reg_write(sp_name, (self.engine.reg_read(sp_name) or 0) + popped)
        self.pending, self.resume, self.answer, self.goes = list(functions), back, answer, CONTINUE
        self.passes = list(arguments)

    def _continue(self, engine: Engine) -> int | None:
        if not self.pending:
            result = self.analysis.conventions.default.integer_result
            if self.then is not None:
                then, self.then = self.then, None
                return then(engine.reg_read(result) if result else None)
            if result:
                engine.reg_write(result, self.answer)
            return self.resume
        if self.x86:
            # Room for the return address `enter` puts in place.
            sp_name = self.analysis.conventions.stack_pointer
            engine.reg_write(sp_name, (engine.reg_read(sp_name) or 0) - self.word)
        self.enter(self.pending.pop(0), self.passes, CONTINUE)
        goes, self.goes = self.goes, None
        return goes

    def _stacked(self, index: int) -> Value:
        """A variable argument where the system passes them all on the stack."""
        sp = self.engine.reg_read(self.analysis.conventions.stack_pointer)
        if sp is None:
            return None
        return int.from_bytes(self.engine.read(sp + index * self.word, self.word), self.order)

    def argument(self, index: int) -> Value:
        """The argument at `index` of the call a gate was entered by."""
        engine, prototype = self.engine, self.analysis.conventions.default
        if index < len(prototype.integer_arguments):
            return engine.reg_read(prototype.integer_arguments[index])
        sp = engine.reg_read(self.analysis.conventions.stack_pointer)
        if sp is None or prototype.stack_arguments is None:
            return None
        slot = sp + prototype.stack_arguments
        slot += (index - len(prototype.integer_arguments)) * self.word
        if any(slot + byte in engine.cpu.unknown for byte in range(self.word)):
            return None
        return int.from_bytes(engine.read(slot, self.word), self.order)

    def enter(self, function: int, arguments: list[Value], back: int) -> None:
        """Have the gate go to `function` with `arguments`, to return to `back`."""
        engine, prototype = self.engine, self.analysis.conventions.default
        sp_name = self.analysis.conventions.stack_pointer
        sp = engine.reg_read(sp_name)
        assert sp is not None
        if self.x86:
            # The call left its return address at the top of the stack; it is replaced.
            stacked = arguments[len(prototype.integer_arguments) :]
            sp -= len(stacked) * self.word
            words = [back, *[value or 0 for value in stacked]]
            engine.write(sp, b"".join(word.to_bytes(self.word, self.order) for word in words))
            engine.reg_write(sp_name, sp)
        else:
            engine.reg_write("x30", back)
        for register, value in zip(prototype.integer_arguments, arguments, strict=False):
            engine.reg_write(register, value)
        self.goes = function

    def _returned(self, engine: Engine) -> None:
        result = self.analysis.conventions.default.integer_result
        engine.stop(f"main returned {self.show(engine.reg_read(result) if result else None)}")

    def leave(self) -> int | None:
        """Where a called function returns to, taking its return address as the processor would."""
        engine = self.engine
        if self.x86:
            sp_name = self.analysis.conventions.stack_pointer
            sp = engine.reg_read(sp_name)
            if sp is None:
                engine.stop("the stack pointer is not known")
                return None
            engine.reg_write(sp_name, sp + self.word)
            return int.from_bytes(engine.read(sp, self.word), self.order)
        return engine.reg_read("x30")
