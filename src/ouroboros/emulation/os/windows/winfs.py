"""The files and the registry a Windows program is shown, and what it does to them.

Nothing here touches the host: a file the program makes lives in the model
(`Windows.store`) and is kept for the reader; the only file that is really
read is the program itself, since programs read their own image. What exists
beyond that is a short list in `hide.py`. A name that belongs to a virtual
machine or an analysis tool is a question with a second answer.

Return values, error codes and what is written were checked against Wine's
`dlls/kernelbase/file.c` and `registry.c`; none of its code is used.
"""

from __future__ import annotations

import ntpath
import struct
import uuid
from collections.abc import Callable
from fnmatch import fnmatchcase
from pathlib import Path

import ouroboros.emulation.os.printf as printf
import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.windows.kernel32 import both, encoded, fail, number, windows
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

# When every file of the made-up machine was made: 2021-01-01, as a file time.
MADE = 132_539_328_000_000_000
FILE_NOT_FOUND, INVALID_HANDLE, FILE_EXISTS, ALREADY_EXISTS, MORE_DATA = 2, 6, 80, 183, 234
CREATE_NEW, CREATE_ALWAYS, OPEN_EXISTING, OPEN_ALWAYS, TRUNCATE_EXISTING = 1, 2, 3, 4, 5
DIRECTORY, ARCHIVE = 0x10, 0x20
DISK_FULL = 112
# The made-up disk: how big it is and how much of it was free when the program started.
DISK, FREE = 100 << 30, 40 << 30


def free_bytes(os: Windows) -> int:
    """What is left of the made-up disk.

    ponytail: every byte written counts, a byte written over another too, and deleting
    a file gives nothing back; keep each file's length if a program is seen to need it.
    """
    return max(0, FREE - os.store.used)


ROOTS = {0x80000000: "HKCR", 0x80000001: "HKCU", 0x80000002: "HKLM", 0x80000003: "HKU"}
# ponytail: a file the program makes is kept whole in memory, up to this much.
LARGEST = 1 << 24


def invalid(os: Windows) -> int:
    return (1 << 8 * os.word) - 1


def marked(os: Windows, name: str) -> bool:
    """Whether a name of a virtual machine or an analysis tool is said to be there."""
    if not any(mark in name.lower() for mark in hide.MARKS):
        return False
    return bool(os.choose(f"is {name} there", 0, 1))


# Files.


def path_of(os: Windows, value: Value, wide: bool) -> str | None:
    """The full path a program means by the text at `value`."""
    text = os.text(value, wide)
    if not text:
        return None
    text = text.removeprefix("\\\\?\\").replace("/", "\\")
    return text if text[1:2] == ":" or text.startswith("\\\\") else f"{hide.HOME}\\{text}"


def kind(os: Windows, path: str) -> int:
    """What is at `path`: nothing (0), a directory or a file, as file attributes."""
    low = path.lower().rstrip("\\")
    if low in hide.DIRECTORIES or low in os.store.folders:
        return DIRECTORY
    if low in os.store.files:
        return ARCHIVE
    fixed = low == os.path.lower() or low in hide.FILES or low in FIXED
    return ARCHIVE if (fixed and low not in os.store.gone) or marked(os, path) else 0


# The made-up user's files by lower-cased path, each with the name as it is spelled.
FIXED = {path.lower(): (path, data) for path, data in hide.DOCUMENTS.items()}


def size_of(os: Windows, low: str) -> int:
    made = os.store.files.get(low)
    if made is not None:
        return len(made)
    if low in FIXED:
        return len(FIXED[low][1])
    binary = Path(str(os.analysis.program.meta("binary", "")))
    return binary.stat().st_size if low == os.path.lower() and binary.is_file() else 0


def read_at(os: Windows, low: str, position: int, count: int) -> bytes:
    made = os.store.files.get(low)
    if made is not None:
        return bytes(made[position : position + count])
    if low in FIXED:
        return FIXED[low][1][position : position + count]
    binary = Path(str(os.analysis.program.meta("binary", "")))
    if low != os.path.lower() or not binary.is_file():
        return b""
    with binary.open("rb") as file:
        file.seek(position)
        return file.read(count)


@both("CreateFile", 7)
def _create_file(os: Windows, args: list[Value], wide: bool) -> Value:
    path, how = path_of(os, args[0], wide), args[4]
    if path is None or how is None:
        return None
    low, exists = path.lower(), bool(kind(os, path))
    if not exists and how in (OPEN_EXISTING, TRUNCATE_EXISTING):
        return fail(os, FILE_NOT_FOUND, invalid(os))
    if exists and how == CREATE_NEW:
        return fail(os, FILE_EXISTS, invalid(os))
    os.last_error = ALREADY_EXISTS if exists and how in (CREATE_ALWAYS, OPEN_ALWAYS) else 0
    if how in (CREATE_NEW, CREATE_ALWAYS, TRUNCATE_EXISTING) or not exists:
        os.store.files[low] = bytearray()
    handle = os.handle()
    os.store.opened[handle] = [low, 0]
    return handle


@windows("WriteFile", 5)
def _write_file(os: Windows, args: list[Value]) -> Value:
    handle, buffer, count, written, _ = args
    entry = os.store.opened.get(handle or 0)
    if entry and count and count > free_bytes(os):
        # Wine: ntdll/unix/file.c gives STATUS_DISK_FULL, which is this error.
        os.put(written, 0)
        return fail(os, DISK_FULL)
    if entry and buffer and count:
        os.store.used += count
        low, position = entry[:2]
        # A file of the made-up disk is written over where it was, not from nothing.
        file = os.store.files.setdefault(low, bytearray(read_at(os, low, 0, LARGEST)))
        if position + count <= LARGEST:
            file[position : position + count] = os.engine.read(buffer, count)
        entry[1] = position + count
    os.put(written, count or 0)  # everything asked for was written
    return 1


@windows("ReadFile", 5)
def _read_file(os: Windows, args: list[Value]) -> Value:
    handle, buffer, count, read, _ = args
    entry = os.store.opened.get(handle or 0)
    data = b""
    if entry and buffer and count:
        data = read_at(os, entry[0], entry[1], min(count, LARGEST))
        os.engine.write(buffer, data)
        entry[1] += len(data)
    os.put(read, len(data))  # nothing more to read is the end of the file, not an error
    return 1


def _seek(os: Windows, handle: Value, distance: int, method: Value) -> int | None:
    entry = os.store.opened.get(handle or 0)
    if entry is None or method is None or method not in (0, 1, 2):
        return None
    start = (0, entry[1], size_of(os, entry[0]))[method]
    entry[1] = max(0, start + distance)
    return entry[1]


def _signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value >> (bits - 1) else value


@windows("SetFilePointer", 4)
def _set_pointer(os: Windows, args: list[Value]) -> Value:
    handle, low, high, method = args
    upper = number(os, high, 4) if high else None
    distance = _signed((low or 0) & 0xFFFFFFFF, 32) if upper is None else (low or 0) & 0xFFFFFFFF
    distance = distance if upper is None else _signed(upper << 32 | distance, 64)
    position = _seek(os, handle, distance, method)
    if position is None:
        return fail(os, INVALID_HANDLE, 0xFFFFFFFF)
    os.put(high, position >> 32)
    return position & 0xFFFFFFFF


@windows("SetFilePointerEx", 5)
def _set_pointer_ex(os: Windows, args: list[Value]) -> Value:
    # A 64-bit distance is one argument to a 64-bit program and two to a 32-bit one.
    if os.word == 8:
        handle, distance, new, method = args[:4]
    else:
        handle, low, high, new, method = args
        distance = None if low is None or high is None else high << 32 | low
    if distance is None:
        return None
    position = _seek(os, handle, _signed(distance, 64), method)
    if position is None:
        return fail(os, INVALID_HANDLE)
    os.put(new, position, 8)
    return 1


@windows("GetFileSize", 2)
def _file_size(os: Windows, args: list[Value]) -> Value:
    entry = os.store.opened.get(args[0] or 0)
    if entry is None:
        return fail(os, INVALID_HANDLE, 0xFFFFFFFF)
    size = size_of(os, entry[0])
    os.put(args[1], size >> 32)
    return size & 0xFFFFFFFF


@windows("GetFileSizeEx", 2)
def _file_size_ex(os: Windows, args: list[Value]) -> Value:
    entry = os.store.opened.get(args[0] or 0)
    if entry is None:
        return fail(os, INVALID_HANDLE)
    os.put(args[1], size_of(os, entry[0]), 8)
    return 1


@windows("GetFileInformationByHandleEx", 4)
def _file_information(os: Windows, args: list[Value]) -> Value:
    """Checked against Wine's `dlls/kernelbase/file.c`: a record too small is error 24.

    ponytail: the basic and the standard record; the made-up machine's files all carry one
    date, and the other classes are nobody-knows until a program asks.
    """
    handle, wanted, to, room = args
    entry = os.store.opened.get(handle or 0)
    if entry is None:
        return fail(os, INVALID_HANDLE)
    if wanted is None or room is None or not to:
        return None
    size, folder = size_of(os, entry[0]), kind(os, entry[0]) == DIRECTORY
    if wanted == 0:
        record = struct.pack("<4QI4x", *4 * [MADE], kind(os, entry[0]) or ARCHIVE)
    elif wanted == 1:
        record = struct.pack("<2QI2B2x", -size % 4096 + size, size, 1, 0, folder)
    else:
        return None
    if room < len(record):
        return fail(os, 24)
    os.engine.write(to, record)
    return 1


@both("GetFileAttributes", 1)
def _attributes(os: Windows, args: list[Value], wide: bool) -> Value:
    path = path_of(os, args[0], wide)
    if path is None:
        return None
    return attributes(os, path) or fail(os, FILE_NOT_FOUND, 0xFFFFFFFF)


@both("DeleteFile", 1)
def _delete(os: Windows, args: list[Value], wide: bool) -> Value:
    path = path_of(os, args[0], wide)
    if path is None:
        return None
    return 1 if delete_path(os, path) else fail(os, FILE_NOT_FOUND)


def attributes(os: Windows, path: str) -> int:
    """A file's attributes: those it was given, else what its kind says."""
    found = kind(os, path)
    given = os.store.attributes.get(path.lower().rstrip("\\"))
    return found if given is None or not found else given | (found & DIRECTORY)


def delete_path(os: Windows, path: str) -> bool:
    """Delete the file at `path` from the made-up disk; false when none is there."""
    if kind(os, path) != ARCHIVE:
        return False
    os.store.files.pop(path.lower(), None)
    os.store.gone.add(path.lower())
    return True


def write_path(os: Windows, path: str, data: bytes, append: bool = False) -> None:
    """Make the file at `path` hold `data`, or end with it."""
    low = path.lower()
    old = read_at(os, low, 0, size_of(os, low)) if append and kind(os, path) else b""
    os.store.files[low] = bytearray(old + data)
    os.store.gone.discard(low)
    os.store.used += len(data)


def copy_path(os: Windows, old: str, new: str, move: bool = False) -> bool:
    """Copy or move a file by its path; false when there is none to copy."""
    if kind(os, old) != ARCHIVE:
        return False
    low = old.lower()
    os.store.files[new.lower()] = bytearray(read_at(os, low, 0, size_of(os, low)))
    os.store.gone.discard(new.lower())
    if move:
        os.store.files.pop(low, None)
        os.store.gone.add(low)
    return True


def _copy(os: Windows, source: Value, target: Value, wide: bool, keep: bool, move: bool) -> Value:
    """Copy or move a file inside the model. Errors follow Wine's dlls/kernelbase/file.c.

    ponytail: the bytes are copied whole, and the program's own file stays where it is
    when moved; a made file is moved for real.
    """
    old, new = path_of(os, source, wide), path_of(os, target, wide)
    if old is None or new is None:
        return None
    if kind(os, old) != ARCHIVE:
        return fail(os, FILE_NOT_FOUND)
    if keep and kind(os, new):
        return fail(os, ALREADY_EXISTS if move else FILE_EXISTS)
    copy_path(os, old, new, move)
    return 1


both("CopyFile", 3)(lambda os, args, wide: _copy(os, args[0], args[1], wide, bool(args[2]), False))
both("CopyFileEx", 6)(
    lambda os, args, wide: _copy(os, args[0], args[1], wide, bool((args[5] or 0) & 1), False)
)
both("MoveFile", 2)(lambda os, args, wide: _copy(os, args[0], args[1], wide, True, True))
both("MoveFileEx", 3)(
    lambda os, args, wide: _copy(os, args[0], args[1], wide, not (args[2] or 0) & 1, True)
)


@windows("SetFileInformationByHandle", 4)
def _set_information(os: Windows, args: list[Value]) -> Value:
    """A change asked through an open file: a new name or stream name, or its deletion.

    A program renames its own main stream and then marks the file for deletion to
    remove itself while it runs; both steps are recorded. ponytail: the program's own
    file stays in the model after it; times, attributes and sizes are accepted unchanged.
    """
    handle, what, at, _ = args
    opened = os.store.opened.get(handle or 0)
    if opened is None:
        return fail(os, 6)
    if what is None or not at:
        return None
    low = opened[0]
    if what == 3:
        # FILE_RENAME_INFO: the name's length in bytes, then the name.
        name = os.engine.read(at + 20, number(os, at + 16, 4)).decode("utf-16-le", "replace")
        os.engine.emit("file renamed", f"{low} to {name}", "T1070.004" if name[:1] == ":" else "")
        if name[:1] != ":" and low in os.store.files:
            os.store.files[name.lower()] = os.store.files.pop(low)
            opened[0] = name.lower()
    elif what in (4, 21) and number(os, at, 1 if what == 4 else 4) & 1:
        os.engine.emit("file deleted", f"{low}, marked through its handle", "T1070.004")
        os.store.files.pop(low, None)
    return 1


@both("CreateDirectory", 2)
def _create_directory(os: Windows, args: list[Value], wide: bool) -> Value:
    path = path_of(os, args[0], wide)
    if path is None:
        return None
    if kind(os, path):
        return fail(os, ALREADY_EXISTS)
    os.store.folders.add(path.lower().rstrip("\\"))
    return 1


def _given(function: str, text: str, room_first: bool) -> None:
    """A fixed directory: its length when it fits, else the room it needs, as Windows answers."""

    @both(function, 2)
    def _directory(os: Windows, args: list[Value], wide: bool) -> Value:
        room, buffer = args if room_first else args[::-1]
        if buffer and (room or 0) > len(text):
            os.engine.write(buffer, encoded(text, wide))
            return len(text)
        return len(text) + 1


_given("GetTempPath", hide.ENVIRONMENT["TEMP"] + "\\", True)
_given("GetCurrentDirectory", hide.HOME, True)


@both("GetFullPathName", 4)
def _full_path(os: Windows, args: list[Value], wide: bool) -> Value:
    """A name as a whole path, and where its last part starts (Wine: kernelbase/path.c).

    ponytail: `.` and `..` parts are left as written; fold them when a program is seen
    to compare the result with something.
    """
    name, room, buffer, part = args
    path = path_of(os, name, wide)
    if path is None:
        return fail(os, 123)  # ERROR_INVALID_NAME
    if not buffer or (room or 0) <= len(path):
        return len(path) + 1
    unit = 2 if wide else 1
    os.engine.write(buffer, encoded(path, wide))
    last = path.rfind("\\") + 1
    os.put(part, buffer + last * unit if last < len(path) else 0, os.word)
    return len(path)


_given("GetWindowsDirectory", hide.ENVIRONMENT["windir"], False)
_given("GetSystemDirectory", hide.SYSTEM, False)
windows("FlushFileBuffers", 1)(lambda _os, _: 1)
# ponytail: the directory asked for is accepted and not remembered, so the current
# directory stays the home folder; keep it on the process when a program reads it back.
both("SetCurrentDirectory", 1)(lambda _os, _args, _wide: 1)


def children(os: Windows, folder: str) -> dict[str, tuple[str, int, int]]:
    """What a directory of the made-up disk holds: each name's spelling, attributes and size.

    The disk is the fixed directories and files, the made-up user's files, the program's
    own file, and whatever the program made, less what it deleted."""
    # ponytail: every known path is looked at for each listing; index by folder if a
    # program lists thousands of directories. Fixed system files are listed in lower case.
    low = folder.lower().rstrip("\\") + "\\"
    found: dict[str, tuple[str, int, int]] = {}
    folders = [*hide.DIRECTORIES, *os.store.folders]
    files = [os.path, *hide.FILES, *(spelled for spelled, _ in FIXED.values()), *os.store.files]
    for path, is_folder in (*((p, True) for p in folders), *((p, False) for p in files)):
        if not path.lower().startswith(low) or not kind(os, path):
            continue
        name, _, deeper = path[len(low) :].partition("\\")
        if name and (deeper or is_folder):
            found.setdefault(name.lower(), (name, DIRECTORY, 0))
        elif name:
            found[name.lower()] = (name, attributes(os, path), size_of(os, path.lower()))
    return found


def matching(os: Windows, path: str, folders: bool = False) -> list[str]:
    """The files (or directories) a path names, its last part with `*` and `?` followed."""
    folder, wanted = ntpath.split(path.rstrip("\\"))
    wanted = "*" if wanted == "*.*" else wanted.lower().replace("[", "[[]")
    want = DIRECTORY if folders else ARCHIVE
    return [
        f"{folder.rstrip(chr(92))}\\{name}"
        for name, held, _ in sorted(children(os, folder).values(), key=lambda row: row[0].lower())
        if bool(held & DIRECTORY) == bool(want & DIRECTORY) and fnmatchcase(name.lower(), wanted)
    ]


def _find_data(os: Windows, at: int, row: tuple[str, int, int], wide: bool) -> None:
    """One WIN32_FIND_DATA: attributes, three times, the size, then the name at 44."""
    name, attributes, size = row
    os.engine.write(at, struct.pack("<I3Q4I", attributes, MADE, MADE, MADE, size >> 32, size, 0, 0))
    os.engine.write(at + 44, encoded(name, wide) + encoded("", wide))


def _find_first(os: Windows, pattern: Value, data: Value, wide: bool) -> Value:
    """Checked against Wine's `dlls/kernel32/tests/file.c`: a directory that is not there is
    error 3, nothing that fits (a trailing backslash too) is error 2, and a directory below
    the root lists `.` and `..` first."""
    path = path_of(os, pattern, wide) if pattern else None
    if path is None or not data:
        return None
    folder, wanted = ntpath.split(path)
    if kind(os, folder) != DIRECTORY and folder.rstrip("\\").lower() != "c:":
        return fail(os, 3, invalid(os))
    rows = sorted(children(os, folder).values(), key=lambda row: row[0].lower())
    if len(folder.rstrip("\\")) > 2:
        rows = [(".", DIRECTORY, 0), ("..", DIRECTORY, 0), *rows]
    # `*.*` fits a name with no dot too, as it always has on Windows.
    wanted = "*" if wanted == "*.*" else wanted.lower().replace("[", "[[]")
    rows = [row for row in rows if fnmatchcase(row[0].lower(), wanted)]
    if not rows:
        return fail(os, FILE_NOT_FOUND, invalid(os))
    handle = os.handle()
    os.store.searches[handle] = rows
    os.store.walks[handle] = 0
    _find_data(os, data, rows[0], wide)
    return handle


both("FindFirstFile", 2)(lambda os, args, wide: _find_first(os, args[0], args[1], wide))
both("FindFirstFileEx", 6)(lambda os, args, wide: _find_first(os, args[0], args[2], wide))


@both("FindNextFile", 2)
def _find_next(os: Windows, args: list[Value], wide: bool) -> Value:
    # ponytail: a handle that is no search is "no more files", as it was before directories
    # were listed and as an existing test holds; Windows says error 6 there.
    rows = os.store.searches.get(args[0] or 0)
    if rows is None or not args[1]:
        return fail(os, 18)
    index = os.store.walks.get(args[0] or 0, 0) + 1
    os.store.walks[args[0] or 0] = index
    if index >= len(rows):
        return fail(os, 18)
    _find_data(os, args[1], rows[index], wide)
    return 1


@windows("AppPolicyGetProcessTerminationMethod", 2)
def _termination(os: Windows, args: list[Value]) -> Value:
    """An ordinary desktop program ends by ExitProcess (0), as Wine's kernelbase answers."""
    os.put(args[1], 0)
    return 0


# The registry. Its functions answer with the error itself, not through the last error.


def key_of(os: Windows, root: Value, sub: Value, wide: bool) -> str | None:
    base = ROOTS.get((root or 0) & 0xFFFFFFFF) or os.store.keys_open.get(root or 0)
    text = os.text(sub, wide) if sub else ""
    if base is None or text is None:
        return None
    return f"{base}\\{text}".rstrip("\\")


def key_there(os: Windows, name: str) -> bool:
    low = name.lower()
    known = (key.lower() for key in (*hide.REGISTRY, *os.store.keys))
    return any(key == low or key.startswith(low + "\\") for key in known) or marked(os, name)


def _open(os: Windows, name: str, out: Value) -> int:
    handle = os.handle()
    os.store.keys_open[handle] = name
    os.put(out, handle, os.word)
    return 0


def _open_key(os: Windows, args: list[Value], wide: bool) -> Value:
    name = key_of(os, args[0], args[1], wide)
    if name is None:
        return INVALID_HANDLE
    return _open(os, name, args[4]) if key_there(os, name) else FILE_NOT_FOUND


both("RegOpenKeyEx", 5)(_open_key)
both("RegOpenKey", 3)(lambda os, args, wide: _open_key(os, [*args[:2], 0, 0, args[2]], wide))


def _create_key(os: Windows, args: list[Value], wide: bool) -> Value:
    name = key_of(os, args[0], args[1], wide)
    if name is None:
        return INVALID_HANDLE
    os.put(args[8], 2 if key_there(os, name) else 1)  # opened an existing key, or made a new one
    os.store.keys.setdefault(name, {})
    return _open(os, name, args[7])


both("RegCreateKeyEx", 9)(_create_key)
both("RegCreateKey", 3)(
    lambda os, args, wide: _create_key(os, [*args[:2], 0, 0, 0, 0, 0, args[2], 0], wide)
)


def _value(os: Windows, key: str, name: str, wide: bool) -> tuple[int, bytes] | None:
    """A value's type and bytes: what the program stored, else what the machine is said to hold."""
    stored = {k.lower(): v for k, v in os.store.keys.get(key, {}).items()}.get(name.lower())
    if stored is not None:
        return stored
    known = {k.lower(): v for k, v in hide.REGISTRY.items()}.get(key.lower(), {})
    text = {k.lower(): v for k, v in known.items()}.get(name.lower())
    return None if text is None else (1, encoded(text, wide))


@both("RegQueryValueEx", 6)
def _query_value(os: Windows, args: list[Value], wide: bool) -> Value:
    handle, name, _, kind_out, data, size = args
    key = os.store.keys_open.get(handle or 0) or ROOTS.get((handle or 0) & 0xFFFFFFFF)
    text = os.text(name, wide) if name else ""
    if key is None or text is None:
        return INVALID_HANDLE
    found = _value(os, key, text, wide)
    if found is None:
        return FILE_NOT_FOUND
    room = number(os, size, 4) if data and size else 0
    os.put(kind_out, found[0])
    os.put(size, len(found[1]))
    if not data:
        return 0
    if room < len(found[1]):
        return MORE_DATA
    os.engine.write(data, found[1])
    return 0


@both("RegSetValueEx", 6)
def _set_value(os: Windows, args: list[Value], wide: bool) -> Value:
    handle, name, _, kind_in, data, size = args
    key = os.store.keys_open.get(handle or 0)
    text = os.text(name, wide) if name else ""
    if key is None or text is None or kind_in is None:
        return INVALID_HANDLE
    held = os.engine.read(data, min(size or 0, 0x10000)) if data else b""
    # ponytail: kept as the bytes given; a value set narrow and read wide is not converted.
    os.store.keys.setdefault(key, {})[text] = (kind_in, held)
    if key.lower().endswith(hide.STARTS):
        os.engine.emit("persistence", f"set {key}\\{text}: runs at each logon", "T1547.001")
    return 0


@both("RegDeleteValue", 2)
def _delete_value(os: Windows, args: list[Value], wide: bool) -> Value:
    key = os.store.keys_open.get(args[0] or 0)
    text = os.text(args[1], wide) if args[1] else ""
    if key is None or text is None:
        return INVALID_HANDLE
    return 0 if os.store.keys.get(key, {}).pop(text, None) is not None else FILE_NOT_FOUND


# Drives. The made-up machine has one: a fixed disk, C:.
# ponytail: no removable, network or second drives, and no mounted volume names; a
# table of drives in the profile when a sample's behaviour is seen to turn on them.

windows("GetLogicalDrives", 0)(lambda _os, _args: 0b100)


@both("GetLogicalDriveStrings", 2)
def _drive_strings(os: Windows, args: list[Value], wide: bool) -> Value:
    room, at = args
    if room is None:
        return None
    text = encoded("C:\\", wide) + encoded("", wide)
    size = 2 if wide else 1
    if not at or room < len(text) // size:
        return len(text) // size
    os.engine.write(at, text)
    return len(text) // size - 1


@both("GetDriveType", 1)
def _drive_type(os: Windows, args: list[Value], wide: bool) -> Value:
    """A fixed disk for C: (or no name, which means the current drive); else no such root."""
    path = path_of(os, args[0], wide) if args[0] else "C:\\"
    if path is None:
        return None
    return 3 if path[:2].upper() == "C:" else 1


@both("GetDiskFreeSpaceEx", 4)
def _free_space(os: Windows, args: list[Value], _wide: bool) -> Value:
    os.put(args[1], free_bytes(os), 8)
    os.put(args[2], DISK, 8)
    os.put(args[3], free_bytes(os), 8)
    return 1


@both("GetVolumeInformation", 8)
def _volume(os: Windows, args: list[Value], wide: bool) -> Value:
    _root, name_at, name_room, serial_at, longest_at, flags_at, system_at, system_room = args
    if name_at and name_room:
        os.engine.write(name_at, encoded("", wide))
    if system_at and (system_room or 0) >= 5:
        os.engine.write(system_at, encoded("NTFS", wide))
    os.put(serial_at, 0x1C2D3E4F)
    os.put(longest_at, 255)
    os.put(flags_at, 0x03E700FF)
    return 1


# The shell's folders by number. The low byte is the folder; higher bits ask that it be
# made, which changes nothing here.


def _folder(os: Windows, number: Value, at: Value, wide: bool) -> bool:
    path = None if number is None else hide.FOLDERS.get(number & 0xFF)
    if path is None or not at:
        return False
    os.engine.write(at, encoded(path, wide))
    return True


@both("SHGetFolderPath", 5)
def _shell_folder(os: Windows, args: list[Value], wide: bool) -> Value:
    return 0 if _folder(os, args[1], args[4], wide) else 0x80070057


@windows("SHGetKnownFolderPath", 4)
def _known_folder(os: Windows, args: list[Value]) -> Value:
    """A folder by its identifier, as wide text the caller frees. One nobody knows is
    "file not found" as an HRESULT and leaves NULL (Wine's `dlls/shell32/shellpath.c`)."""
    identifier, _flags, _token, out = args
    if not identifier or not out:
        return 0x80070057
    key = str(uuid.UUID(bytes_le=bytes(os.engine.read(identifier, 16))))
    path = hide.KNOWN_FOLDERS.get(key)
    if path is None:
        os.put(out, 0, os.word)
        return 0x80070002
    at = os.allocate(2 * len(path) + 2)
    os.engine.write(at, encoded(path, True))
    os.put(out, at, os.word)
    return 0


@both("SHGetSpecialFolderPath", 4)
def _special_folder(os: Windows, args: list[Value], wide: bool) -> Value:
    return int(_folder(os, args[2], args[1], wide))


# The shell's path functions (shlwapi, kernelbase): text only, worked out as Wine's
# dlls/kernelbase/path.c does and held to its tests in tests/unit/test_wine_parity.py.


def _extension(path: str) -> int:
    """Where the extension starts: the last dot with no backslash or space after it."""
    last = len(path)
    for index, character in enumerate(path):
        if character in "\\ ":
            last = len(path)
        elif character == ".":
            last = index
    return last


def _file_name(path: str) -> int:
    """Where the file's name starts: after the last separator that something follows."""
    last = 0
    for index, character in enumerate(path[:-1]):
        if character in "\\/:" and path[index + 1] not in "\\/":
            last = index + 1
    return last


def _root_end(path: str) -> int | None:
    """Where the path goes on after its drive or its server and share; nothing with neither."""
    if path.startswith("\\\\"):
        share = path.find("\\", 2)
        rest = path.find("\\", share + 1) if share >= 0 else -1
        return rest + 1 if rest >= 0 else None
    return 3 if path[1:3] == ":\\" else None


def _relative(path: str) -> bool:
    return not path or not (path[0] == "\\" or path[1:2] == ":")


def _is_root(path: str) -> bool:
    if path.startswith("\\\\"):
        return path.count("\\", 2) <= 1 and not path.endswith("\\")
    return path == "\\" or (len(path) == 3 and path[1:] == ":\\")


def _without_file(path: str) -> str:
    start = len(path) - len(path.lstrip("\\")) if path[:1] == "\\" else 0
    index = min(start, 2)
    spec = index
    while index < len(path):
        if path[index] == "\\":
            spec = index
        elif path[index] == ":":
            index += 1
            spec = index + (path[index : index + 1] == "\\")
        index += 1
    return path[:spec]


def _combined(folder: str | None, file: str | None) -> str | None:
    """`file` under `folder`, tidied; nothing when neither is given."""
    if not folder and file is None:
        return None
    if not file:
        joined = folder or ""
    elif not folder or not _relative(file):
        whole = not folder or file[0] != "\\" or file.startswith("\\\\")
        joined = file if whole else folder[: _root_end(folder) or 0].rstrip("\\") + file
    else:
        joined = folder.rstrip("\\") + "\\" + file
    # ponytail: Python's tidying of dots and doubled separators, which also turns a
    # forward slash into a backslash; Windows leaves a forward slash alone.
    return ntpath.normpath(joined) if joined else "\\"


def _pointing(
    index_of: Callable[[str], int | None],
) -> Callable[[Windows, list[Value], bool], Value]:
    """A model of a function that answers with a place inside the path it was given."""

    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        if not args[0]:
            return args[0]
        path = os.text(args[0], wide)
        index = None if path is None else index_of(path)
        return None if path is None else 0 if index is None else args[0] + index * (1 + wide)

    return model


def _rewriting(
    change: Callable[[str], str], answer: Callable[[int, str, str, bool], int]
) -> Callable[[Windows, list[Value], bool], Value]:
    """A model of a function that changes the path it was given where it lies."""

    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        if not args[0]:
            return 0
        path = os.text(args[0], wide)
        if path is None:
            return None
        new = change(path)
        if new != path:
            os.engine.write(args[0], encoded(new, wide))
        return answer(args[0], path, new, wide)

    return model


def _end(at: int, _old: str, new: str, wide: bool) -> int:
    return at + len(new) * (1 + wide)


both("PathFindExtension", 1)(_pointing(_extension))
both("PathFindFileName", 1)(_pointing(_file_name))
both("PathSkipRoot", 1)(_pointing(_root_end))
both("PathRemoveFileSpec", 1)(
    _rewriting(_without_file, lambda _at, old, new, _wide: int(old != new))
)
both("PathRemoveExtension", 1)(_rewriting(lambda path: path[: _extension(path)], lambda *_: 0))
both("PathStripPath", 1)(_rewriting(lambda path: path[_file_name(path) :], lambda *_: 0))
both("PathAddBackslash", 1)(
    _rewriting(lambda path: path + "\\" if path and path[-1] != "\\" else path, _end)
)
both("PathRemoveBackslash", 1)(
    _rewriting(
        lambda path: path[:-1] if path.endswith("\\") and not _is_root(path) else path,
        lambda at, _old, new, wide: at + max(len(new) - 1, 0) * (1 + wide),
    )
)


def _asked(name: str, answer: Callable[[str], bool], missing: bool = False) -> None:
    """A model of a yes-or-no question about a path; `missing` answers for no path at all."""

    def model(os: Windows, args: list[Value], wide: bool) -> Value:
        path = os.text(args[0], wide) if args[0] else None
        return int(missing) if not args[0] else None if path is None else int(answer(path))

    both(name, 1)(model)


_asked("PathIsRelative", _relative, missing=True)
_asked("PathIsRoot", _is_root)
_asked("PathIsUNC", lambda path: path.startswith("\\\\"))


@both("PathCombine", 3)
def _path_combine(os: Windows, args: list[Value], wide: bool) -> Value:
    to, *parts = args
    if not to:
        return 0
    texts = [os.text(at, wide) if at else None for at in parts]
    if any(at and text is None for at, text in zip(parts, texts, strict=True)):
        return None
    joined = _combined(*texts)
    os.engine.write(to, encoded(joined or "", wide))
    return to if joined is not None else 0


@both("PathAppend", 2)
def _path_append(os: Windows, args: list[Value], wide: bool) -> Value:
    if not args[0] or not args[1]:
        return 0
    path, more = (os.text(at, wide) for at in args)
    if path is None or more is None:
        return None
    joined = _combined(path, more if more.startswith("\\\\") else more.lstrip("\\"))
    os.engine.write(args[0], encoded(joined or "", wide))
    return 1


@both("PathMatchSpec", 2)
def _path_matches(os: Windows, args: list[Value], wide: bool) -> Value:
    """Whether a name fits any of the patterns between semicolons, in any case."""
    name, patterns = (os.text(at, wide) if at else None for at in args)
    if name is None or patterns is None:
        return 0 if 0 in args else None
    # Spaces before a pattern are passed over; a bracket is a plain character here.
    wanted = [pattern.lstrip(" ").upper().replace("[", "[[]") for pattern in patterns.split(";")]
    return int(any(fnmatchcase(name.upper(), pattern) for pattern in wanted))


def _found(os: Windows, at: Value, wide: bool) -> Value:
    from ouroboros.emulation.os.process import LIBRARY

    return LIBRARY["GetFileAttributesW" if wide else "GetFileAttributesA"][1](os, [at])


@both("PathFileExists", 1)
def _path_exists(os: Windows, args: list[Value], wide: bool) -> Value:
    found = _found(os, args[0], wide) if args[0] else 0xFFFFFFFF
    return None if found is None else int(found & 0xFFFFFFFF != 0xFFFFFFFF)


@both("PathIsDirectory", 1)
def _path_is_folder(os: Windows, args: list[Value], wide: bool) -> Value:
    found = _found(os, args[0], wide) if args[0] else 0xFFFFFFFF
    return None if found is None else int(found & 0xFFFFFFFF != 0xFFFFFFFF and bool(found & 0x10))


@both("SetFileAttributes", 2)
def _set_attributes(os: Windows, args: list[Value], wide: bool) -> Value:
    """Kept for a file that is there, error 2 for one that is not."""
    path = path_of(os, args[0], wide) if args[0] else None
    if path is None or args[1] is None:
        return None
    if not kind(os, path):
        return fail(os, FILE_NOT_FOUND)
    os.store.attributes[path.lower().rstrip("\\")] = args[1] & 0xFFFF
    return 1


@both("GetFileAttributesEx", 3)
def _attributes_ex(os: Windows, args: list[Value], wide: bool) -> Value:
    """WIN32_FILE_ATTRIBUTE_DATA: attributes, three times, the size's high and low halves."""
    path = path_of(os, args[0], wide) if args[0] else None
    if path is None or not args[2]:
        return None
    found = attributes(os, path)
    if not found:
        return fail(os, FILE_NOT_FOUND)
    size = size_of(os, path.lower())
    os.engine.write(args[2], struct.pack("<I3Q2I", found, MADE, MADE, MADE, size >> 32, size))
    return 1


@windows("SetEndOfFile", 1)
def _set_end(os: Windows, args: list[Value]) -> Value:
    """The file ends where its handle now stands: cut there, or filled with zeros up to it."""
    entry = os.store.opened.get(args[0] or 0)
    if entry is None:
        return fail(os, INVALID_HANDLE)
    low, position = entry
    if position <= LARGEST:
        file = os.store.files.setdefault(low, bytearray(read_at(os, low, 0, LARGEST)))
        file[position:] = bytes(max(0, position - len(file)))
    return 1


@windows("GetFileTime", 4)
def _file_time(os: Windows, args: list[Value]) -> Value:
    """Made, last read and last written: every file has the one fixed time (see `MADE`)."""
    if (args[0] or 0) not in os.store.opened:
        return None if args[0] is None else fail(os, INVALID_HANDLE)
    for at in args[1:]:
        os.put(at, MADE, 8)
    return 1


@both("GetTempFileName", 4)
def _temporary(os: Windows, args: list[Value], wide: bool) -> Value:
    """A name for a temporary file in a folder that exists; with no number given, one is
    found that is free and the empty file is made (Wine: dlls/kernelbase/file.c)."""
    folder_at, prefix_at, unique, to = args
    if unique is None or None in (folder_at, prefix_at, to):
        return None
    folder = path_of(os, folder_at, wide) if folder_at else None
    if folder is None or not to:
        return fail(os, 87)
    if kind(os, folder) != DIRECTORY:
        return fail(os, 267)  # not a directory
    start = folder.rstrip("\\") + "\\" + ((os.text(prefix_at, wide) or "")[:3] if prefix_at else "")
    unique &= 0xFFFF
    if not unique:
        # ponytail: the first free number from 1, where Windows starts from its tick count.
        unique = next(n for n in range(1, 0x10000) if not kind(os, f"{start}{n:X}.tmp"))
        os.store.files[f"{start}{unique:X}.tmp".lower()] = bytearray()
    os.engine.write(to, encoded(f"{start}{unique:X}.tmp", wide))
    return unique


# The C runtime's streams (`FILE *`), on the same made-up disk as handles. A stream is a
# block of the program's own memory, so its pointer is real, kept with [path, position,
# end met]. Checked against Wine's dlls/msvcrt/file.c.
# ponytail: every stream is binary; text mode's line-end translation and buffering
# (`ungetc`, `setvbuf`) are not modelled. Add them when a sample reads text by line ends.
def _stream_open(os: Windows, args: list[Value], wide: bool) -> Value:
    path, mode = path_of(os, args[0], wide), os.text(args[1], wide)
    if path is None or mode is None:
        return None
    how = mode.lstrip(" ")[:1].lower()
    low, exists = path.lower(), kind(os, path) == ARCHIVE
    if how not in ("r", "w", "a") or (how == "r" and not exists):
        return 0
    if how == "w" or not exists:
        os.store.files[low] = bytearray()
    stream = os.allocate(48)
    os.store.opened[stream] = [low, size_of(os, low) if how == "a" else 0, False]
    return stream


windows("fopen", 2)(lambda os, args: _stream_open(os, args, False))
windows("_wfopen", 2)(lambda os, args: _stream_open(os, args, True))


@windows("fclose", 1)
def _stream_close(os: Windows, args: list[Value]) -> Value:
    return 0 if os.store.opened.pop(args[0] or 0, None) else 0xFFFFFFFF


@windows("fread", 4)
def _stream_read(os: Windows, args: list[Value]) -> Value:
    buffer, size, count, stream = args
    entry = os.store.opened.get(stream or 0)
    if entry is None or buffer is None or size is None or count is None:
        return None
    if not size or not count:
        return 0
    data = read_at(os, entry[0], entry[1], min(size * count, LARGEST))
    os.engine.write(buffer, data)
    entry[1] += len(data)
    entry[2] = len(data) < size * count
    return len(data) // size  # whole items only


@windows("fwrite", 4)
def _stream_write(os: Windows, args: list[Value]) -> Value:
    buffer, size, count, stream = args
    entry = os.store.opened.get(stream or 0)
    if entry is None or size is None or count is None:
        return None
    _write_file(os, [stream, buffer, size * count, 0, 0])
    return count if size else 0


@windows("fseek", 3)
def _stream_seek(os: Windows, args: list[Value]) -> Value:
    stream, distance, method = args
    entry = os.store.opened.get(stream or 0)
    if entry is None or distance is None:
        return None
    if _seek(os, stream, _signed(distance & 0xFFFFFFFF, 32), method) is None:
        return 0xFFFFFFFF
    entry[2] = False
    return 0


@windows("ftell", 1)
def _stream_tell(os: Windows, args: list[Value]) -> Value:
    entry = os.store.opened.get(args[0] or 0)
    return None if entry is None else entry[1]


@windows("rewind", 1)
def _stream_rewind(os: Windows, args: list[Value]) -> Value:
    return _stream_seek(os, [args[0], 0, 0])


@windows("feof", 1)
def _stream_ended(os: Windows, args: list[Value]) -> Value:
    entry = os.store.opened.get(args[0] or 0)
    return None if entry is None else int(entry[2])


@windows("fgets", 3)
def _stream_line(os: Windows, args: list[Value]) -> Value:
    buffer, room, stream = args
    entry = os.store.opened.get(stream or 0)
    if entry is None or buffer is None or room is None:
        return None
    data = read_at(os, entry[0], entry[1], max(room - 1, 0))
    line = data[: data.find(b"\n") + 1] or data
    entry[1] += len(line)
    entry[2] = not line
    if not line:
        return 0
    os.engine.write(buffer, line + b"\0")
    return buffer


@windows("fprintf", 2)
def _stream_prints(os: Windows, args: list[Value]) -> Value:
    """Text formatted into a stream; one that is not a file here (the console) takes it too."""
    template = os.text(args[1], False)
    if args[0] is None or template is None:
        return None
    places = iter(range(2, 256))
    text = printf.render(
        template,
        lambda: os.argument(next(places)),
        lambda at, unit: (
            None
            if (found := os.text(at, unit == 2)) is None
            else found.encode("utf-16-le" if unit == 2 else "cp1252", "replace")
        ),
        word=os.word,
        windows=True,
        wide=False,
    )
    if text is None:
        return None
    data = text.encode("cp1252", "replace")
    if args[0] in os.store.opened:
        at = os.allocate(len(data) + 1)
        os.engine.write(at, data)
        _write_file(os, [args[0], at, len(data), 0, 0])
        os.release(at)
    return len(data)


@windows("fputs", 2)
def _stream_text(os: Windows, args: list[Value]) -> Value:
    text = os.text(args[0], False)
    if text is None or (args[1] or 0) not in os.store.opened:
        return None
    _write_file(os, [args[1], args[0], len(text), 0, 0])
    return 0
