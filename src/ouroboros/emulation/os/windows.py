"""Windows: the thread and process blocks, the page the kernel shares, and Win32 models.

The blocks are filled from the same field tables the decompiler names them by
(`abi/profiles.py`), so what a program reads here is what the C says it reads.
Every value is a model's: the process is not being debugged, the build is the
profile's, and each answer is on the record.
"""

from __future__ import annotations

from pathlib import Path

from ouroboros.emulation.memory import READ, WRITE
from ouroboros.emulation.os.process import HEAP, RETURNED, STACK_TOP, Process, library, table
from ouroboros.emulation.vm import Value

SERVICES, service = table()

TEB, PEB, LOADER, PARAMETERS = 0x5000_0000, 0x5000_2000, 0x5000_3000, 0x5000_4000
SHARED = 0x7FFE_0000
# Three words the C runtime hands out pointers to: argc, argv and the environment.
CELLS = PARAMETERS + 0x300
# What the program is told about the system it is on: Windows 10, build 19045.
MAJOR, MINOR, BUILD = 10, 0, 19045


class Windows(Process):
    system = "windows"
    services = SERVICES

    def start(self, arguments: tuple[str, ...]) -> None:
        engine = self.engine
        base = int(self.analysis.program.meta("base", 0))
        # The file's headers sit at the image base, before the first section; start-up
        # code and anything that finds its own exports or resources reads them there.
        first = self.analysis.program.segments()[0].start
        binary = Path(str(self.analysis.program.meta("binary", "")))
        if base < first and engine.memory.region_at(base) is None and binary.is_file():
            with binary.open("rb") as file:
                headers = file.read(first - base)
            engine.map(
                base, first - base, READ, "headers", lambda at, size: headers[at - base :][:size]
            )
        engine.map(TEB, 0x5000, READ | WRITE, "thread and process blocks")
        engine.map(SHARED, 0x1000, READ, "KUSER_SHARED_DATA")
        self.words(TEB + 0x08, STACK_TOP, STACK_TOP - 0x10_0000)
        self.words(TEB + 0x30, TEB)
        self.words(TEB + 0x40, 1000, 1004)  # process and thread ids
        self.words(TEB + 0x60, PEB)
        # BeingDebugged and NtGlobalFlag stay zero: nobody is debugging a model.
        self.words(PEB + 0x10, base, LOADER, PARAMETERS)
        self.words(PEB + 0x30, HEAP)
        engine.write(PEB + 0x118, MAJOR.to_bytes(4, "little") + MINOR.to_bytes(4, "little"))
        engine.write(PEB + 0x120, BUILD.to_bytes(2, "little"))
        # The module lists hold nothing but their own heads.
        # ponytail: no module entries yet, so a walk of the loader's list ends at once;
        # entries for the program and the libraries it imports come with GetProcAddress.
        for head in (0x10, 0x20, 0x30):
            self.words(LOADER + head, LOADER + head, LOADER + head)
        line = " ".join(arguments).encode("utf-16-le") + b"\0\0"
        engine.write(PARAMETERS + 0x100, line)
        for field in (0x60, 0x70):
            engine.write(PARAMETERS + field, (len(line) - 2).to_bytes(2, "little"))
            self.words(PARAMETERS + field + 8, PARAMETERS + 0x100)
        shared = bytearray(0x1000)
        shared[0x26C:0x274] = MAJOR.to_bytes(4, "little") + MINOR.to_bytes(4, "little")
        shared[0x260:0x264] = BUILD.to_bytes(4, "little")
        engine.memory.write(SHARED, bytes(shared), force=True)
        engine.reg_write("GS_OFFSET" if self.word == 8 else "FS_OFFSET", TEB)
        # The C runtime's own cells: the argument count, the argument vector, the environment.
        places = self.strings(PARAMETERS + 0x800, arguments)
        self.words(PARAMETERS + 0x400, *places, 0)
        self.words(CELLS, len(arguments), PARAMETERS + 0x400, PARAMETERS + 0x400 + 8 * len(places))
        # The entry is called like a function; when it returns, the process is over.
        sp = STACK_TOP - 0x2000
        self.words(sp, RETURNED)
        engine.reg_write(self.analysis.conventions.stack_pointer, sp)


# Win32 and C-runtime functions. ponytail: the ones a small program's start-up and
# an unpacker's plainest steps call; more are rows of this table.


@library("IsDebuggerPresent", 0)
def _debugger(os: Process, _args: list[Value]) -> Value:
    return os.choose("is a debugger attached (IsDebuggerPresent)", 0, 1)


@library("GetCurrentProcessId", 0)
def _process_id(_os: Process, _args: list[Value]) -> Value:
    return 1000


@library("GetCurrentThreadId", 0)
def _thread_id(_os: Process, _args: list[Value]) -> Value:
    return 1004


@library("GetLastError", 0)
@library("SetUnhandledExceptionFilter", 1)
@library("InitializeCriticalSection", 1)
@library("EnterCriticalSection", 1)
@library("LeaveCriticalSection", 1)
@library("DeleteCriticalSection", 1)
@library("Sleep", 1)
@library("CloseHandle", 1)
def _quiet(_os: Process, _args: list[Value]) -> Value:
    return 0


@library("GetTickCount", 0)
@library("GetTickCount64", 0)
def _ticks(os: Process, _args: list[Value]) -> Value:
    return os.engine.cpu.steps // 1000


@library("VirtualAlloc", 4)
def _virtual_alloc(os: Process, args: list[Value]) -> Value:
    return os.allocate(args[1])


@library("VirtualProtect", 4)
def _virtual_protect(_os: Process, _args: list[Value]) -> Value:
    return 1


@library("GetModuleHandleA", 1)
@library("GetModuleHandleW", 1)
def _module(os: Process, args: list[Value]) -> Value:
    # Asked with no name, a program gets its own base; any other module is unknown.
    return int(os.analysis.program.meta("base", 0)) if args[0] == 0 else None


@library("ExitProcess", 1)
@library("TerminateProcess", 2)
def _exit_process(os: Process, args: list[Value]) -> Value:
    os.engine.stop(f"the program exited with {os.show(args[-1])}")
    return 0


def cell(name: str, index: int) -> None:
    library(name, 0)(lambda os, _args: CELLS + index * os.word)


cell("__p___argc", 0)
cell("__p___argv", 1)
cell("__p__environ", 2)
cell("__p__commode", 3)
cell("__p__fmode", 4)

for _name, _count in {
    "_crt_atexit": 1, "setvbuf": 4, "_configure_narrow_argv": 1, "_set_app_type": 1,
    "_initialize_narrow_environment": 0, "_set_new_mode": 1, "_configthreadlocale": 1,
    "__setusermatherr": 1, "_set_invalid_parameter_handler": 1, "signal": 2, "_cexit": 0,
    "fflush": 1, "_initterm_e": 2, "TlsGetValue": 1,
}.items():  # fmt: skip
    library(_name, _count)(_quiet)


@library("__acrt_iob_func", 1)
def _stream(_os: Process, args: list[Value]) -> Value:
    return None if args[0] is None else CELLS + 0x80 + 8 * args[0]


@library("_initterm", 2)
def _initterm(os: Process, args: list[Value]) -> Value:
    # ponytail: the functions in the table (static constructors) are listed, not called;
    # calling each in turn needs a gate that comes back here.
    first, last = args
    if first is not None and last is not None and first < last < first + 0x1000:
        table = os.engine.read(first, last - first)
        entries = [
            int.from_bytes(table[i : i + os.word], "little") for i in range(0, len(table), os.word)
        ]
        listed = ", ".join(f"{entry:#x}" for entry in entries if entry)
        if listed:
            os.engine.emit("not run", f"start-up functions listed and skipped: {listed}")
    return 0
