"""Linux: the stack the kernel leaves, the thread block, and its system calls."""

from __future__ import annotations

from typing import ClassVar

from ouroboros.emulation.memory import READ, WRITE
from ouroboros.emulation.os.machine import LOCAL
from ouroboros.emulation.os.process import RETURNED, STACK_TOP, THREAD, Process, library, table
from ouroboros.emulation.vm import Value

SERVICES, service = table()


# The argument of each call that is a socket address.
ADDRESSED = {"connect": 1, "bind": 1, "sendto": 4}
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
    services = SERVICES
    techniques: ClassVar[dict[str, str]] = {"connect": "T1095"}

    def shown(self, name: str, taken: list[Value]) -> list[str]:
        """A socket address is shown as the host and port it names, so it is an indicator."""
        out, place = super().shown(name, taken), ADDRESSED.get(name)
        at = None if place is None or place >= len(taken) else taken[place]
        if at is not None and self.engine.memory.region_at(at) is not None:
            raw = self.engine.read(at, 8)
            # ponytail: IPv4 only (family 2); other families stay a number.
            if int.from_bytes(raw[:2], "little") == 2 and place is not None:
                port = int.from_bytes(raw[2:4], "big")
                out[place] = f'"{".".join(map(str, raw[4:8]))}:{port}"'
        return out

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
        thread = "tpidr_el0" if not self.x86 else "FS_OFFSET" if self.word == 8 else "GS_OFFSET"
        engine.reg_write(thread, THREAD + 0x1000)


def _zero(_os: Process, _args: list[Value]) -> Value:
    return 0


for _name in (
    "close", "bind", "listen", "ioctl", "prctl", "kill", "rt_sigaction", "shutdown",
    "rt_sigprocmask", "sigaction", "sigprocmask", "signal", "setsid", "chdir", "nanosleep",
    "munmap", "mprotect", "fcntl", "fcntl64", "setsockopt", "unlink", "access", "futex",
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


@service("write", "sendto", "send")
def _write(_os: Process, args: list[Value]) -> Value:
    return args[2]


@service("read", "recvfrom", "recv")
def _read(_os: Process, _args: list[Value]) -> Value:
    return 0  # the end of the input: nothing is there to read


@service("open", "openat", "socket", "dup", "accept4")
def _handle(os: Process, _args: list[Value]) -> Value:
    os.handles += 1
    return os.handles - 1


@service("getpid", "gettid")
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
    return 1_700_000_000 + os.engine.cpu.steps // 1000


@service("fork", "vfork", "clone")
def _fork(_os: Process, _args: list[Value]) -> Value:
    return 0  # the child's side is the one followed


@service("brk")
def _brk(os: Process, args: list[Value]) -> Value:
    if args[0]:
        os.top = max(os.top, args[0])
    return os.top


@service("mmap", "mmap2")
def _mmap(os: Process, args: list[Value]) -> Value:
    return os.allocate(args[1])


@service("exit", "exit_group")
def _exit(os: Process, args: list[Value]) -> Value:
    os.engine.stop(f"the program exited with {os.show(args[0])}")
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
