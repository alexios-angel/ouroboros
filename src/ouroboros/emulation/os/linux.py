"""Linux: the stack the kernel leaves, the thread block, and its system calls."""

from __future__ import annotations

from ouroboros.emulation.memory import READ, WRITE
from ouroboros.emulation.os.process import RETURNED, STACK_TOP, THREAD, Process, library, table
from ouroboros.emulation.vm import Value

SERVICES, service = table()


class Linux(Process):
    system = "linux"
    services = SERVICES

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
    "close", "connect", "bind", "listen", "ioctl", "prctl", "kill", "rt_sigaction",
    "rt_sigprocmask", "sigaction", "sigprocmask", "signal", "setsid", "chdir", "nanosleep",
    "munmap", "mprotect", "fcntl", "fcntl64", "setsockopt", "unlink", "access", "futex",
    "arch_prctl", "set_thread_area", "umask", "setpgid",
):  # fmt: skip
    SERVICES[_name] = _zero


@service("write", "sendto")
def _write(_os: Process, args: list[Value]) -> Value:
    return args[2]


@service("read", "recvfrom")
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
