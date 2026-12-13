"""Windows: the thread and process blocks, the loader's module lists, and Win32 models.

The blocks are laid out for 32-bit and 64-bit programs from the tables below,
which hold the same fields the decompiler names (`abi/profiles.py`). Every
value is a model's: the answers to "am I watched" come from `hide.py`, the
build is the one below, and each answer is on the record.
"""

from __future__ import annotations

from pathlib import Path

import ouroboros.emulation.os.hide as hide
from ouroboros.emulation.engine import FAULT, Engine
from ouroboros.emulation.memory import EXECUTE, READ, WRITE, Fault
from ouroboros.emulation.os.exceptions import ACCESS_VIOLATION, BREAKPOINT, raise_exception
from ouroboros.emulation.os.process import (
    HEAP,
    KERNEL,
    LIBRARY,
    RETURNED,
    STACK_TOP,
    Process,
    library,
    table,
)
from ouroboros.emulation.vm import Value
from ouroboros.sleigh.types import RawPcodeOp

SERVICES, service = table()

TEB, PEB, LOADER, PARAMETERS, RAISED, ENTRIES = (
    0x5000_0000,
    0x5000_2000,
    0x5000_3000,
    0x5000_4000,
    0x5000_6000,
    0x5000_8000,
)
SHARED = 0x7FFE_0000
# Three words the C runtime hands out pointers to: argc, argv and the environment.
CELLS = PARAMETERS + 0x300
# What the program is told about the system it is on: Windows 10, build 19045.
MAJOR, MINOR, BUILD = 10, 0, 19045
ERROR_FILE_NOT_FOUND = 2

# Offsets that differ between 32-bit and 64-bit programs, by word size.
LAYOUT = {
    8: {
        "stack": 0x08, "self": 0x30, "ids": 0x40, "peb": 0x60, "last_error": 0x68,
        "image": 0x10, "ldr": 0x18, "parameters": 0x20, "heap": 0x30,
        "version": 0x118, "build": 0x120, "lists": 0x10,
        "base": 0x30, "full_name": 0x48, "base_name": 0x58, "entry_size": 0x80,
        "image_path": 0x60, "command_line": 0x70, "modules": 0x7FF8_0000_0000,
    },
    4: {
        "stack": 0x04, "self": 0x18, "ids": 0x20, "peb": 0x30, "last_error": 0x34,
        "image": 0x08, "ldr": 0x0C, "parameters": 0x10, "heap": 0x18,
        "version": 0xA4, "build": 0xAC, "lists": 0x0C,
        "base": 0x18, "full_name": 0x24, "base_name": 0x2C, "entry_size": 0x60,
        "image_path": 0x38, "command_line": 0x40, "modules": 0x7000_0000,
    },
}  # fmt: skip
# Libraries whose functions leave their arguments on the stack for the caller (C's convention);
# on 32-bit Windows every other library's functions take them off themselves.
C_RUNTIME = ("msvcr", "msvcp", "ucrt", "api-ms-win-crt", "vcruntime", "crtdll")
# How many arguments well-known functions take, for the ones that have no model:
# a 32-bit caller's stack is right again only if this is known.
ARITY = {
    "CreateFileA": 7, "CreateFileW": 7, "ReadFile": 5, "WriteFile": 5, "SetFilePointer": 4,
    "GetFileSize": 2, "DeleteFileA": 1, "DeleteFileW": 1, "CopyFileA": 3, "CopyFileW": 3,
    "MoveFileA": 2, "MoveFileW": 2, "CreateDirectoryA": 2, "CreateDirectoryW": 2,
    "FindFirstFileA": 2, "FindFirstFileW": 2, "FindNextFileA": 2, "FindNextFileW": 2,
    "FindClose": 1, "GetFileAttributesA": 1, "GetFileAttributesW": 1,
    "GetTempPathA": 2, "GetTempPathW": 2, "GetWindowsDirectoryA": 2, "GetWindowsDirectoryW": 2,
    "GetSystemDirectoryA": 2, "GetSystemDirectoryW": 2, "GetModuleFileNameA": 3,
    "GetModuleFileNameW": 3, "CreateProcessA": 10, "CreateProcessW": 10, "WinExec": 2,
    "ShellExecuteA": 6, "ShellExecuteW": 6, "CreateThread": 6, "CreateRemoteThread": 7,
    "OpenProcess": 3, "WriteProcessMemory": 5, "ReadProcessMemory": 5, "VirtualAllocEx": 5,
    "VirtualFree": 3, "VirtualQuery": 3, "WaitForSingleObject": 2, "CreateMutexA": 3,
    "CreateMutexW": 3, "OpenMutexA": 3, "OpenMutexW": 3, "CreateEventA": 4, "CreateEventW": 4,
    "RegOpenKeyExA": 5, "RegOpenKeyExW": 5, "RegQueryValueExA": 6, "RegQueryValueExW": 6,
    "RegSetValueExA": 6, "RegSetValueExW": 6, "RegCreateKeyExA": 9, "RegCreateKeyExW": 9,
    "RegCloseKey": 1, "RegDeleteValueA": 2, "RegDeleteValueW": 2,
    "WSAStartup": 2, "WSACleanup": 0, "socket": 3, "connect": 3, "send": 4, "recv": 4,
    "closesocket": 1, "bind": 3, "listen": 2, "accept": 3, "gethostbyname": 1, "inet_addr": 1,
    "htons": 1, "InternetOpenA": 5, "InternetOpenW": 5, "InternetOpenUrlA": 6,
    "InternetOpenUrlW": 6, "InternetConnectA": 8, "InternetConnectW": 8, "HttpOpenRequestA": 8,
    "HttpOpenRequestW": 8, "HttpSendRequestA": 5, "HttpSendRequestW": 5, "InternetReadFile": 4,
    "InternetCloseHandle": 1, "URLDownloadToFileA": 5, "URLDownloadToFileW": 5,
    "GetSystemInfo": 1, "GetVersionExA": 1, "GetVersionExW": 1, "GetComputerNameA": 2,
    "GetComputerNameW": 2, "GetUserNameA": 2, "GetUserNameW": 2, "GetSystemTimeAsFileTime": 1,
    "QueryPerformanceCounter": 1, "QueryPerformanceFrequency": 1, "GetLocalTime": 1,
    "GetSystemTime": 1, "MultiByteToWideChar": 6, "WideCharToMultiByte": 8, "lstrcmpA": 2,
    "lstrcmpW": 2, "lstrcmpiA": 2, "lstrcmpiW": 2, "MessageBoxA": 4, "MessageBoxW": 4,
    "GetEnvironmentVariableA": 3, "GetEnvironmentVariableW": 3, "SetErrorMode": 1,
    "FreeLibrary": 1, "TlsAlloc": 0, "TlsSetValue": 2, "TlsFree": 1, "FlsAlloc": 1,
    "FlsSetValue": 2, "FlsGetValue": 1, "InitializeCriticalSectionAndSpinCount": 2,
    "GetStartupInfoA": 1, "GetStartupInfoW": 1, "GetStdHandle": 1, "GetFileType": 1,
    "SetHandleCount": 1, "GetACP": 0, "GetOEMCP": 0, "GetCPInfo": 2, "IsValidCodePage": 1,
    "UnhandledExceptionFilter": 1, "RtlUnwind": 4, "InterlockedIncrement": 1,
    "InterlockedDecrement": 1, "InterlockedExchange": 2, "HeapCreate": 3, "HeapDestroy": 1,
    "HeapReAlloc": 4, "HeapSize": 3, "LocalAlloc": 2, "LocalFree": 1, "GlobalAlloc": 2,
    "GlobalFree": 1, "IsProcessorFeaturePresent": 1, "CreateToolhelp32Snapshot": 2,
    "Process32First": 2, "Process32Next": 2, "Process32FirstW": 2, "Process32NextW": 2,
    "AdjustTokenPrivileges": 6, "OpenProcessToken": 3, "LookupPrivilegeValueA": 3,
    "LookupPrivilegeValueW": 3, "CryptAcquireContextA": 5, "CryptAcquireContextW": 5,
    "CryptGenRandom": 3, "CryptReleaseContext": 2, "CryptCreateHash": 5, "CryptHashData": 4,
    "CryptDeriveKey": 5, "CryptEncrypt": 7, "CryptDecrypt": 6, "CryptDestroyKey": 1,
    "CryptDestroyHash": 1,
}  # fmt: skip


class Windows(Process):
    system = "windows"
    services = SERVICES

    def start(self, arguments: tuple[str, ...]) -> None:
        engine, word = self.engine, self.word
        at = self.at = LAYOUT[word]
        self.build = str(BUILD)
        self.last_error = 0
        self.modules: dict[str, int] = {}
        program = self.analysis.program
        base = self.base = int(program.meta("base", 0))
        self.record, self.vector = RAISED, 0
        if word == 8:
            engine.hook_add(FAULT, self._fault)
        # The file's headers sit at the image base, before the first section; start-up
        # code and anything that finds its own exports or resources reads them there.
        first = program.segments()[0].start
        binary = Path(str(program.meta("binary", "")))
        if base < first and engine.memory.region_at(base) is None and binary.is_file():
            with binary.open("rb") as file:
                headers = file.read(first - base)
            engine.map(
                base, first - base, READ, "headers", lambda at, size: headers[at - base :][:size]
            )
        engine.map(TEB, 0x10000, READ | WRITE, "thread and process blocks")
        engine.map(SHARED, 0x1000, READ, "KUSER_SHARED_DATA")
        self.words(TEB + at["stack"], STACK_TOP, STACK_TOP - 0x10_0000)
        self.words(TEB + at["self"], TEB)
        self.words(TEB + at["ids"], 1000, 1004)  # process and thread ids
        self.words(TEB + at["peb"], PEB)
        if word == 4:
            self.words(TEB, 0xFFFFFFFF)  # the end of the chain of exception handlers
        self.words(PEB + at["image"], base)
        self.words(PEB + at["ldr"], LOADER)
        self.words(PEB + at["parameters"], PARAMETERS)
        self.words(PEB + at["heap"], HEAP)
        engine.write(PEB + at["version"], MAJOR.to_bytes(4, "little") + MINOR.to_bytes(4, "little"))
        engine.write(PEB + at["build"], BUILD.to_bytes(2, "little"))
        # The process heap's header, whose flags differ under a debugger; what a program
        # allocates comes after it.
        for offset, plain, _ in hide.HEAP_FLAGS[word]:
            engine.write(HEAP + offset, plain.to_bytes(4, "little"))
        self.top = HEAP + 0x1000
        for offset, size, question, watched in hide.FIELDS[word]:
            self.watch_field(PEB + offset, size, question, watched)
        for offset, _, watched in hide.HEAP_FLAGS[word]:
            self.watch_field(HEAP + offset, 4, "the process heap's flags", watched)
        # The loader's three lists: the program first, then the system's own libraries and
        # the ones the program imports, each with a base and a name.
        names = [binary.name or "program.exe", "ntdll.dll", "KERNEL32.DLL", "KERNELBASE.dll"]
        names += sorted({lib for _, _, lib in program.imports() if lib}, key=str.lower)
        self.lists = [LOADER + at["lists"] + 2 * word * index for index in range(3)]
        for head in self.lists:
            self.words(head, head, head)
        self.modules[names[0].lower()] = base
        self.link(names[0], base)
        for name in names[1:]:
            self.module(name)
        line = " ".join(arguments).encode("utf-16-le") + b"\0\0"
        engine.write(PARAMETERS + 0x100, line)
        for field in (at["image_path"], at["command_line"]):
            self.counted(PARAMETERS + field, PARAMETERS + 0x100, len(line) - 2)
        shared = bytearray(0x1000)
        shared[0x26C:0x274] = MAJOR.to_bytes(4, "little") + MINOR.to_bytes(4, "little")
        shared[0x260:0x264] = BUILD.to_bytes(4, "little")
        engine.memory.write(SHARED, bytes(shared), force=True)
        engine.reg_write("GS_OFFSET" if word == 8 else "FS_OFFSET", TEB)
        # The C runtime's own cells: the argument count, the argument vector, the environment.
        places = self.strings(PARAMETERS + 0x800, arguments)
        self.words(PARAMETERS + 0x400, *places, 0)
        self.words(
            CELLS, len(arguments), PARAMETERS + 0x400, PARAMETERS + 0x400 + word * len(places)
        )
        # The entry is called like a function; when it returns, the process is over.
        sp = STACK_TOP - 0x2000
        self.words(sp, RETURNED)
        engine.reg_write(self.analysis.conventions.stack_pointer, sp)

    def thunk_name(self, address: int) -> str | None:
        """The library function `address` stands for: a gate, or a jump through an import's slot."""
        code = self.engine.read(address, 6)
        if code[:2] == b"\xff\x25" and self.word == 8:
            slot = address + 6 + int.from_bytes(code[2:], "little", signed=True)
            address = int.from_bytes(self.engine.read(slot, 8), "little")
        return self.import_names.get(address)

    def _fault(self, engine: Engine, fault: Fault) -> bool:
        """A load or store the map refuses is an access violation the program may catch."""
        if fault.access == EXECUTE:
            return False
        pc, sp = engine.cpu.pc, engine.reg_read("RSP") or 0
        wrote = 1 if fault.access == WRITE else 0
        goes = raise_exception(self, ACCESS_VIOLATION, pc, [wrote, fault.address], (pc, sp), True)
        if goes is not None:
            engine.cpu.pc = goes
        return goes is not None

    def _userop(self, engine: Engine, name: str, op: RawPcodeOp) -> Value:
        if name == "swi" and op.output is not None:
            self.vector = engine.cpu.value(op.inputs[1]) or 0
            return KERNEL
        return super()._userop(engine, name, op)

    def _interrupt(self, engine: Engine) -> int | None:
        if self.vector != 3 or self.word != 8:
            self.system_call()
            return None
        # A breakpoint instruction: an exception at it, to go on after it if a filter says so.
        after, sp = engine.after, engine.reg_read("RSP") or 0
        engine.calls.pop()
        return raise_exception(self, BREAKPOINT, after - 1, [0], (after, sp), True)

    def counted(self, at: int, buffer: int, size: int) -> None:
        """Write a counted string's header at `at`: its length, its room, where its text is."""
        self.engine.write(at, size.to_bytes(2, "little") + (size + 2).to_bytes(2, "little"))
        self.words(at + self.word, buffer)

    def link(self, name: str, base: int) -> None:
        """Add a module to the end of the loader's three lists."""
        engine, word, at = self.engine, self.word, self.at
        entry = ENTRIES + len(self.linked) * 0x100 if hasattr(self, "linked") else ENTRIES
        self.linked = [*getattr(self, "linked", []), entry]
        text = name.encode("utf-16-le") + b"\0\0"
        engine.write(entry + at["entry_size"], text)
        self.words(entry + at["base"], base, 0, 0x10_0000)
        self.counted(entry + at["full_name"], entry + at["entry_size"], len(text) - 2)
        self.counted(entry + at["base_name"], entry + at["entry_size"], len(text) - 2)
        for index, head in enumerate(self.lists):
            links = entry + 2 * word * index
            last = int.from_bytes(engine.read(head + word, word), "little")
            self.words(links, head, last)
            self.words(last, links)
            self.words(head + word, links)

    def module(self, name: str) -> int:
        """The base of the library called `name`, loading it (as a name and a base) if new."""
        key = name.lower().removesuffix(".dll")
        base = self.modules.get(key)
        if base is None:
            base = self.modules[key] = self.at["modules"] + len(self.modules) * 0x10_0000
            self.link(name if "." in name else name + ".dll", base)
        return base

    def popped(self, name: str, count: int | None) -> int:
        if self.word != 4 or self.import_libraries.get(name, "").lower().startswith(C_RUNTIME):
            return 0
        count = ARITY.get(name) if count is None else count
        if count is None:
            self.engine.stop(
                f"{name} takes its arguments off the stack and how many is not known here"
            )
            return 0
        return count * 4

    def service_arguments(self, name: str) -> list[Value]:
        """A native service's arguments: four in registers, the rest above the shadow space."""
        engine = self.engine
        count = NATIVE.get(name, 4)
        taken = [engine.reg_read(register) for register in ("R10", "RDX", "R8", "R9")[:count]]
        sp = engine.reg_read("RSP")
        for index in range(4, count):
            slot = None if sp is None else sp + 0x28 + 8 * (index - 4)
            taken.append(None if slot is None else int.from_bytes(engine.read(slot, 8), "little"))
        return taken

    def text(self, value: Value, wide: bool = False) -> str | None:
        return self.engine.wide_at(value) if wide else self.engine.text_at(value)

    def put(self, at: Value, value: int, size: int = 4) -> None:
        """Store a number where a function was asked to leave one, if it was told where."""
        if at:
            self.engine.write(at, value.to_bytes(size, "little"))

    def handle(self) -> int:
        self.handles += 4
        return self.handles


# How many arguments each native service takes.
NATIVE = {
    "NtClose": 1, "NtQueryInformationProcess": 5, "NtAllocateVirtualMemory": 6,
    "NtProtectVirtualMemory": 5, "NtTerminateProcess": 2, "NtWriteFile": 9, "NtReadFile": 9,
    "NtCreateFile": 11, "NtOpenProcess": 4, "NtWriteVirtualMemory": 5,
    "NtSetInformationThread": 4, "NtQuerySystemInformation": 4, "NtSetInformationProcess": 4,
    "NtQueryObject": 5, "NtYieldExecution": 0, "NtSetDebugFilterState": 3,
    "NtGetContextThread": 2, "NtSetContextThread": 2, "NtContinue": 2, "NtDelayExecution": 2,
    "NtQueryPerformanceCounter": 2, "NtQuerySystemTime": 1,
}  # fmt: skip


def native(name: str):
    """A function that is both a kernel service and an export of the system library."""

    def register(model):
        service(name, "Zw" + name[2:])(model)
        library(name, NATIVE[name])(model)
        library("Zw" + name[2:], NATIVE[name])(model)
        return model

    return register


def ask(os: Process, question: str) -> Value:
    return os.choose(question, *hide.ANSWERS[question])


def quiet(names: dict[str, int], answer: int = 0) -> None:
    for name, count in names.items():
        library(name, count)(lambda _os, _args, answer=answer: answer)


# Am I watched: each answered from `hide.py`, each asking an event.


@library("IsDebuggerPresent", 0)
def _debugger(os: Process, _args: list[Value]) -> Value:
    return ask(os, "is a debugger attached (IsDebuggerPresent)")


@library("CheckRemoteDebuggerPresent", 2)
def _remote_debugger(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.put(args[1], ask(os, "is a debugger attached (CheckRemoteDebuggerPresent)") or 0)
    return 1


@native("NtQueryInformationProcess")
def _query_process(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    _, kind, buffer, size, _ = args
    if kind == hide.DEBUG_PORT:
        os.put(buffer, ask(os, "the debug port (NtQueryInformationProcess)") or 0, size or os.word)
        return hide.SUCCESS
    if kind == hide.DEBUG_FLAGS:
        os.put(buffer, ask(os, "the debug flags (NtQueryInformationProcess)") or 0)
        return hide.SUCCESS
    if kind == hide.DEBUG_OBJECT:
        return ask(os, "is there a debug object (NtQueryInformationProcess)")
    return None


@native("NtSetInformationThread")
def _set_thread(os: Process, args: list[Value]) -> Value:
    if args[1] == hide.HIDE_THREAD:
        os.engine.emit(
            "environment check", "asked to hide a thread from a debugger; accepted", "T1622"
        )
    return hide.SUCCESS


@native("NtQuerySystemInformation")
def _query_system(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    if args[0] == hide.KERNEL_DEBUGGER:
        on = ask(os, "is a kernel debugger on (NtQuerySystemInformation)") or 0
        # Two bytes: debugger enabled, debugger not present.
        os.put(args[1], on | ((1 - on) << 8), 2)
        return hide.SUCCESS
    return None


@native("NtClose")
def _nt_close(os: Process, args: list[Value]) -> Value:
    if args[0] is not None and (args[0] > os.handles or args[0] % 4):
        # A debugger turns this into an exception; an ordinary machine gives an error code.
        return ask(os, "did closing a bad handle raise (NtClose)")
    return hide.SUCCESS


@native("NtSetDebugFilterState")
def _debug_filter(os: Process, _args: list[Value]) -> Value:
    return ask(os, "is the debug filter settable (NtSetDebugFilterState)")


@library("OutputDebugStringA", 1)
@library("OutputDebugStringW", 1)
def _debug_string(os: Process, _args: list[Value]) -> Value:
    return ask(os, "did the debug string reach a debugger (OutputDebugString)")


@library("FindWindowA", 2)
@library("FindWindowW", 2)
@library("FindWindowExA", 4)
@library("FindWindowExW", 4)
def _find_window(os: Process, _args: list[Value]) -> Value:
    return ask(os, "is there a window of an analysis tool (FindWindow)")


@native("NtGetContextThread")
def _get_context(os: Process, args: list[Value]) -> Value:
    # The debug registers read as zero: no hardware breakpoint is set on a model.
    if args[1]:
        os.engine.write(args[1] + (0x48 if os.word == 8 else 0x04), bytes(6 * os.word))
        os.engine.emit("environment check", "read its own debug registers; told none set", "T1622")
    return hide.SUCCESS


quiet({"BlockInput": 1, "NtYieldExecution": 0, "SwitchToThread": 0}, 1)

# Clocks advance with the step count, so the time between two readings is that of a fast machine.


@library("GetTickCount", 0)
@library("GetTickCount64", 0)
@library("timeGetTime", 0)
def _ticks(os: Process, _args: list[Value]) -> Value:
    return 600_000 + os.engine.cpu.steps // 1000


@library("QueryPerformanceCounter", 1)
@library("GetSystemTimeAsFileTime", 1)
def _counter(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.put(args[0], 133_480_000_000_000_000 + os.engine.cpu.steps * 10, 8)
    return 1


@library("QueryPerformanceFrequency", 1)
def _frequency(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.put(args[0], 10_000_000, 8)
    return 1


# Memory.


@library("VirtualAlloc", 4)
def _virtual_alloc(os: Process, args: list[Value]) -> Value:
    return os.allocate(args[1])


@library("VirtualAllocEx", 5)
def _virtual_alloc_ex(os: Process, args: list[Value]) -> Value:
    return os.allocate(args[2])


@library("HeapAlloc", 3)
@library("RtlAllocateHeap", 3)
def _heap_alloc(os: Process, args: list[Value]) -> Value:
    return os.allocate(args[2])


@library("LocalAlloc", 2)
@library("GlobalAlloc", 2)
def _local_alloc(os: Process, args: list[Value]) -> Value:
    return os.allocate(args[1])


@library("GetProcessHeap", 0)
def _process_heap(_os: Process, _args: list[Value]) -> Value:
    return HEAP


@native("NtAllocateVirtualMemory")
def _nt_allocate(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    _, base, _, size, _, _ = args
    wanted = None if not size else int.from_bytes(os.engine.read(size, os.word), "little")
    os.put(base, os.allocate(wanted), os.word)
    return hide.SUCCESS


quiet({"VirtualProtect": 4, "VirtualFree": 3, "HeapFree": 3, "LocalFree": 1, "GlobalFree": 1,
       "FlushInstructionCache": 3, "VirtualProtectEx": 5}, 1)  # fmt: skip
for _name in ("NtProtectVirtualMemory", "NtWriteFile", "NtReadFile", "NtDelayExecution",
              "NtSetInformationProcess", "NtSetContextThread"):  # fmt: skip
    native(_name)(lambda _os, _args: hide.SUCCESS)

# Modules and functions found by name.


@library("GetModuleHandleA", 1)
@library("GetModuleHandleW", 1)
@library("LoadLibraryA", 1)
@library("LoadLibraryW", 1)
@library("LoadLibraryExA", 3)
@library("LoadLibraryExW", 3)
def _module(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    if not args[0]:
        return int(os.analysis.program.meta("base", 0))
    name = os.text(args[0]) or os.text(args[0], wide=True)
    return None if name is None else os.module(name.rsplit("\\", 1)[-1])


@library("GetProcAddress", 2)
def _function(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    name = os.text(args[1])
    if name is None:
        return None  # asked for by number, which only the real library can answer
    os.engine.emit("resolved", f"the address of {name}, asked for by name", "T1106")
    return os.gate_for(name)


# Files, the registry, processes, the network: a handle or "not there", and a line in the record.


@library("CreateFileA", 7)
@library("CreateFileW", 7)
@library("CreateMutexA", 3)
@library("CreateMutexW", 3)
@library("CreateEventA", 4)
@library("CreateEventW", 4)
@library("OpenProcess", 3)
@library("CreateToolhelp32Snapshot", 2)
@library("InternetOpenA", 5)
@library("InternetOpenW", 5)
@library("InternetConnectA", 8)
@library("InternetConnectW", 8)
@library("InternetOpenUrlA", 6)
@library("InternetOpenUrlW", 6)
@library("HttpOpenRequestA", 8)
@library("HttpOpenRequestW", 8)
@library("socket", 3)
@library("GetStdHandle", 1)
def _handle(os: Process, _args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    return os.handle()


@library("RegOpenKeyExA", 5)
@library("RegOpenKeyExW", 5)
@library("RegQueryValueExA", 6)
@library("RegQueryValueExW", 6)
def _registry(_os: Process, _args: list[Value]) -> Value:
    return ERROR_FILE_NOT_FOUND  # an empty registry: nothing asked for is there


@library("GetLastError", 0)
def _last_error(os: Process, _args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    return os.last_error


@library("SetLastError", 1)
def _set_last_error(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.last_error = args[0] or 0
    return 0


@library("GetCurrentProcessId", 0)
def _process_id(_os: Process, _args: list[Value]) -> Value:
    return 1000


@library("GetCurrentThreadId", 0)
def _thread_id(_os: Process, _args: list[Value]) -> Value:
    return 1004


@library("GetCurrentProcess", 0)
def _current_process(os: Process, _args: list[Value]) -> Value:
    return (1 << (8 * os.word)) - 1


@library("GetCommandLineA", 0)
def _command_line(os: Process, _args: list[Value]) -> Value:
    return PARAMETERS + 0x800


@library("GetCommandLineW", 0)
def _command_line_wide(_os: Process, _args: list[Value]) -> Value:
    return PARAMETERS + 0x100


@library("lstrlenA", 1)
def _length(os: Process, args: list[Value]) -> Value:
    text = os.engine.text_at(args[0])
    return None if text is None else len(text)


@library("lstrlenW", 1)
def _wide_length(os: Process, args: list[Value]) -> Value:
    text = os.engine.wide_at(args[0])
    return None if text is None else len(text)


@library("RaiseException", 4)
def _raise(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    engine = os.engine
    code, _, count, given = args
    sp = engine.reg_read("RSP") or 0
    back = int.from_bytes(engine.read(sp, os.word), "little")
    words = engine.read(given, 8 * min(count or 0, 15)) if given else b""
    parameters = [int.from_bytes(words[i : i + 8], "little") for i in range(0, len(words), 8)]
    os.goes = raise_exception(os, code or 0, back - 1, parameters, (back, sp + os.word), False)
    return None


@library("ExitProcess", 1)
@library("TerminateProcess", 2)
@native("NtTerminateProcess")
def _exit_process(os: Process, args: list[Value]) -> Value:
    os.engine.stop(f"the program exited with {os.show(args[-1])}")
    return 0


quiet({
    "SetUnhandledExceptionFilter": 1, "InitializeCriticalSection": 1, "EnterCriticalSection": 1,
    "LeaveCriticalSection": 1, "DeleteCriticalSection": 1, "Sleep": 1, "SetErrorMode": 1,
    "WSACleanup": 0, "WSAStartup": 2, "RegCloseKey": 1, "FreeLibrary": 1,
})  # fmt: skip
quiet({
    "CloseHandle": 1, "WriteFile": 5, "InitializeCriticalSectionAndSpinCount": 2,
    "closesocket": 1, "InternetCloseHandle": 1, "FindClose": 1, "TlsSetValue": 2,
    "IsProcessorFeaturePresent": 1,
}, 1)  # fmt: skip
# Nothing is there to read, nobody answers, nothing is found.
quiet({"ReadFile": 5, "InternetReadFile": 4, "recv": 4, "Process32First": 2, "Process32Next": 2,
       "Process32FirstW": 2, "Process32NextW": 2, "GetEnvironmentVariableA": 3,
       "GetEnvironmentVariableW": 3, "gethostbyname": 1}, 0)  # fmt: skip
quiet({"connect": 3, "send": 4, "GetFileAttributesA": 1, "GetFileAttributesW": 1},
      0xFFFFFFFF)  # fmt: skip

# The C runtime's start-up.


def cell(name: str, index: int) -> None:
    library(name, 0)(lambda os, _args: CELLS + index * os.word)


for _index, _name in enumerate(
    ("__p___argc", "__p___argv", "__p__environ", "__p__commode", "__p__fmode")
):
    cell(_name, _index)

quiet({
    "_crt_atexit": 1, "setvbuf": 4, "_configure_narrow_argv": 1, "_set_app_type": 1,
    "_initialize_narrow_environment": 0, "_set_new_mode": 1, "_configthreadlocale": 1,
    "__setusermatherr": 1, "_set_invalid_parameter_handler": 1, "signal": 2, "_cexit": 0,
    "fflush": 1, "TlsGetValue": 1, "__set_app_type": 1, "_controlfp": 2, "_onexit": 1,
    "__dllonexit": 3, "_lock": 1, "_unlock": 1,
})  # fmt: skip


@library("__acrt_iob_func", 1)
def _stream(_os: Process, args: list[Value]) -> Value:
    return None if args[0] is None else CELLS + 0x80 + 8 * args[0]


@library("_initterm", 2)
@library("_initterm_e", 2)
def _initterm(os: Process, args: list[Value]) -> Value:
    """Call each function of a table of start-up functions, as the C runtime does."""
    first, last = args
    if first is None or last is None or not first <= last < first + 0x4000:
        return None
    table = os.engine.read(first, last - first)
    entries = [
        int.from_bytes(table[i : i + os.word], "little") for i in range(0, len(table), os.word)
    ]
    os.call_each([entry for entry in entries if entry])
    return 0


assert set(ARITY).isdisjoint(()) and LIBRARY  # the tables are filled when this module is read
