"""The functions of kernel32 that no other file here is about: thread-local slots, the
standard handles and the console, the last error, and the handlers of exceptions."""

from __future__ import annotations

from ouroboros.emulation.os.process import Process, library
from ouroboros.emulation.os.windows.declare import (
    INVALID_HANDLE,
    INVALID_PARAMETER,
    NO_MORE_ITEMS,
    fail,
    number,
    quiet,
    windows,
)
from ouroboros.emulation.os.windows.exceptions import raise_exception
from ouroboros.emulation.os.windows.model import (
    TEB,
    Windows,
)
from ouroboros.emulation.vm import Value

# The thread block's own thread-local slots, by word size, and how many there are.
TLS_SLOTS, SLOTS = {8: 0x1480, 4: 0xE10}, 64
# Free room in the thread block's page for the count of slots handed out and for the
# fiber-local values, so a snapshot of memory holds them.
TLS_COUNT, FLS_COUNT, FLS_VALUES = TEB + 0x1F00, TEB + 0x1F08, TEB + 0x1A00
# The numbers a program names the standard streams by, and the handles they are.
STANDARD = {0xFFFFFFF6: 4, 0xFFFFFFF5: 8, 0xFFFFFFF4: 12}
COOKIE = 0x5A5A5A5A


# Thread-local and fiber-local slots.


def _slot(os: Windows, count_at: int, values: int) -> Value:
    count = number(os, count_at)
    if count >= SLOTS:
        return fail(os, NO_MORE_ITEMS, 0xFFFFFFFF)
    os.words(count_at, count + 1)
    os.words(values + count * os.word, 0)
    return count


def _get(os: Windows, values: int, index: Value) -> Value:
    if index is None or index >= SLOTS:
        return fail(os, INVALID_PARAMETER)
    os.last_error = 0  # so a stored zero can be told from a failure
    return number(os, values + index * os.word)


def _set(os: Windows, values: int, args: list[Value]) -> Value:
    index, value = args
    if index is None or index >= SLOTS:
        return fail(os, INVALID_PARAMETER)
    if value is None:
        return None
    os.words(values + index * os.word, value)
    return 1


windows("TlsAlloc", 0)(lambda os, _: _slot(os, TLS_COUNT, TEB + TLS_SLOTS[os.word]))
windows("TlsGetValue", 1)(lambda os, args: _get(os, os.teb + TLS_SLOTS[os.word], args[0]))
windows("TlsSetValue", 2)(lambda os, args: _set(os, os.teb + TLS_SLOTS[os.word], args))
windows("FlsAlloc", 1)(lambda os, _: _slot(os, FLS_COUNT, FLS_VALUES))
windows("FlsGetValue", 1)(lambda os, args: _get(os, FLS_VALUES, args[0]))
windows("FlsSetValue", 2)(lambda os, args: _set(os, FLS_VALUES, args))
# ponytail: a freed slot is not handed out again; 64 allocations in one run is the ceiling.
windows("TlsFree", 1)(lambda _os, _: 1)
windows("FlsFree", 1)(lambda _os, _: 1)


@windows("EncodePointer", 1)
@windows("DecodePointer", 1)
@windows("RtlEncodePointer", 1)
@windows("RtlDecodePointer", 1)
def _encode(_os: Windows, args: list[Value]) -> Value:
    """A pointer is kept exclusive-ored with a cookie, so encoding twice gives it back."""
    return None if args[0] is None else args[0] ^ COOKIE


# Handles and the console.


def _standard(handle: Value) -> int | None:
    """Which standard stream `handle` is (4, 8 or 12), by the number it is named by or itself."""
    handle = STANDARD.get((handle or 0) & 0xFFFFFFFF, handle)
    return handle if handle in STANDARD.values() else None


@windows("GetStdHandle", 1)
def _std_handle(os: Windows, args: list[Value]) -> Value:
    return _standard(args[0]) or fail(os, INVALID_HANDLE, (1 << 8 * os.word) - 1)


@windows("GetFileType", 1)
def _file_type(os: Windows, args: list[Value]) -> Value:
    handle = args[0] or 0
    if _standard(handle):
        return 2  # a character device
    if handle in os.store.opened:
        return 1  # a file on a disk
    return fail(os, INVALID_HANDLE)


@windows("GetConsoleMode", 2)
def _console_mode(os: Windows, args: list[Value]) -> Value:
    stream = _standard(args[0])
    if stream is None:
        return fail(os, INVALID_HANDLE)
    os.put(args[1], 7 if stream == 4 else 3)
    return 1


@windows("WriteConsoleA", 5)
@windows("WriteConsoleW", 5)
def _write(os: Windows, args: list[Value]) -> Value:
    os.put(args[3], args[2] or 0)  # everything asked for was written
    return 1


@windows("GetStartupInfoA", 1)
@windows("GetStartupInfoW", 1)
def _startup(os: Windows, args: list[Value]) -> Value:
    size = 0x68 if os.word == 8 else 0x44
    if args[0]:
        os.engine.write(args[0], size.to_bytes(4, "little") + bytes(size - 4))
    return 0


windows("InitializeCriticalSectionEx", 3)(lambda _os, _: 1)


quiet({"CoInitialize": 1, "CoInitializeEx": 2, "CoUninitialize": 0})
quiet({"SetStdHandle": 2, "HeapValidate": 3}, 1)


@windows("RtlUniform", 1)
@windows("RtlRandom", 1)
@windows("RtlRandomEx", 1)
def _uniform(os: Windows, args: list[Value]) -> Value:
    """The next number of the seed's sequence, below 0x7fffffff, left in the seed too.
    `RtlUniform` is exactly this (Wine's dlls/ntdll/rtl.c)."""
    # ponytail: RtlRandom and RtlRandomEx also shuffle through a table inside Windows, so
    # their numbers differ from a real machine's; add the table if a program checks them.
    if not args[0]:
        return None
    seed = int.from_bytes(os.engine.read(args[0], 4), "little")
    os.put(args[0], result := (seed * 0x7FFFFFED + 0x7FFFFFC3) % 0x7FFFFFFF)
    return result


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
def _handle(os: Process, _args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    return os.handle()


@library("GetLastError", 0)
def _last_error(os: Process, _args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    return os.last_error


@library("SetLastError", 1)
def _set_last_error(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    os.last_error = args[0] or 0
    return 0


@library("AddVectoredExceptionHandler", 2)
def _add_vectored(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    first, handler = args
    if not handler:
        return 0
    os.vectored.insert(0 if first else len(os.vectored), handler)
    return handler  # the handle to take it away again by


@library("RemoveVectoredExceptionHandler", 1)
def _remove_vectored(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    if args[0] not in os.vectored:
        return 0
    os.vectored.remove(args[0])
    return 1


@library("SetUnhandledExceptionFilter", 1)
def _set_unhandled(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    before, os.unhandled = os.unhandled, args[0] or 0
    return before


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


quiet({
    "InitializeCriticalSection": 1, "DeleteCriticalSection": 1, "SetErrorMode": 1,
    "WSACleanup": 0, "WSAStartup": 2, "RegCloseKey": 1, "FreeLibrary": 1,
})  # fmt: skip
quiet({
    "CloseHandle": 1, "InitializeCriticalSectionAndSpinCount": 2,
    "InternetCloseHandle": 1, "FindClose": 1, "SetFileTime": 4,
    "IsProcessorFeaturePresent": 1,
}, 1)  # fmt: skip
# Nothing is there to read, nobody answers, nothing is found.
quiet({"closesocket": 1}, 0)
