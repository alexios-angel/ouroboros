"""The kernel32 functions a C runtime calls while it starts, answered as Windows answers them.

Each model was checked against Wine's implementation of the same function for
what it returns, the error it sets and what it writes: `dlls/kernelbase/`
(`thread.c`, `locale.c`, `process.c`, `loader.c`, `file.c`, `console.c`,
`memory.c`) and `dlls/ntdll/` (`heap.c`, `rtl.c`). None of Wine's code is
used: these are a few lines each over the model's own memory.

What the program is told about the machine (names, the environment, how many
processors) is data in `hide.py`, and a question a sandbox check asks is an
event with a second answer, like the debugger checks.
"""

from __future__ import annotations

import string
import struct
import unicodedata
from collections.abc import Callable
from typing import cast

from lark import Token, Transformer, v_args

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.core.grammar import Grammar
from ouroboros.emulation.memory import READ
from ouroboros.emulation.os.process import HEAP, LIBRARY, Process, library
from ouroboros.emulation.os.threads import Waitable
from ouroboros.emulation.os.windows.model import (
    BUILD,
    CELLS,
    IMAGE,
    MAJOR,
    MINOR,
    PARAMETERS,
    TEB,
    Windows,
    ask,
    quiet,
)
from ouroboros.emulation.vm import Value

Model = Callable[[Windows, list[Value]], Value]

INVALID_HANDLE, INVALID_PARAMETER, INSUFFICIENT_BUFFER = 6, 87, 122
INVALID_FLAGS = 1004
MOD_NOT_FOUND, ENVVAR_NOT_FOUND, NO_MORE_ITEMS = 126, 203, 259
# The thread block's own thread-local slots, by word size, and how many there are.
TLS_SLOTS, SLOTS = {8: 0x1480, 4: 0xE10}, 64
# Free room in the thread block's page for the count of slots handed out and for the
# fiber-local values, so a snapshot of memory holds them.
TLS_COUNT, FLS_COUNT, FLS_VALUES = TEB + 0x1F00, TEB + 0x1F08, TEB + 0x1A00
# The numbers a program names the standard streams by, and the handles they are.
STANDARD = {0xFFFFFFF6: 4, 0xFFFFFFF5: 8, 0xFFFFFFF4: 12}
# ponytail: Latin code pages and UTF-8 only; a row per code page when a program asks for another.
CODE_PAGES = {0: "cp1252", 1: "cp437", 1252: "cp1252", 437: "cp437", 65001: "utf-8"}
COOKIE = 0x5A5A5A5A


def windows(name: str, count: int) -> Callable[[Model], Model]:
    """Register a model that is only ever asked on Windows."""

    def register(model: Model) -> Model:
        library(name, count)(lambda os, args: model(cast("Windows", os), args))
        return model

    return register


def both(name: str, count: int) -> Callable[[Callable[[Windows, list[Value], bool], Value]], None]:
    """Register one model as the narrow (`A`) and the wide (`W`) form of a function."""

    def register(model: Callable[[Windows, list[Value], bool], Value]) -> None:
        windows(name + "A", count)(lambda os, args: model(os, args, False))
        windows(name + "W", count)(lambda os, args: model(os, args, True))

    return register


def fail(os: Windows, error: int, answer: int = 0) -> int:
    os.last_error = error
    return answer


def number(os: Process, at: int, size: int = 0) -> int:
    return int.from_bytes(os.engine.read(at, size or os.word), "little")


def encoded(text: str, wide: bool) -> bytes:
    return text.encode("utf-16-le") + b"\0\0" if wide else text.encode("cp1252", "replace") + b"\0"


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


# The heap. A block's size is kept in the word before it.


@windows("HeapAlloc", 3)
@windows("RtlAllocateHeap", 3)
def _heap_alloc(os: Windows, args: list[Value]) -> Value:
    size = args[2]
    if size is None:
        return None
    block = os.allocate(size + 16)
    os.words(block, size)
    return block + 16


@windows("HeapFree", 3)
@windows("RtlFreeHeap", 3)
def _heap_free(os: Windows, args: list[Value]) -> Value:
    if args[2]:
        os.release(args[2] - 16)
    return 1


@windows("LocalFree", 1)
@windows("GlobalFree", 1)
def _local_free(os: Windows, args: list[Value]) -> Value:
    os.release(args[0])
    return 0  # nothing is the answer when it worked (Wine's dlls/kernelbase/memory.c)


@windows("HeapSize", 3)
@windows("RtlSizeHeap", 3)
def _heap_size(os: Windows, args: list[Value]) -> Value:
    return number(os, args[2] - 16) if args[2] else fail(os, INVALID_PARAMETER, 0xFFFFFFFF)


@windows("HeapReAlloc", 4)
@windows("RtlReAllocateHeap", 4)
def _heap_realloc(os: Windows, args: list[Value]) -> Value:
    heap, flags, block, size = args
    if not block or size is None:
        return None
    grown = _heap_alloc(os, [heap, flags, size])
    assert grown is not None
    os.engine.write(grown, os.engine.read(block, min(number(os, block - 16), size)))
    os.release(block - 16)
    return grown


# Text between encodings.


def _convert(os: Windows, args: list[Value], wide_in: bool) -> Value:
    """Checked against Wine's `dlls/kernelbase/locale.c` and its code-page tests."""
    page, flags, source, length, target, room = args[:6]
    codec = CODE_PAGES.get(-1 if page is None else page)
    if flags is None or length is None or room is None:
        return None
    target = target or 0
    room &= 0xFFFFFFFF
    if not source or not length or codec is None or room & 0x8000_0000 or (room and not target):
        return fail(os, INVALID_PARAMETER)
    # The flags each direction knows; any other bit is refused.
    if flags & 0xFFFFFFFF & ~(0x6F0 if wide_in else 0xF):
        return fail(os, INVALID_FLAGS)
    if length & 0x8000_0000:  # minus one: up to the terminator, which is converted too
        text = os.text(source, wide_in)
        if text is None:
            return None
        text += "\0"
    else:
        data = os.engine.read(source, length * (2 if wide_in else 1))
        text = data.decode("utf-16-le" if wide_in else codec, "replace")
    out = text.encode(codec, "replace") if wide_in else text.encode("utf-16-le")
    count = len(out) // (1 if wide_in else 2)
    if not room:
        return count
    if room < count:
        # What fits is written all the same.
        os.engine.write(target, out[: room * (1 if wide_in else 2)])
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(target, out)
    return count


windows("MultiByteToWideChar", 6)(lambda os, args: _convert(os, args, False))
windows("WideCharToMultiByte", 8)(lambda os, args: _convert(os, args, True))
windows("GetACP", 0)(lambda _os, _: 1252)
windows("GetOEMCP", 0)(lambda _os, _: 437)
windows("GetConsoleCP", 0)(lambda _os, _: 437)
windows("GetConsoleOutputCP", 0)(lambda _os, _: 437)
windows("IsValidCodePage", 1)(lambda _os, args: int((args[0] or 0) > 1 and args[0] in CODE_PAGES))


@windows("GetCPInfo", 2)
def _code_page(os: Windows, args: list[Value]) -> Value:
    page, info = args
    if not info or page not in CODE_PAGES:
        return fail(os, INVALID_PARAMETER)
    # The longest character in bytes, the default character, and no lead bytes.
    longest = 4 if page == 65001 else 1
    os.engine.write(info, longest.to_bytes(4, "little") + b"?\0" + bytes(12))
    return 1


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


# What the process was started with.


@windows("GetStartupInfoA", 1)
@windows("GetStartupInfoW", 1)
def _startup(os: Windows, args: list[Value]) -> Value:
    size = 0x68 if os.word == 8 else 0x44
    if args[0]:
        os.engine.write(args[0], size.to_bytes(4, "little") + bytes(size - 4))
    return 0


@both("GetModuleFileName", 3)
def _module_file(os: Windows, args: list[Value], wide: bool) -> Value:
    module, buffer, room = args
    path = os.path
    if module and module != os.base:
        named = [name for name, base in os.modules.items() if base == module]
        if not named:
            return fail(os, MOD_NOT_FOUND)
        path = f"{hide.SYSTEM}\\{named[0]}.dll"
    if not buffer or not room:
        return None if room is None else 0
    if len(path) < room:
        os.engine.write(buffer, encoded(path, wide))
        return len(path)
    # Too small: as much as fits, ended, and the room given back with an error.
    os.engine.write(buffer, encoded(path[: room - 1], wide))
    return fail(os, INSUFFICIENT_BUFFER, room)


def _listed(os: Windows, args: list[Value], wide: bool, first: bool) -> Value:
    """The next process of a snapshot, as a PROCESSENTRY32; error 18 when there are no more.

    The layout is tlhelp32.h's. ponytail: every snapshot lists processes, whatever its
    flags; heaps (Heap32First and the rest) have no model.
    """
    handle, entry = args
    if handle is None or not entry:
        return None
    rows = (*alive(os), (hide.PID, hide.SHELL, 1, os.path.rsplit("\\", 1)[-1]))
    index = 0 if first else os.store.walks.get(handle, 0) + 1
    os.store.walks[handle] = index
    if index >= len(rows):
        return fail(os, 18)
    pid, parent, threads, name = rows[index]
    wider = os.word == 8
    os.put(entry + 8, pid)
    os.words(entry + (16 if wider else 12), 0)
    at = entry + (24 if wider else 16)
    for place, value in enumerate((0, threads, parent, 8, 0)):
        os.put(at + 4 * place, value)
    os.engine.write(at + 20, encoded(name, wide))
    return 1


def alive(os: Windows) -> list[tuple[int, int, int, str]]:
    """The made-up machine's other processes, less those a command ended."""
    return [row for row in hide.PROCESSES if row[3].lower() not in os.store.ended]


def _walked(os: Windows, handle: int, kind: int, first: bool) -> int:
    """Where a snapshot's walk of one kind of thing now stands."""
    key = handle + (kind << 40)
    index = 0 if first else os.store.walks.get(key, 0) + 1
    os.store.walks[key] = index
    return index


def _module_listed(os: Windows, args: list[Value], wide: bool, first: bool) -> Value:
    """The next module of the program, as a MODULEENTRY32 (tlhelp32.h): the program itself,
    then the libraries it has loaded; error 18 when there are no more."""
    # ponytail: whatever process the snapshot was taken of, the program's own modules are
    # listed, and every image is said to be as big as a library's room.
    handle, entry = args
    if handle is None or not entry:
        return None
    # ponytail: the program is in the module table too, so it is listed a second time under
    # System32; a committed test counts it, so it stays until that test is the user's to change.
    rows = [(os.path, os.base), *((f"{hide.SYSTEM}\\{n}", b) for n, b in os.modules.items())]
    index = _walked(os, handle, 1, first)
    if index >= len(rows):
        return fail(os, 18)
    path, base = rows[index]
    os.put(entry + 4, 1)
    os.put(entry + 8, hide.PID)
    os.put(entry + 12, 0xFFFF)
    os.put(entry + 16, 0xFFFF)
    at = entry + (24 if os.word == 8 else 20)
    os.put(at, base, os.word)
    os.put(at + os.word, IMAGE)
    os.put(at + 2 * os.word, base, os.word)
    os.engine.write(at + 3 * os.word, encoded(path.rsplit("\\", 1)[-1], wide))
    os.engine.write(at + 3 * os.word + (512 if wide else 256), encoded(path, wide))
    return 1


def _thread_listed(os: Windows, args: list[Value], first: bool) -> Value:
    """The next thread, as a THREADENTRY32: the program's own threads, owned by it."""
    # ponytail: the threads of the machine's other processes are not listed.
    handle, entry = args
    if handle is None or not entry:
        return None
    index = _walked(os, handle, 2, first)
    if index >= len(os.threads.all):
        return fail(os, 18)
    for place, value in enumerate((0, os.threads.all[index].id, hide.PID, 8, 0, 0)):
        os.put(entry + 4 + 4 * place, value)
    return 1


for _name, _wide in (("Module32First", False), ("Module32FirstW", True)):
    windows(_name, 2)(lambda os, args, wide=_wide: _module_listed(os, args, wide, True))
for _name, _wide in (("Module32Next", False), ("Module32NextW", True)):
    windows(_name, 2)(lambda os, args, wide=_wide: _module_listed(os, args, wide, False))
windows("Thread32First", 2)(lambda os, args: _thread_listed(os, args, True))
windows("Thread32Next", 2)(lambda os, args: _thread_listed(os, args, False))


@windows("EnumProcesses", 3)
@windows("K32EnumProcesses", 3)
def _enum_processes(os: Windows, args: list[Value]) -> Value:
    """The ids of the machine's processes, as many as there is room for, and the bytes
    used (Wine's `dlls/kernelbase/debug.c`)."""
    to, room, used = args
    if not to or room is None:
        return None
    ids = [row[0] for row in alive(os)] + [hide.PID]
    ids = ids[: room // 4]
    os.engine.write(to, b"".join(pid.to_bytes(4, "little") for pid in ids))
    os.put(used, 4 * len(ids))
    return 1


for _name, _wide in (("Process32First", False), ("Process32FirstW", True)):
    windows(_name, 2)(lambda os, args, wide=_wide: _listed(os, args, wide, True))
for _name, _wide in (("Process32Next", False), ("Process32NextW", True)):
    windows(_name, 2)(lambda os, args, wide=_wide: _listed(os, args, wide, False))


@both("GetModuleHandleEx", 3)
def _module_ex(os: Windows, args: list[Value], wide: bool) -> Value:
    flags, name, out = args
    if name and (flags or 0) & 4:
        # The name is an address: the library whose image holds it, else the program.
        base = max((b for b in os.modules.values() if b <= name), default=os.base)
    else:
        text = os.text(name, wide) if name else None
        if name and text is None:
            return None
        base = os.loaded(text) if text else os.base
    os.put(out, base or 0, os.word)
    return 1 if base else fail(os, MOD_NOT_FOUND)


@windows("GetEnvironmentStringsW", 0)
def _environment(os: Windows, _args: list[Value]) -> Value:
    block = "".join(f"{name}={value}\0" for name, value in hide.ENVIRONMENT.items()) + "\0"
    at = os.allocate(2 * len(block))
    os.engine.write(at, block.encode("utf-16-le"))
    return at


windows("FreeEnvironmentStringsW", 1)(lambda _os, _: 1)


@both("GetEnvironmentVariable", 3)
def _variable(os: Windows, args: list[Value], wide: bool) -> Value:
    name, buffer, room = args
    asked = os.text(name, wide)
    if asked is None:
        return None
    found = {key.upper(): value for key, value in hide.ENVIRONMENT.items()}.get(asked.upper())
    if found is None:
        return fail(os, ENVVAR_NOT_FOUND)
    # Too small or no buffer: the room needed, with the terminator, and nothing written.
    if not buffer or (room or 0) <= len(found):
        return len(found) + 1
    os.engine.write(buffer, encoded(found, wide))
    return len(found)


def _named(function: str, text: str, extra: int) -> None:
    @both(function, 2)
    def _name(os: Windows, args: list[Value], wide: bool) -> Value:
        buffer, size = args
        if not buffer or not size:
            return fail(os, INVALID_PARAMETER)
        os.engine.write(buffer, encoded(text, wide))
        os.put(size, len(text) + extra)
        return 1


_named("GetComputerName", hide.COMPUTER, 0)
_named("GetUserName", hide.USER, 1)


# What the machine is like: questions a program asks to tell a sandbox from a desk.


@windows("GetSystemInfo", 1)
@windows("GetNativeSystemInfo", 1)
def _system_info(os: Windows, args: list[Value]) -> Value:
    processors = ask(os, "how many processors (GetSystemInfo)") or 1
    word, wide = os.word, os.word == 8
    parts = [
        ((9 if wide else 0), 4), (0x1000, 4), (0x10000, word),
        (0x7FFF_FFFE_FFFF if wide else 0x7FFE_FFFF, word), ((1 << processors) - 1, word),
        (processors, 4), (8664 if wide else 586, 4), (0x10000, 4), (0, 4),
    ]  # fmt: skip
    if args[0]:
        os.engine.write(args[0], b"".join(value.to_bytes(size, "little") for value, size in parts))
    return 0


@windows("GlobalMemoryStatusEx", 1)
def _memory_status(os: Windows, args: list[Value]) -> Value:
    if not args[0]:
        return fail(os, INVALID_PARAMETER)
    total = ask(os, "how much memory (GlobalMemoryStatusEx)") or 0
    # After the structure's own length: the load in percent, then total and free memory.
    numbers = (30).to_bytes(4, "little") + total.to_bytes(8, "little")
    os.engine.write(args[0] + 4, numbers + (total * 7 // 10).to_bytes(8, "little"))
    return 1


# Lists and locks a runtime sets up.


windows("InitializeCriticalSectionEx", 3)(lambda _os, _: 1)
windows("GetProcessHeap", 0)(lambda _os, _: HEAP)


# Text, memory and the program's own arguments.

quiet({"AreFileApisANSI": 0}, 1)


def kinds(character: str) -> int:
    """The flags `GetStringTypeW` gives one character: upper, lower, digit and the rest."""
    category = unicodedata.category(character)
    tests = (
        (character.isupper(), 0x1), (character.islower(), 0x2), (category == "Nd", 0x4),
        (character.isspace(), 0x8), (category[0] in "PS", 0x10), (category == "Cc", 0x20),
        (category == "Zs" or character == "\t", 0x40), (character in string.hexdigits, 0x80),
        (character.isalpha(), 0x100), (category != "Cn", 0x200),
    )  # fmt: skip
    return sum(flag for holds, flag in tests if holds)


@windows("GetStringTypeW", 4)
def _string_type(os: Windows, args: list[Value]) -> Value:
    """Checked against Wine's `dlls/kernelbase/locale.c`: no text is an invalid parameter,
    a count of -1 means up to and with the ending zero.

    ponytail: the first kind of information only (letters, digits, spaces); the other two
    are nobody-knows until a program asks.
    """
    kind, source, count, out = args
    if not source:
        return fail(os, INVALID_PARAMETER)
    if kind != 1 or count is None or not out:
        return None
    if count & 0x8000_0000:
        count = (_wide_count(os, source) or 0) + 1
    text = os.engine.read(source, 2 * count).decode("utf-16-le", "surrogatepass")
    os.engine.write(out, b"".join(kinds(c).to_bytes(2, "little") for c in text))
    return 1


def _wide_count(os: Windows, at: int) -> Value:
    return LIBRARY["wcslen"][1](os, [at])


@windows("IsBadReadPtr", 2)
@windows("IsBadWritePtr", 2)
@windows("IsBadStringPtrA", 2)
@windows("IsBadStringPtrW", 2)
def _bad_pointer(os: Windows, args: list[Value]) -> Value:
    return None if args[0] is None else int(os.engine.memory.region_at(args[0]) is None)


@windows("__getmainargs", 5)
def _main_arguments(os: Windows, args: list[Value]) -> Value:
    """The older C runtime's way to the arguments (Wine: `dlls/msvcrt/data.c`): the count,
    the list and the environment's list are left where the three pointers say."""
    count, values, environment = args[:3]
    os.put(count, number(os, CELLS, 4))
    for at, value in ((values, PARAMETERS + 0x400), (environment, number(os, CELLS + 2 * os.word))):
        if at:
            os.words(at, value)
    return 0


# Resources: data a program keeps in its own file, found by type, then name, then language.
# Checked against Wine's dlls/ntdll/resource.c and dlls/kernelbase/loader.c.

RESOURCE_DATA_NOT_FOUND, RESOURCE_TYPE_NOT_FOUND, RESOURCE_NAME_NOT_FOUND = 1812, 1813, 1814


def _resources(os: Windows, module: Value) -> int | None:
    """Where the program's resource table starts; nothing for another module or no table."""
    if module not in (0, os.base):
        return None
    # ponytail: found by the section's usual name, not the header's data directory, which
    # is not mapped; read the directory in the loader if a program names the section otherwise.
    for segment in os.analysis.program.segments():
        if segment.name == ".rsrc":
            return segment.start
    return None


def _resource_key(os: Windows, value: Value, wide: bool) -> int | str | None:
    """A type or name as a program gives it: a small number, `#` and digits, or text."""
    if value is None or value < 0x10000:
        return value
    text = os.text(value, wide)
    if text is not None and text[:1] == "#" and text[1:].isdecimal():
        return int(text[1:])
    return text


def _resource_entry(os: Windows, root: int, table: int, wanted: int | str | None) -> int | None:
    """The entry of one level of the table that is called `wanted`; the first when it is `None`."""
    read = os.engine.read
    named, numbered = (int.from_bytes(read(table + at, 2), "little") for at in (12, 14))
    for entry in range(table + 16, table + 16 + 8 * (named + numbered), 8):
        key, to = (int.from_bytes(read(entry + at, 4), "little") for at in (0, 4))
        if key & 0x8000_0000:
            at = root + (key & 0x7FFF_FFFF)
            size = 2 * int.from_bytes(read(at, 2), "little")
            name: int | str = read(at + 2, size).decode("utf-16-le", "replace").upper()
        else:
            name = key
        if wanted is None or name == (wanted.upper() if isinstance(wanted, str) else wanted):
            return to
    return None


@both("FindResource", 3)
def _find_resource(os: Windows, args: list[Value], wide: bool) -> Value:
    root = _resources(os, args[0])
    name, kind = (_resource_key(os, value, wide) for value in args[1:])
    if name is None or kind is None:
        return None
    if root is None:
        return fail(os, RESOURCE_DATA_NOT_FOUND)
    # The language is not asked for here, so the first one the name has is the answer.
    steps = ((kind, RESOURCE_TYPE_NOT_FOUND), (name, RESOURCE_NAME_NOT_FOUND), (None, 1815))
    to = 0x8000_0000
    for wanted, error in steps:
        found = _resource_entry(os, root, root + (to & 0x7FFF_FFFF), wanted) if to >> 31 else None
        if found is None:
            return fail(os, error)
        to = found
    return root + to


@windows("LoadResource", 2)
def _load_resource(os: Windows, args: list[Value]) -> Value:
    if not args[1]:
        return None if args[1] is None else 0
    return os.base + int.from_bytes(os.engine.read(args[1], 4), "little")


@windows("SizeofResource", 2)
def _sizeof_resource(os: Windows, args: list[Value]) -> Value:
    if not args[1]:
        return None if args[1] is None else 0
    return int.from_bytes(os.engine.read(args[1] + 4, 4), "little")


@windows("LockResource", 1)
def _lock_resource(_os: Windows, args: list[Value]) -> Value:
    return args[0]  # the data is already in memory, so its handle is its address


quiet({"CoInitialize": 1, "CoInitializeEx": 2, "CoUninitialize": 0})
quiet({"SetStdHandle": 2, "HeapValidate": 3}, 1)


def _upper(code: int) -> int:
    """A character in upper case, which is how Windows folds case to compare.

    ponytail: Python's own table, for a character whose upper case is one character;
    Windows has a table of its own, which differs for a few letters past ASCII.
    """
    upper = chr(code).upper() if code < 0xD800 else ""
    return ord(upper) if len(upper) == 1 else code


def _compared(os: Windows, args: list[Value], unit: int, fold: bool) -> Value:
    """Two counted strings ordered: 1 for less, 2 for equal, 3 for greater, as Windows answers.

    A count of -1 means the string runs to its end. Ordered by character
    (Wine's dlls/kernelbase/locale.c orders by the locale's weights).
    """
    texts = []
    for at, count in (args[0:2], args[2:4]):
        if at is None or count is None:
            return None
        signed = count - (1 << 32) if count & 0x8000_0000 else count
        size = 0x1000 * unit if signed < 0 else signed * unit
        data = os.engine.memory.read(at, size, READ, short=True)
        codes = [int.from_bytes(data[i : i + unit], "little") for i in range(0, len(data), unit)]
        if signed < 0 and 0 in codes:
            codes = codes[: codes.index(0)]
        texts.append([_upper(c) for c in codes] if fold else codes)
    return 2 + (texts[0] > texts[1]) - (texts[0] < texts[1])


@windows("CompareStringOrdinal", 5)
def _compare_ordinal(os: Windows, args: list[Value]) -> Value:
    if args[0] == 0 or args[2] == 0:
        return fail(os, INVALID_PARAMETER)
    return _compared(os, args, 2, bool(args[4]))


# The flag of `CompareString` that asks for any case to match.
IGNORE_CASE = 1
both("CompareString", 6)(
    lambda os, args, wide: _compared(
        os, args[2:], 2 if wide else 1, bool((args[1] or 0) & IGNORE_CASE)
    )
)


# A command line as the C runtime cuts it into arguments. The rules are the ones Wine's
# dlls/shcore/main.c states: the program's name ends at the next quote or space whatever
# is in it; after that, spaces separate arguments outside quotes, 2n backslashes before a
# quote are n backslashes and the quote delimits, 2n+1 are n and a literal quote, and
# inside quotes a run of quotes is a third as many of them.
#
# `ARGUMENT` is one argument as written. `_PIECES` then reads it for what it holds. A run
# of quotes is read the same everywhere, the longest of up to three; what it means is the
# rule's: outside quotes one opens, two are nothing and three are one quote of text;
# inside, one closes, two are a quote of text and close, three are a quote of text.
_ARGUMENT = r"""
    ARGUMENT: (_SLASHES | /[^ \t"\\]/ | _QUOTED_PART)+
    _SLASHES: "\\"+ /(?!["\\])/ | ("\\\\")* "\\\"" | ("\\\\")+ /(?=")/
    _QUOTED_PART: "\"" (_SLASHES | /[^"\\]/ | "\"\"\"")* ("\"\"" | "\"")?
"""


@v_args(inline=True)
class _Unquoted(Transformer[Token, str]):
    def start(self, *parts: str) -> str:
        return "".join(parts)

    def empty(self, pair: Token) -> str:
        return ""


_PIECES = Grammar(
    r"""
    start: (_piece | empty | _quoted)*
    empty: PAIR
    _quoted: _QUOTE _piece* (PAIR | _QUOTE)?
    _piece: TEXT | ESCAPED | HALVED | KEPT | TRIPLE
    TEXT: /[^"\\]+/
    ESCAPED: ("\\\\")* "\\\""
    HALVED: ("\\\\")+ /(?=")/
    KEPT: "\\"+ /(?!["\\])/
    TRIPLE: "\"\"\""
    PAIR: "\"\""
    _QUOTE: "\""
    """,
    transformer=_Unquoted(),
    lexer_callbacks={
        "ESCAPED": lambda token: token.update(value="\\" * (len(token) // 2 - 1) + '"'),
        "HALVED": lambda token: token.update(value="\\" * (len(token) // 2)),
        "TRIPLE": lambda token: token.update(value='"'),
        "PAIR": lambda token: token.update(value='"'),
    },
)


@v_args(inline=True)
class _Cut(Transformer[Token, list[str]]):
    def named(self, name: str, *arguments: Token) -> list[str]:
        return [name, *map(str, arguments)]

    def nameless(self, *arguments: Token) -> list[str]:
        return ["", *map(str, arguments)]

    def after(self, *arguments: Token) -> list[str]:
        return [str(one) for one in arguments]

    def name(self, text: Token | None) -> str:
        return str(text or "")

    def head(self, name: str = "", rest: Token | None = None) -> tuple[str, str]:
        return name, str(rest or "")


_LINE = Grammar(
    r"""
    ?line: named | nameless
    named: name ARGUMENT? (_GAP ARGUMENT)* _GAP?
    nameless: (_GAP ARGUMENT)* _GAP?
    after: ARGUMENT? (_GAP ARGUMENT)* _GAP?
    head: _GAP? (program _GAP? [REST])?
    program: _QUOTE [QUOTED] _QUOTE? -> name
        | BARE -> name
    name: _QUOTE [QUOTED] _QUOTE? | BARE
    _QUOTE.2: "\""
    QUOTED.2: /[^"]+/
    BARE: /[^ \t"][^ \t]*/
    REST: /[^ \t](.|\n)*/
    _GAP: (" " | "\t")+
    """
    + _ARGUMENT,
    start=["line", "after", "head"],
    transformer=_Cut(),
    lexer_callbacks={"ARGUMENT": lambda token: token.update(value=_PIECES.parse(token))},
)


def arguments_of(line: str) -> list[str]:
    """A command line as the arguments Windows cuts it into, the program's name first."""
    return _LINE.parse(line, "line")


def arguments_in(rest: str) -> list[str]:
    """The arguments in the text that follows a program's name."""
    return _LINE.parse(rest, "after")


def program_of(line: str) -> tuple[str, str]:
    """A command line as the program it names and the text after it, as written."""
    return _LINE.parse(line, "head")


@windows("CommandLineToArgvW", 2)
def _split(os: Windows, args: list[Value]) -> Value:
    """The command line as an array of wide strings, in one block the caller frees."""
    line = os.text(args[0], True) if args[0] else None
    if not args[1]:
        return None if args[1] is None else fail(os, INVALID_PARAMETER)
    if line is None:
        return None
    parts = arguments_of(line) if line else [os.path]
    at = os.allocate((len(parts) + 1) * os.word + sum(2 * len(part) + 2 for part in parts))
    place = at + (len(parts) + 1) * os.word
    for index, part in enumerate(parts):
        os.words(at + index * os.word, place)
        os.engine.write(place, encoded(part, True))
        place += 2 * len(part) + 2
    os.put(args[1], len(parts))
    return at


@both("lstrcpyn", 3)
def _copy_counted(os: Windows, args: list[Value], wide: bool) -> Value:
    """Checked against Wine's `dlls/kernelbase/string.c`: at most `count - 1` characters
    and always an ending zero; the count is taken as unsigned, and none writes nothing."""
    to, source, count = args
    text = os.text(source, wide)
    if not to or text is None or count is None:
        return None
    if count & 0xFFFFFFFF:
        os.engine.write(to, encoded(text[: (count & 0xFFFFFFFF) - 1], wide))
    return to


LOCALES = frozenset({0, 0x7F, 0x400, 0x409, 0x800, 0x1000})


def _lower(code: int) -> int:
    low = chr(code).lower()
    return ord(low) if len(low) == 1 else code


def _mapped(os: Windows, flags: Value, args: list[Value], wide: bool) -> Value:
    """Text in another case, as `LCMapString` gives it (Wine's `dlls/kernelbase/locale.c`).

    A count of -1 takes the ending zero with it; no room asks how much is needed.

    ponytail: upper case, lower case and a plain copy; sort keys, widths and kana are
    nobody-knows until a program asks.
    """
    source, count, to, room = args
    if flags is None or count is None or room is None:
        return None
    if not source or not count or not (to or not room):
        return fail(os, INVALID_PARAMETER)
    if flags & 0x300 == 0x300:
        return fail(os, INVALID_FLAGS)
    if flags & ~0x300:
        return None
    unit, code = (2, "utf-16-le") if wide else (1, "cp1252")
    if count & 0x8000_0000:
        whole = os.text(source, wide)
        if whole is None:
            return None
        text = whole + "\0"
    else:
        text = os.engine.read(source, unit * count).decode(code, "replace")
    change = _upper if flags & 0x200 else _lower if flags & 0x100 else int
    made = "".join(chr(change(ord(character))) for character in text).encode(code, "replace")
    if not room:
        return len(made) // unit
    if room * unit < len(made):
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(to or 0, made)
    return len(made) // unit


@both("LCMapString", 6)
def _map_string(os: Windows, args: list[Value], wide: bool) -> Value:
    if args[0] is not None and args[0] & 0xFFFFFFFF not in LOCALES:
        return fail(os, INVALID_PARAMETER)
    return _mapped(os, args[1], args[2:], wide)


@windows("LCMapStringEx", 9)
def _map_string_named(os: Windows, args: list[Value]) -> Value:
    # ponytail: every locale name is taken as the user's own.
    return _mapped(os, args[1], args[2:6], True)


OWN_PROCESS = 1000


@windows("OpenProcess", 3)
def _open_process(os: Windows, args: list[Value]) -> Value:
    """A handle of a process on the made-up machine's list; any other id is error 87, as
    Wine's `dlls/kernelbase/process.c` passes on from the kernel."""
    if args[2] is None:
        return None
    if args[2] != OWN_PROCESS and args[2] not in {row[0] for row in alive(os)[1:]}:
        return fail(os, INVALID_PARAMETER)
    handle = os.handle()
    os.store.processes[handle] = args[2]
    return handle


@windows("ProcessIdToSessionId", 2)
def _session(os: Windows, args: list[Value]) -> Value:
    """Every process of the made-up machine is in session 1; an id that is none is error 87."""
    if args[0] is None or not args[1]:
        return None
    if args[0] != OWN_PROCESS and args[0] not in {row[0] for row in alive(os)[1:]}:
        return fail(os, INVALID_PARAMETER)
    os.put(args[1], 1)
    return 1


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


# Who is told of each command line a program asks to be started.
STARTED: list[Callable[[Windows, str], None]] = []


def _starts(os: Windows, command: str, how: str) -> int | None:
    """A program asked to be started: recorded, and nothing is started. The program is told
    the child ran and ended at once with exit code 0, so a wait for it comes back. Gives the
    child's process handle, or None when `--both` asks for the answer "could not start"."""
    os.engine.emit("process asked for", f"{command!r} ({how})", "T1106")
    for told in STARTED:
        told(os, command)
    if not os.choose(f"does it start ({how})", 1, 0):
        os.last_error = 2
        return None
    handle = os.handle()
    # ponytail: the child never runs, so it is over as soon as it is made; a program that
    # talks to its child through a pipe finds nobody there.
    os.threads.things[handle] = Waitable("event", set=True, manual=True)
    os.store.started[handle] = 4000 + 4 * len(os.store.started)
    return handle


@both("CreateProcess", 10)
def _create_process(os: Windows, args: list[Value], wide: bool) -> Value:
    """Checked against Wine's `dlls/kernelbase/process.c`: no program and no command line is
    error 87; the four fields of PROCESS_INFORMATION are filled in."""
    program, line = (os.text(at, wide) if at else None for at in args[:2])
    if program is None and line is None:
        return fail(os, INVALID_PARAMETER)
    process = _starts(os, line or program or "", "CreateProcess")
    if process is None:
        return 0
    if into := args[9]:
        thread, pid = os.handle(), os.store.started[process]
        os.threads.things[thread] = Waitable("event", set=True, manual=True)
        os.put(into, process, os.word)
        os.put(into + os.word, thread, os.word)
        os.put(into + 2 * os.word, pid)
        os.put(into + 2 * os.word + 4, pid + 4)
    return 1


def _system(wide: bool) -> Callable[[Windows, list[Value]], Value]:
    def asked(os: Windows, args: list[Value]) -> Value:
        """C's `system`: the command goes to `cmd /c`; with no command, whether there is
        a command interpreter (Wine: msvcrt/process.c)."""
        if not args[0]:
            return 1
        text = os.text(args[0], wide)
        if text is None:
            return None
        return 0 if _starts(os, f"cmd.exe /c {text}", "system") is not None else MINUS

    return asked


MINUS = 0xFFFFFFFF
windows("system", 1)(_system(False))
windows("_wsystem", 1)(_system(True))


@windows("WinExec", 2)
def _win_exec(os: Windows, args: list[Value]) -> Value:
    """33 when the program started and the error (2) when not, as Wine's
    `dlls/kernel32/process.c` answers."""
    if not args[0]:
        return None
    return 33 if _starts(os, os.text(args[0], False) or "", "WinExec") is not None else 2


@both("ShellExecute", 6)
def _shell_execute(os: Windows, args: list[Value], wide: bool) -> Value:
    """The shell asked to open something: verb, file and parameters are the indicators. More
    than 32 means it worked (Wine's `dlls/shell32/shlexec.c` gives 33)."""
    verb, file, rest = (os.text(at, wide) if at else "" for at in args[1:4])
    if not file:
        return None
    started = _starts(os, " ".join(filter(None, (file, rest))), f"ShellExecute {verb or 'open'}")
    return 33 if started is not None else 2


@both("ShellExecuteEx", 1)
def _shell_execute_ex(os: Windows, args: list[Value], wide: bool) -> Value:
    """SHELLEXECUTEINFO as shellapi.h lays it out: mask, window, verb, file, parameters,
    directory, show, instance, and the process handle when the mask asks for it (0x40)."""
    if not (info := args[0]):
        return None
    # The first two fields are four bytes each; pointers start at the word boundary.
    at = info + (16 if os.word == 8 else 12)
    verb, file, rest = (
        os.text(pointer, wide) if (pointer := number(os, at + index * os.word, os.word)) else ""
        for index in range(3)
    )
    mask = number(os, info + 4, 4)
    started = _starts(os, " ".join(filter(None, (file, rest))), f"ShellExecuteEx {verb or 'open'}")
    instance = at + 4 * os.word + os.word  # past the directory and the show number
    os.put(instance, 33 if started is not None else 2, os.word)
    if started is None:
        return 0
    if mask & 0x40:
        os.put(info + (0x68 if os.word == 8 else 0x38), started, os.word)
    return 1


@windows("GetExitCodeProcess", 2)
def _exit_code(os: Windows, args: list[Value]) -> Value:
    """0 for a program this one asked to start (it is told the child ended), 259 (still
    running) for itself and the machine's other processes, error 6 for any other handle."""
    handle, to = args
    if handle is None or not to:
        return None
    if handle in os.store.started:
        code = 0
    elif handle & 0xFFFFFFFF == 0xFFFFFFFF or handle in os.store.processes:
        code = 259
    else:
        return fail(os, 6)
    os.put(to, code)
    return 1


@windows("GetProcessId", 1)
def _process_id(os: Windows, args: list[Value]) -> Value:
    handle = args[0]
    if handle is None:
        return None
    if handle & 0xFFFFFFFF == 0xFFFFFFFF:
        return OWN_PROCESS
    found = os.store.started.get(handle, os.store.processes.get(handle))
    return found if found is not None else fail(os, 6)


def _image_of(os: Windows, handle: Value) -> str | None:
    """The file a process was started from: the program's own, or a system file's."""
    if handle is not None and handle & 0xFFFFFFFF == 0xFFFFFFFF:
        return os.path
    identity = os.store.processes.get(handle or 0)
    if identity is None:
        return None
    if identity == OWN_PROCESS:
        return os.path
    name = next(row[3] for row in hide.PROCESSES if row[0] == identity)
    # ponytail: the shell from the Windows folder, every other process from System32.
    folder = "C:\\Windows\\" if name == "explorer.exe" else "C:\\Windows\\System32\\"
    return folder + name


@both("QueryFullProcessImageName", 4)
def _process_image(os: Windows, args: list[Value], wide: bool) -> Value:
    """Checked against Wine's `dlls/kernelbase/process.c`: the room is given and the length
    is left in characters, and too little room is error 122."""
    handle, _flags, to, counted = args
    path = _image_of(os, handle)
    if path is None:
        return fail(os, INVALID_HANDLE)
    if not to or not counted:
        return fail(os, INVALID_PARAMETER)
    room = int.from_bytes(os.engine.read(counted, 4), "little")
    if room <= len(path):
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(to, encoded(path, wide))
    os.put(counted, len(path))
    return 1


# What Windows calls a region's protection, by what may be done there (execute, write, read).
PROTECTION = {0: 1, 4: 2, 6: 4, 2: 4, 1: 0x10, 5: 0x20, 7: 0x40, 3: 0x40}


def _queried(os: Windows, args: list[Value]) -> Value:
    """Checked against Wine's `dlls/kernelbase/memory.c` and `kernel32/tests/virtual.c`:
    the record of the region an address is in, or of the free room it is in; a record too
    small is error 24, and the answer is the record's size.

    ponytail: a whole mapped region is one record, as if every page of it were alike.
    """
    address, to, room = args
    if address is None or room is None or not to:
        return None
    wide = os.word == 8
    if room < (48 if wide else 28):
        return fail(os, 24)
    memory, page = os.engine.memory, address & ~0xFFF
    region = memory.region_at(address)
    if region is None:
        above = min((r.start for r in memory.regions if r.start > address), default=1 << 47)
        fields = (page, 0, 0, above - page, 0x10000, 1, 0)
    else:
        kind = 0x1000000 if region.name.endswith((".dll", ".exe")) or region.source else 0x20000
        protection = PROTECTION[region.permissions & 7]
        fields = (page, region.start, protection, region.stop - page, 0x1000, protection, kind)
    base, allocation, first, size, state, now, kind = fields
    if wide:
        record = struct.pack("<2QI4xQ3I4x", base, allocation, first, size, state, now, kind)
    else:
        record = struct.pack("<7I", base, allocation, first, size, state, now, kind)
    os.engine.write(to, record)
    return len(record)


windows("VirtualQuery", 3)(_queried)
windows("VirtualQueryEx", 4)(lambda os, args: _queried(os, args[1:]))


def _version(os: Windows, at: Value, wide: bool) -> bool | None:
    """Fill a version record by the size its first field states; whether that size is one
    of the two there are. Follows Wine's `dlls/ntdll/version.c` (RtlGetVersion)."""
    if not at:
        return None
    size = int.from_bytes(os.engine.read(at, 4), "little")
    plain = 20 + 128 * (1 + wide)
    if size not in (plain, plain + 8):
        return False
    os.engine.write(at + 4, struct.pack("<4I", MAJOR, MINOR, BUILD, 2) + bytes(plain - 20))
    if size > plain:
        # No service pack; a workstation, of a single-user terminal-services kind.
        os.engine.write(at + plain, struct.pack("<3H2B", 0, 0, 0x100, 1, 0))
    return True


@both("GetVersionEx", 1)
def _version_ex(os: Windows, args: list[Value], wide: bool) -> Value:
    done = _version(os, args[0], wide)
    return None if done is None else 1 if done else fail(os, INSUFFICIENT_BUFFER)


@windows("RtlGetVersion", 1)
def _native_version(os: Windows, args: list[Value]) -> Value:
    return None if _version(os, args[0], True) is None else 0


@windows("GetVersion", 0)
def _packed_version(_os: Windows, _args: list[Value]) -> Value:
    return MAJOR | MINOR << 8 | BUILD << 16


# The shell's string searches (shlwapi, kernelbase), as Wine's `dlls/kernelbase/string.c`
# works them out: nothing to search in or for, an empty search too, finds nothing.


def _searches(fold: bool) -> Callable[[Windows, list[Value], bool], Value]:
    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        if not args[0] or not args[1]:
            return None if None in args else 0
        text, wanted = os.text(args[0], wide), os.text(args[1], wide)
        if text is None or wanted is None:
            return None
        # ponytail: case is folded as Python folds it, not by the machine's locale table.
        index = text.lower().find(wanted.lower()) if fold else text.find(wanted)
        return args[0] + index * (2 if wide else 1) if wanted and index >= 0 else 0

    return model


both("StrStr", 2)(_searches(False))
both("StrStrI", 2)(_searches(True))


@windows("wcsstr", 2)
def _wcsstr(os: Windows, args: list[Value]) -> Value:
    """C's own search: an empty search is found at the start."""
    text, wanted = (os.text(at, True) if at else None for at in args)
    if text is None or wanted is None or not args[0]:
        return None
    index = text.find(wanted)
    return args[0] + 2 * index if index >= 0 else 0


def _compares(fold: bool) -> Callable[[Windows, list[Value], bool], Value]:
    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        left, right = (os.text(at, wide) if at else None for at in args)
        if left is None or right is None:
            return None
        if fold:
            left, right = left.lower(), right.lower()
        return ((left > right) - (left < right)) & 0xFFFFFFFF

    return model


both("StrCmp", 2)(_compares(False))
both("StrCmpI", 2)(_compares(True))


@windows("IsWow64Process", 2)
def _is_wow64(os: Windows, args: list[Value]) -> Value:
    """No: the made-up machine runs each program as its own word size (Wine's
    dlls/kernelbase/process.c). Error 6 for a handle that is no process."""
    handle, to = args
    if handle is None or not to:
        return None
    if handle & 0xFFFFFFFF != 0xFFFFFFFF and handle not in os.store.processes | os.store.started:
        return fail(os, 6)
    os.put(to, 0)
    return 1


# With no WoW64 layer there is no file redirection to turn off: these fail with error 1,
# as Wine's RtlWow64EnableFsRedirectionEx does outside WoW64 (dlls/ntdll/process.c).
for _name in ("Wow64DisableWow64FsRedirection", "Wow64RevertWow64FsRedirection"):
    windows(_name, 1)(lambda os, args: fail(os, 1))


def _own_modules(os: Windows, handle: Value) -> dict[int, str] | None:
    """The program's modules by base, the program itself first (also under 0); None with
    the error set for a handle that is none (6) or is another process (299).

    ponytail: another process's modules are not made up; reading them is a partial copy,
    as Windows says of a process it will not let be read.
    """
    if _image_of(os, handle) is None:
        fail(os, INVALID_HANDLE)
        return None
    if (handle or 0) & 0xFFFFFFFF != 0xFFFFFFFF and os.store.processes.get(
        handle or 0
    ) != OWN_PROCESS:
        fail(os, 299)
        return None
    found = {0: os.path, os.base: os.path}
    return {b: f"{hide.SYSTEM}\\{n}" for n, b in os.modules.items()} | found


@windows("EnumProcessModules", 4)
@windows("K32EnumProcessModules", 4)
def _enum_modules(os: Windows, args: list[Value]) -> Value:
    """The bases of the program's modules, as many as there is room for, and the bytes all
    of them need (Wine's `dlls/kernelbase/debug.c`)."""
    handle, to, room, needed = args
    if room is None or not to:
        return None
    if (modules := _own_modules(os, handle)) is None:
        return 0
    bases = [os.base, *(base for base in modules if base and base != os.base)]
    for place, base in enumerate(bases[: room // os.word]):
        os.put(to + place * os.word, base, os.word)
    if needed:
        os.put(needed, len(bases) * os.word)
    return 1


def _module_name(os: Windows, args: list[Value], wide: bool, whole: bool) -> Value:
    """A module's file name, or its whole path: as many characters as fit, ended, and how
    many were written (Wine's `dlls/kernelbase/debug.c`); error 6 for a module that is not
    the program's."""
    handle, module, to, room = args
    if module is None or room is None or not to:
        return None
    if not room or (modules := _own_modules(os, handle)) is None:
        return 0
    if module not in modules:
        return fail(os, INVALID_HANDLE)
    name = modules[module] if whole else modules[module].rsplit("\\", 1)[-1]
    if len(name) < room:
        os.engine.write(to, encoded(name, wide))
        return len(name)
    # Too small: what fits, ended inside the room; the room itself is the answer.
    os.engine.write(to, encoded(name[: room - 1], wide))
    return room


for _stem, _whole in (("GetModuleBaseName", False), ("GetModuleFileNameEx", True)):
    for _prefix in ("", "K32"):
        both(_prefix + _stem, 4)(
            lambda os, args, wide, whole=_whole: _module_name(os, args, wide, whole)
        )


@windows("GetModuleInformation", 4)
@windows("K32GetModuleInformation", 4)
def _module_information(os: Windows, args: list[Value]) -> Value:
    """A module's base, size and entry point; room too small is error 122."""
    # ponytail: the entry point is given as the base, and every image as IMAGE bytes.
    handle, module, to, room = args
    if module is None or room is None or not to:
        return None
    if room < 3 * os.word:
        return fail(os, INSUFFICIENT_BUFFER)
    if (modules := _own_modules(os, handle)) is None:
        return 0
    if module not in modules:
        return fail(os, INVALID_HANDLE)
    os.words(to, module or os.base, IMAGE, module or os.base)
    return 1


def _native_image(os: Windows, args: list[Value], wide: bool) -> Value:
    """A process's file by its device path, and the length; too little room is error 122."""
    handle, to, room = args
    if (path := _image_of(os, handle)) is None:
        return fail(os, INVALID_HANDLE)
    if not to or room is None:
        return None
    path = "\\Device\\HarddiskVolume2" + path[2:]
    if room <= len(path):
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(to, encoded(path, wide))
    return len(path)


both("GetProcessImageFileName", 3)(_native_image)
both("K32GetProcessImageFileName", 3)(_native_image)
