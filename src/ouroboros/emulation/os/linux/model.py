"""Linux: the stack the kernel leaves, the thread block, and its system calls."""

from __future__ import annotations

from typing import ClassVar

from ouroboros.emulation.memory import READ, WRITE
from ouroboros.emulation.os.descriptors import CALLS, File, number_of
from ouroboros.emulation.os.machine import LOCAL
from ouroboros.emulation.os.process import RETURNED, STACK_TOP, THREAD, Process, library, table
from ouroboros.emulation.os.threads import FOREVER, spot
from ouroboros.emulation.vm import Value

SERVICES, service = table()


# What 32-bit x86 numbers the socket calls by, inside its one service for them all, and
# how many arguments each takes.
SOCKET_CALLS = {
    1: ("socket", 3), 2: ("bind", 3), 3: ("connect", 3), 4: ("listen", 2), 5: ("accept", 3),
    6: ("getsockname", 3), 7: ("getpeername", 3), 9: ("send", 4), 10: ("recv", 4),
    11: ("sendto", 6), 12: ("recvfrom", 6), 13: ("shutdown", 2), 14: ("setsockopt", 5),
    15: ("getsockopt", 5), 18: ("accept4", 4),
}  # fmt: skip


class Linux(Process):
    system = "linux"
    posix = True
    services = SERVICES
    techniques: ClassVar[dict[str, str]] = {"connect": "T1095"}

    def start(self, arguments: tuple[str, ...]) -> None:
        engine = self.engine
        # The stack as the kernel leaves it: a count, the arguments, no environment.
        places = self.strings(STACK_TOP - 0x1000, arguments)
        sp = STACK_TOP - 0x2000
        self.words(sp, len(arguments), *places, 0, 0, 0, 0)
        engine.reg_write(self.analysis.conventions.stack_pointer, sp)
        # A thread block whose first word is its own address, as both x86 models keep it.
        engine.map(THREAD, 0x2000, READ | WRITE, "thread block")
        self.words(THREAD + 0x1000, THREAD + 0x1000)
        self.thread_pointer(THREAD + 0x1000)

    def thread_pointer(self, value: int) -> None:
        thread = "tpidr_el0" if not self.x86 else "FS_OFFSET" if self.word == 8 else "GS_OFFSET"
        self.engine.reg_write(thread, value)

    def thread_block(self, identity: int, low: int, high: int) -> None:
        block = self.allocate(0x2000) + 0x1000
        self.words(block, block)
        self.thread_pointer(block)


def _zero(_os: Process, _args: list[Value]) -> Value:
    return 0


for _name in (
    "bind", "listen", "prctl", "kill", "rt_sigaction", "shutdown",
    "rt_sigprocmask", "sigaction", "sigprocmask", "signal", "setsid", "chdir",
    "munmap", "mprotect", "setsockopt", "unlink", "access",
    "arch_prctl", "set_thread_area", "umask", "setpgid",
):  # fmt: skip
    SERVICES[_name] = _zero


@service("connect")
def _connect(os: Process, _args: list[Value]) -> Value:
    """Nothing is on the other end, so what the program is told is a choice: yes, or refused."""
    refused = -111 & ((1 << 8 * os.word) - 1)
    return os.choose("does anyone answer (connect)", 0, refused)


@service("getsockname")
def _getsockname(os: Process, args: list[Value]) -> Value:
    """The made-up machine's own address, as a program asks to learn which one it has."""
    if args[1] is None:
        return None
    os.engine.write(args[1], b"\x02\x00" + (49152).to_bytes(2, "big") + bytes(LOCAL) + bytes(8))
    if args[2]:
        os.engine.write(args[2], (16).to_bytes(4, "little"))
    return 0


@service("socketcall")
def _socketcall(os: Process, args: list[Value]) -> Value:
    """32-bit x86's one service for every socket call: which call, and where its arguments are."""
    which, at = args
    if which not in SOCKET_CALLS or at is None:
        return None
    name, count = SOCKET_CALLS[which]
    taken: list[Value] = [
        int.from_bytes(os.engine.read(at + 4 * index, 4), "little") for index in range(count)
    ]
    return os.serve(name, taken)


@service("gettid", "set_tid_address")
def _gettid(os: Process, _args: list[Value]) -> Value:
    running = os.threads.current
    return running.id if running else 1000


@service("getpid")
def _getpid(_os: Process, _args: list[Value]) -> Value:
    return 1000


@service("getppid")
def _getppid(_os: Process, _args: list[Value]) -> Value:
    return 1


@service("getuid", "getuid32")
def _getuid(_os: Process, _args: list[Value]) -> Value:
    return 1000


@service("time", "gettimeofday", "clock_gettime")
def _time(os: Process, _args: list[Value]) -> Value:
    # The clock is the step count over a fixed day, so a run always repeats.
    return 1_700_000_000 + os.threads.clock() // 1_000_000


@service("fork", "vfork")
def _fork(_os: Process, _args: list[Value]) -> Value:
    return 0  # the child's side is the one followed


SHARES_MEMORY, SETS_POINTER, CLEARS_WORD = 0x100, 0x80000, 0x200000


@service("clone")
def _clone(os: Process, args: list[Value]) -> Value:
    """A new process (the child's side is followed), or with shared memory a new thread."""
    flags, stack = args[0], args[1]
    if flags is None or not flags & SHARES_MEMORY:
        return 0
    cpu = os.engine.cpu
    # The last two arguments are the other way round on x86-64.
    pointer, word = (args[4], args[3]) if os.x86 and os.word == 8 else (args[3], args[4])
    after = cpu.pc + cpu.fetch(cpu.pc)[0]
    thread = os.threads.clone(after, stack, pointer if flags & SETS_POINTER else 0)
    thread.cleared = (word or 0) if flags & CLEARS_WORD else 0
    os.engine.emit("thread", f"thread {thread.id} made by clone, to go on at {after:#x}", "T1106")
    return thread.id


WAIT, WAKE, WAIT_BITS, WAKE_BITS = 0, 1, 9, 10


@service("futex")
def _futex(os: Process, args: list[Value]) -> Value:
    """Wait while a word of memory holds a value, or wake those who wait on it."""
    at, how, value = args[:3]
    if not at or how is None or value is None:
        return None
    how &= 0x7F
    if how in (WAKE, WAKE_BITS):
        return min(value, os.threads.wake(spot(at), value > 1))
    if how not in (WAIT, WAIT_BITS):
        return 0
    if int.from_bytes(os.engine.read(at, 4), "little") != value & 0xFFFFFFFF:
        return -11 & ((1 << 8 * os.word) - 1)  # it changed already: try again
    # ponytail: a time limit is not read; the wait lasts until a wake.
    return os.threads.park(spot(at), 0, FOREVER, 0, gives=0)


@service("nanosleep", "sched_yield")
def _nanosleep(os: Process, args: list[Value]) -> Value:
    """Sleep for the seconds and nanoseconds in the record given; with none, give way."""
    time = 0
    if args and args[0]:
        raw = os.engine.read(args[0], 2 * os.word)
        seconds, nanos = (int.from_bytes(raw[i : i + os.word], "little") for i in (0, os.word))
        time = seconds * 1000 + nanos // 1_000_000
    os.threads.sleep(time)
    return 0


@service("brk")
def _brk(os: Process, args: list[Value]) -> Value:
    if args[0]:
        os.top = max(os.top, args[0])
    return os.top


@service("mmap", "mmap2")
def _mmap(os: Process, args: list[Value]) -> Value:
    """Fresh memory, holding a file's bytes when a descriptor of one is given."""
    at = os.allocate(args[1], whole=True)
    thing = None if args[4] is None else os.files.open.get(number_of(os, args[4]))
    if isinstance(thing, File) and args[1]:
        # ponytail: a copy from the file's start; what the program then stores is not
        # written back to the file, and a place further in is not read.
        os.engine.write(at, bytes(thing.data[: args[1]]))
    return at


@service("exit", "exit_group")
def _exit(os: Process, args: list[Value]) -> Value:
    threads = os.threads
    alone = sum(not thread.done for thread in threads.all) <= 1
    # `exit` ends one thread; the program ends with its last thread, or by `exit_group`.
    if alone or os.serving == "exit_group":
        os.engine.stop(f"the program exited with {os.show(args[0])}")
    else:
        threads.end(args[0])
    return 0


@library("__libc_start_main", 3)
def _start_main(os: Process, args: list[Value]) -> Value:
    if args[0] is None:
        os.engine.stop("the address of main is not known")
        return None
    os.enter(args[0], [args[1], args[2], 0], RETURNED)
    return None


@service("ptrace")
def _ptrace(os: Process, _args: list[Value]) -> Value:
    # A program that asks to be traced is refused when something traces it already.
    return os.choose("is a tracer attached (ptrace)", 0, (1 << (8 * os.word)) - 1)


# Whatever a program opens is a descriptor, and these calls serve every kind.
SERVICES.update(CALLS)
