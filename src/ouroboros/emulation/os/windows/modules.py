"""The libraries of a program: loaded and found by name, their functions, and the lists of them."""

from __future__ import annotations

from functools import partial

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.process import Process, library
from ouroboros.emulation.os.windows.declare import (
    INSUFFICIENT_BUFFER,
    INVALID_HANDLE,
    MOD_NOT_FOUND,
    both,
    encoded,
    fail,
    windows,
)
from ouroboros.emulation.os.windows.model import IMAGE, Windows
from ouroboros.emulation.os.windows.processes import OWN_PROCESS, image_of, walked
from ouroboros.emulation.vm import Value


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
    index = walked(os, handle, 1, first)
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


for _name, _wide in (("Module32First", False), ("Module32FirstW", True)):
    windows(_name, 2)(lambda os, args, wide=_wide: _module_listed(os, args, wide, True))
for _name, _wide in (("Module32Next", False), ("Module32NextW", True)):
    windows(_name, 2)(lambda os, args, wide=_wide: _module_listed(os, args, wide, False))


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


def _own_modules(os: Windows, handle: Value) -> dict[int, str] | None:
    """The program's modules by base, the program itself first (also under 0); None with
    the error set for a handle that is none (6) or is another process (299).

    ponytail: another process's modules are not made up; reading them is a partial copy,
    as Windows says of a process it will not let be read.
    """
    if image_of(os, handle) is None:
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


def _module_held(os: Process, args: list[Value], wide: bool) -> Value:
    """A library's base only when it is already loaded; else nothing and error 126.

    Follows Wine's dlls/kernelbase/loader.c (GetModuleHandleExW): no library is loaded.
    """
    assert isinstance(os, Windows)
    if not args[0]:
        return int(os.analysis.program.meta("base", 0))
    name = os.text(args[0], wide)
    if name is None:
        return None
    base = os.loaded(name)
    if base is None:
        os.last_error = 126
    return base or 0


def _module(os: Process, args: list[Value], wide: bool) -> Value:
    assert isinstance(os, Windows)
    if not args[0]:
        return int(os.analysis.program.meta("base", 0))
    name = os.text(args[0], wide)
    return None if name is None else os.module(name.rsplit("\\", 1)[-1])


# A name is read as the function's own kind of text: a wide name read as a narrow one is
# its first letter.
for _wide, _kind in ((False, "A"), (True, "W")):
    library("GetModuleHandle" + _kind, 1)(partial(_module_held, wide=_wide))
    library("LoadLibrary" + _kind, 1)(partial(_module, wide=_wide))
    library("LoadLibraryEx" + _kind, 3)(partial(_module, wide=_wide))


@library("GetProcAddress", 2)
def _function(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    name = os.text(args[1])
    if name is None:
        return None  # asked for by number, which only the real library can answer
    os.engine.emit("resolved", f"the address of {name}, asked for by name", "T1106")
    # Which library it was asked of says who takes the arguments off the stack.
    held = next((key for key, base in os.modules.items() if base == args[0]), None)
    if held is not None:
        os.import_libraries.setdefault(name, held if "." in held else f"{held}.dll")
    gate = os.gate_for(name)
    value = os.variables().get(name)
    if value is not None:  # a variable: its place holds its value, as for an import
        os.engine.write(gate, value.to_bytes(os.word, "little"))
    return gate
