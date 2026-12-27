"""Resources: data a program keeps in its own file, found by type, then name, then language.

Checked against Wine's `dlls/ntdll/resource.c` and `dlls/kernelbase/loader.c`.
"""

from __future__ import annotations

from ouroboros.emulation.os.windows.declare import both, fail, windows
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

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
