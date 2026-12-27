"""The registry a Windows program is shown, and what it does to it.

Nothing here touches the host: what a program writes is kept in `Windows.store`, and what
exists beyond that is a short list in `hide.py`. These functions answer with the error
itself, not through the last error.

Return values, error codes and what is written were checked against Wine's
`dlls/kernelbase/registry.c`; none of its code is used.
"""

from __future__ import annotations

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.windows.declare import both, encoded, number
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.os.windows.winfs import FILE_NOT_FOUND, INVALID_HANDLE, MORE_DATA, marked
from ouroboros.emulation.vm import Value

ROOTS = {0x80000000: "HKCR", 0x80000001: "HKCU", 0x80000002: "HKLM", 0x80000003: "HKU"}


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
