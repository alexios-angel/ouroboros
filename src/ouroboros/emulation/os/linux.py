"""Linux, as a program sees it: a process image, and answers to its system calls.

Nothing here reaches the host. A file opened is a number handed back, a
connection made is a line in the record, and the time is the step count. Each
answer is a model's, and the event says what the program was told.

A service is a function registered with `service`; it is given the machine and
the arguments and returns the result (or None for "nobody knows"). A service
with no model is answered with an unknown and recorded as such.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from ouroboros.emulation.engine import USEROP, Engine
from ouroboros.emulation.memory import EXECUTE, READ, WRITE
from ouroboros.emulation.vm import Value
from ouroboros.sleigh.types import RawPcodeOp

if TYPE_CHECKING:
    from ouroboros.analysis.session import Analysis

SYSTEM_CALL = "system call"
LIBRARY_CALL = "library call"

STACK_TOP, STACK_SIZE = 0x7FFF_0000, 0x10_0000
HEAP = 0x6000_0000
THREAD = 0x5000_0000
# Where control goes for a system call made through an interrupt, and for a
# call of an import: addresses nothing is mapped at, each a gate.
KERNEL = 0xFFFF_F000
RETURNED = 0xFFFF_E000
IMPORTS = 0xFFFF_0000

Service = Callable[["Linux", list[Value]], Value]
SERVICES: dict[str, Service] = {}
# A library function's model: how many arguments it takes, and its answer.
LIBRARY: dict[str, tuple[int, Service]] = {}


def library(name: str, count: int) -> Callable[[Service], Service]:
    def register(model: Service) -> Service:
        LIBRARY[name] = (count, model)
        return model

    return register


def service(*names: str) -> Callable[[Service], Service]:
    def register(model: Service) -> Service:
        for name in names:
            SERVICES[name] = model
        return model

    return register


class Linux:
    """One Linux process over an engine."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.analysis: Analysis = engine.analysis
        self.abi = self.analysis.abi
        self.word = self.analysis.pointer_size
        self.handles = 3
        self.top = HEAP
        self.entry = 0
        self.import_names: dict[int, str] = {}
        self.order: Literal["little", "big"] = (
            "big" if self.analysis.language.bigendian else "little"
        )
        self.x86 = str(self.analysis.program.meta("language")).startswith("x86")
        # Where a library model asked for control to go, in place of returning.
        self.goes: int | None = None

    # The process image

    def load(self, arguments: tuple[str, ...] = ("program",)) -> int:
        """Map the program, a stack with its arguments, and the gates. Gives the entry."""
        engine, program = self.engine, self.analysis.program
        for segment in program.segments():
            permissions = (
                (READ if segment.readable else 0)
                | (WRITE if segment.writable else 0)
                | (EXECUTE if segment.executable else 0)
            )
            engine.map(segment.start, segment.size, permissions, segment.name, program.read)
        engine.map(STACK_TOP - STACK_SIZE, STACK_SIZE, READ | WRITE, "stack")
        engine.map(HEAP, 0x1000_0000, READ | WRITE, "heap")
        # The stack as the kernel leaves it: a count, the arguments, no environment.
        order = "big" if self.analysis.language.bigendian else "little"
        text = STACK_TOP - 0x1000
        words = [len(arguments)]
        for argument in arguments:
            words.append(text)
            engine.write(text, argument.encode() + b"\0")
            text += len(argument) + 1
        words += [0, 0, 0, 0]
        sp = STACK_TOP - 0x2000
        engine.write(sp, b"".join(word.to_bytes(self.word, order) for word in words))
        engine.reg_write(self.analysis.conventions.stack_pointer, sp)
        # An import's slot holds an address that is a gate, so a call through it is seen.
        for index, (slot, name, _) in enumerate(program.imports()):
            gate = IMPORTS + index * 16
            self.import_names[gate] = name
            engine.gates[gate] = self._imported
            if engine.memory.region_at(slot) is not None:
                engine.write(slot, gate.to_bytes(self.word, order))
        # A thread block whose first word is its own address, as both x86 models keep it.
        engine.map(THREAD, 0x2000, READ | WRITE, "thread block")
        engine.write(THREAD + 0x1000, (THREAD + 0x1000).to_bytes(self.word, order))
        thread = "tpidr_el0" if not self.x86 else "FS_OFFSET" if self.word == 8 else "GS_OFFSET"
        engine.reg_write(thread, THREAD + 0x1000)
        engine.gates[KERNEL] = self._interrupt
        engine.gates[RETURNED] = self._returned
        engine.hook_add(USEROP, self._userop)
        self.entry = int(program.meta("entry", 0))
        return self.entry

    # System calls

    def _userop(self, engine: Engine, name: str, op: RawPcodeOp) -> Value:
        if self.abi is None or name not in self.abi.syscall_userops:
            return None
        if op.output is None:
            self.system_call()
            return None
        # An interrupt gives the place its handler is at; the call that follows goes there.
        return KERNEL

    def _interrupt(self, engine: Engine) -> None:
        self.system_call()

    def system_call(self) -> None:
        engine, abi = self.engine, self.abi
        assert abi is not None
        number = engine.reg_read(abi.syscall_number)
        name = None if number is None else abi.syscall_name(number)
        if name is None:
            engine.emit(
                SYSTEM_CALL, f"service {number if number is None else hex(number)}: no name"
            )
            engine.reg_write(abi.syscall_result, None)
            return
        taken = [engine.reg_read(r) for r in abi.syscall_arguments[: abi.syscall_arity(name)]]
        model = SERVICES.get(name)
        result = model(self, taken) if model is not None else None
        told = "nobody knows (no model)" if model is None else self.show(result)
        engine.emit(SYSTEM_CALL, f"{name}({', '.join(self.show(v) for v in taken)}) = {told}")
        engine.reg_write(abi.syscall_result, result)

    def show(self, value: Value) -> str:
        if value is None:
            return "?"
        text = self.engine.text_at(value)
        if text is not None:
            return '"' + text.encode("unicode_escape").decode().replace('"', '\\"') + '"'
        return str(value) if value < 10 else hex(value)

    # Library calls

    def _imported(self, engine: Engine) -> int | None:
        """A call of a library function: answered by its model, or recorded and left unknown."""
        name = self.import_names.get(engine.cpu.target or 0, "?")
        prototype = self.analysis.conventions.default
        model = LIBRARY.get(name)
        if model is None:
            engine.emit(LIBRARY_CALL, f"{name}(...) = nobody knows (no model)")
            result: Value = None
        else:
            count, answer = model
            taken = [self.argument(index) for index in range(count)]
            result = answer(self, taken)
            if self.goes is not None:
                goes, self.goes = self.goes, None
                engine.emit(LIBRARY_CALL, f"{name}({', '.join(map(self.show, taken))})")
                return goes
            shown = ", ".join(map(self.show, taken))
            engine.emit(LIBRARY_CALL, f"{name}({shown}) = {self.show(result)}")
        if prototype.integer_result:
            engine.reg_write(prototype.integer_result, result)
        return self.leave()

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


def _zero(_os: Linux, _args: list[Value]) -> Value:
    return 0


for _name in (
    "close", "connect", "bind", "listen", "ioctl", "prctl", "kill", "rt_sigaction",
    "rt_sigprocmask", "sigaction", "sigprocmask", "signal", "setsid", "chdir", "nanosleep",
    "munmap", "mprotect", "fcntl", "fcntl64", "setsockopt", "unlink", "access", "futex",
    "arch_prctl", "set_thread_area", "umask", "setpgid",
):  # fmt: skip
    SERVICES[_name] = _zero


@service("write", "sendto")
def _write(_os: Linux, args: list[Value]) -> Value:
    return args[2]


@service("read", "recvfrom")
def _read(_os: Linux, _args: list[Value]) -> Value:
    return 0  # the end of the input: nothing is there to read


@service("open", "openat", "socket", "dup", "accept4")
def _handle(os: Linux, _args: list[Value]) -> Value:
    os.handles += 1
    return os.handles - 1


@service("getpid", "gettid")
def _getpid(_os: Linux, _args: list[Value]) -> Value:
    return 1000


@service("getppid")
def _getppid(_os: Linux, _args: list[Value]) -> Value:
    return 1


@service("getuid", "getuid32")
def _getuid(_os: Linux, _args: list[Value]) -> Value:
    return 1000


@service("time", "gettimeofday", "clock_gettime")
def _time(os: Linux, _args: list[Value]) -> Value:
    # The clock is the step count over a fixed day, so a run always repeats.
    return 1_700_000_000 + os.engine.cpu.steps // 1000


@service("fork", "vfork", "clone")
def _fork(_os: Linux, _args: list[Value]) -> Value:
    return 0  # the child's side is the one followed


@service("brk")
def _brk(os: Linux, args: list[Value]) -> Value:
    if args[0]:
        os.top = max(os.top, args[0])
    return os.top


@service("mmap", "mmap2")
def _mmap(os: Linux, args: list[Value]) -> Value:
    size = ((args[1] or 0x1000) + 0xFFF) & ~0xFFF
    os.top = (os.top + 0xFFF) & ~0xFFF
    os.top += size
    return os.top - size


@service("exit", "exit_group")
def _exit(os: Linux, args: list[Value]) -> Value:
    os.engine.stop(f"the program exited with {os.show(args[0])}")
    return 0


# Library functions. ponytail: the few a C program's start-up and plainest code call;
# string and memory functions come next, as rows of this table.


@library("__libc_start_main", 3)
def _start_main(os: Linux, args: list[Value]) -> Value:
    if args[0] is None:
        os.engine.stop("the address of main is not known")
        return None
    os.enter(args[0], [args[1], args[2], 0], RETURNED)
    return None


@library("__cxa_finalize", 1)
@library("__gmon_start__", 0)
@library("__cxa_atexit", 3)
@library("atexit", 1)
def _nothing(_os: Linux, _args: list[Value]) -> Value:
    return 0


@library("exit", 1)
@library("_exit", 1)
@library("abort", 0)
def _leave(os: Linux, args: list[Value]) -> Value:
    os.engine.stop(f"the program exited with {os.show(args[0]) if args else 'abort'}")
    return 0


@library("puts", 1)
def _puts(os: Linux, _args: list[Value]) -> Value:
    return 1


@library("strlen", 1)
def _strlen(os: Linux, args: list[Value]) -> Value:
    text = None if args[0] is None else os.engine.text_at(args[0])
    return None if text is None else len(text)
