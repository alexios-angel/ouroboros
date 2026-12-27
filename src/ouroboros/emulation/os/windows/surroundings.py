"""What the machine is like: questions a program asks to tell a sandbox from a desk."""

from __future__ import annotations

import struct

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.process import Process, library
from ouroboros.emulation.os.windows.declare import (
    ENVVAR_NOT_FOUND,
    INSUFFICIENT_BUFFER,
    INVALID_PARAMETER,
    ask,
    both,
    encoded,
    fail,
    quiet,
    windows,
)
from ouroboros.emulation.os.windows.model import BUILD, MAJOR, MINOR, Windows
from ouroboros.emulation.vm import Value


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


SET_WALLPAPER = 0x14


@library("SystemParametersInfoA", 4)
@library("SystemParametersInfoW", 4)
def _parameters(os: Process, args: list[Value]) -> Value:
    """A desktop setting read or changed (Wine: win32u/sysparams.c).

    ponytail: only setting the wallpaper is answered, since that is what a defender
    wants to see; every other setting is nobody knows. Add a table of settings when a
    program reads one and acts on it.
    """
    assert isinstance(os, Windows)
    action, _, value, _ = args
    if action != SET_WALLPAPER:
        return None
    wide = os.import_names.get(os.engine.at, "").endswith("W")
    os.engine.emit("desktop wallpaper set", repr(os.text(value, wide) or ""), "T1491.001")
    return 1


quiet({"BlockInput": 1}, 1)
