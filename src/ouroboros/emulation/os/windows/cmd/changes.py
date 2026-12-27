"""What commands do to the made-up machine: the things themselves, for every reader. `reg`,
PowerShell and a script each set a registry value through `set_value`.

The registry, services, the process list and shadow copies are changed where a model reads
them back. What has no model (a task, an account, a boot setting) is noted in the store, so
a later command that asks finds it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase

from lark import Token, Transformer, v_args
from lark.exceptions import LarkError

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.core.grammar import Grammar
from ouroboros.emulation.os.windows.cmd.command import read
from ouroboros.emulation.os.windows.declare import encoded
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.os.windows.network import NO_SERVICE, STOPPED

ROOTS = {
    "hkey_current_user": "HKCU", "hkcu": "HKCU", "hkey_local_machine": "HKLM", "hklm": "HKLM",
    "hkey_classes_root": "HKCR", "hkcr": "HKCR", "hkey_users": "HKU", "hku": "HKU",
}  # fmt: skip
REG_SZ, REG_DWORD = 1, 4
# A value's type as `reg` and the script host name it, and as PowerShell does.
TYPES = {
    "reg_sz": 1, "reg_expand_sz": 2, "reg_binary": 3, "reg_dword": 4, "reg_multi_sz": 7,
    "string": 1, "expandstring": 2, "binary": 3, "dword": 4, "multistring": 7,
}  # fmt: skip


@dataclass(frozen=True)
class Key:
    """A registry key: its root in short, the keys under it, and whether it was written
    with a backslash at its end (the script host's way to mean the key's own value)."""

    root: str
    parts: tuple[str, ...] = ()
    ended: bool = False

    @property
    def text(self) -> str:
        return "\\".join((self.root, *self.parts))

    def parted(self) -> tuple[Key, str]:
        """The key as the key above it and its last name: a value's key and the value."""
        return Key(self.root, self.parts[:-1]), "".join(self.parts[-1:])


@v_args(inline=True)
class _Keyed(Transformer[Token, "Key | None"]):
    def start(self, root: Token, *parts: Token | None) -> Key | None:
        short = ROOTS.get(root.lower())
        named = tuple(str(one) for one in parts if one is not None)
        return None if short is None else Key(short, named, parts[-1:] == (None,))


# A key as `reg` writes it (`HKCU\Software\x`), as PowerShell does (`HKCU:\Software\x`,
# `Registry::HKEY_USERS\x`) and as the script host does.
_KEY = Grammar(
    r"""
    start: _PROVIDER? ROOT _DRIVE? (_SEP [PART])*
    _PROVIDER.2: "registry::"i
    ROOT: /[^\\:]+/
    _DRIVE: ":"
    _SEP: "\\"
    PART: /[^\\]+/
    """,
    transformer=_Keyed(),
)


def key_of(written: str) -> Key | None:
    """The registry key `written` names, or nothing when it names none."""
    try:
        return _KEY.parse(written)
    except LarkError:
        return None


def note(os: Windows, kind: str, name: str, said: str) -> None:
    """Keep what a command made or changed that has no model of its own."""
    os.store.made.setdefault(kind, {})[name] = said


def noted(os: Windows, kind: str) -> dict[str, str]:
    """What commands have made of one kind, without making a place for it."""
    return os.store.made.get(kind, {})


def make_key(os: Windows, key: Key) -> None:
    os.store.keys.setdefault(key.text, {})


def set_value(os: Windows, key: Key, name: str, kind: int = REG_SZ, data: str = "") -> int:
    """Set a registry value, and give the exit code `reg add` would. A value of a key that
    starts programs at logon is persistence, and the command it holds is said."""
    values = os.store.keys.setdefault(key.text, {})
    try:
        held = int(data, 0).to_bytes(4, "little") if kind == REG_DWORD else encoded(data, True)
    except (ValueError, OverflowError):
        return 1
    # ponytail: text is kept wide, as the registry holds it; a narrow read gets it wide.
    values[name] = (kind, held)
    if key.text.lower().endswith(hide.STARTS):
        os.engine.emit("persistence", f"set {key.text}\\{name}: runs at each logon", "T1547.001")
        read(os, data)
    return 0


def delete_value(os: Windows, key: Key, name: str) -> None:
    os.store.keys.get(key.text, {}).pop(name, None)


def delete_key(os: Windows, key: Key) -> None:
    """Delete a key and every key under it."""
    under = key.text.lower() + "\\"
    for held in [one for one in os.store.keys if (one.lower() + "\\").startswith(under)]:
        del os.store.keys[held]


def make_service(os: Windows, name: str, said: str) -> None:
    os.store.service_states.setdefault(name, STOPPED)
    note(os, "service", name, said)


def set_service(os: Windows, name: str, state: int | None) -> int:
    """Start or stop a service (its new state) or delete it (no state), and give the code
    `sc` would."""
    states = os.store.service_states
    if name not in states:
        return NO_SERVICE
    if state is None:
        del states[name]
    else:
        states[name] = state
    return 0


def end_processes(os: Windows, images: Iterable[str] = (), pids: Iterable[str] = ()) -> int:
    """End the made-up machine's processes of these image names (`*` and `?` are followed)
    and these numbers, and give the exit code `taskkill` would."""
    patterns, numbers = [one.lower() for one in images], {*pids}
    ended = {
        name.lower()
        for pid, _, _, name in hide.PROCESSES[2:]
        if str(pid) in numbers or any(fnmatchcase(name.lower(), one) for one in patterns)
    }
    os.store.ended |= ended
    return 0 if ended else 128


def delete_shadows(os: Windows) -> None:
    note(os, "shadow copies", "all", "deleted")
