"""A machine kept in a file is read again, and a stranger's file can do nothing."""

from __future__ import annotations

import pickle
from collections.abc import Callable
from pathlib import Path

import pytest
from test_engine import machine

from ouroboros.emulation import keep
from ouroboros.emulation.os import Process
from ouroboros.emulation.os.descriptors import Open
from ouroboros.emulation.os.windows.model import Windows


def naming(module: str, name: str, *words: str) -> bytes:
    """A file of protocol 4 that names something and calls it with a list of words."""

    def text(one: str) -> bytes:
        return b"\x8c" + bytes([len(one)]) + one.encode()

    listed = b"](" + b"".join(text(one) for one in words) + b"e"
    return b"\x80\x04" + text(module) + text(name) + b"\x93" + listed + b"\x85R."


@pytest.mark.parametrize(
    ("module", "name"),
    [
        # A name with a dot leads through a module of ours to what that imports.
        ("ouroboros.loaders.clang", "subprocess.Popen"),
        ("ouroboros.emulation.engine", "Event.__class__"),
        # These are ours, and a machine holds neither.
        ("ouroboros.db.program", "ProgramDB"),
        ("ouroboros.emulation.engine", "Engine"),
        ("builtins", "print"),
    ],
)
def test_a_file_names_nothing_but_what_a_machine_holds(
    tmp_path: Path, module: str, name: str
) -> None:
    engine, process, _entry = machine(tmp_path, "emu-elf-x86_64/decode.O1")
    file, made = tmp_path / "strange", tmp_path / "made"
    file.write_bytes(naming(module, name, "touch", str(made)))
    with pytest.raises(pickle.UnpicklingError, match="may not name"):
        keep.read(engine, process, file)
    assert not made.exists()


def unix_things(process: Process) -> None:
    """Has a Unix program open one thing of every kind there is."""
    at = process.allocate(0x100)
    for name in (b"/dev/null", b"/tmp", b"/etc/hostname"):
        process.engine.write(at, name + b"\0")
        assert process.services["open"](process, [at, 0, 0])
    calls = {"pipe": 2, "socket": 3, "eventfd": 2, "timerfd_create": 2, "epoll_create": 1}
    for name, count in (calls | {"inotify_init": 0}).items():
        assert process.services[name](process, [at] * count) is not None
    opened = {type(one) for one in process.files.open.values()}
    assert opened == set(Open.__subclasses__())


def windows_things(process: Windows) -> None:
    """Has a Windows program make a key and a hash."""
    at = process.allocate(0x100)

    def ask(name: str, *given: int) -> None:
        assert process.functions[name][1](process, list(given)) == 0

    def handle(place: int) -> int:
        return int.from_bytes(process.engine.read(place, 8), "little")

    for name, call, more in (
        ("AES", "BCryptGenerateSymmetricKey", (0, 0, at + 0x80, 16, 0)),
        ("SHA256", "BCryptCreateHash", (0, 0, 0, 0, 0)),
    ):
        process.engine.write(at + 0x40, (name + "\0").encode("utf-16-le"))
        ask("BCryptOpenAlgorithmProvider", at, at + 0x40, 0, 0)
        ask(call, handle(at), at + 8, *more)
    made = {type(one).__name__ for one in process.store.crypto.values()}
    assert made == {"Provider", "Key", "Hash"}


@pytest.mark.parametrize(
    ("binary", "things", "ends"),
    [
        ("emu-elf-x86_64/decode.O1", unix_things, "the program exited with 0"),
        ("emu-macho-arm64/machtrap.O1", unix_things, "main returned 0"),
        ("emu-pe-x86_64/winapi.O1.exe", windows_things, "the program exited with 0"),
    ],
)
def test_a_machine_is_read_again_with_all_it_holds(
    tmp_path: Path, binary: str, things: Callable[..., None], ends: str
) -> None:
    (tmp_path / "later").mkdir()
    engine, process, entry = machine(tmp_path, binary)
    things(process)
    engine.checkpoint(entry)
    assert engine.start(entry, steps=900_000) == ends
    file = tmp_path / "machine"
    assert keep.write(engine, process, file) == 0

    later, process, _entry = machine(tmp_path / "later", binary)
    assert keep.read(later, process, file) == entry
    assert later.start(entry, steps=900_000) == ends
    assert later.events == engine.events
