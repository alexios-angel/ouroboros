"""The emulator engine: memory, processor, hooks, snapshots, and Linux programs on it.

Every program here is a harmless fixture written for this repo; none is run on
the machine, only interpreted.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ouroboros.__main__ import main
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.emulation.engine import CODE, WRITES, Engine
from ouroboros.emulation.memory import EXECUTE, READ, WRITE, Fault, Memory
from ouroboros.emulation.os import SYSTEMS, Process

CORPUS = Path(__file__).parents[1] / "corpus"


def test_memory_refuses_what_a_region_does_not_allow() -> None:
    memory = Memory()
    memory.map(0x1000, 0x1000, READ, "constants", lambda address, size: b"\x07" * size)
    assert memory.read(0x1FFE, 2) == b"\x07\x07"
    with pytest.raises(Fault, match="write of protected"):
        memory.write(0x1000, b"x")
    with pytest.raises(Fault, match="read of unmapped"):
        memory.read(0x3000, 1)
    with pytest.raises(Fault, match="fetch of protected"):
        memory.read(0x1000, 1, EXECUTE)
    with pytest.raises(ValueError):
        memory.map(0x1800, 0x1000, READ, "overlap")


def test_memory_snapshot_keeps_what_was_there() -> None:
    memory = Memory()
    memory.map(0x1000, 0x2000, READ | WRITE, "data")
    memory.write(0x1FFE, b"abcd")  # across two pages
    saved = memory.snapshot()
    memory.write(0x1FFF, b"ZZ")
    assert memory.read(0x1FFE, 4) == b"aZZd"
    memory.restore(saved)
    assert memory.read(0x1FFE, 4) == b"abcd"


def machine(tmp_path: Path, binary: str) -> tuple[Engine, Process, int]:
    copy = tmp_path / Path(binary).name
    shutil.copy(CORPUS / binary, copy)
    assert main(["analyze", str(copy)]) == 0
    engine = Engine(Analysis(ProgramDB(tmp_path / (copy.name + ".ouro"))))
    system = SYSTEMS[engine.analysis.program.meta("os")](engine)
    return engine, system, system.load()


def told(engine: Engine, kind: str) -> list[str]:
    return [event.detail for event in engine.events if event.kind == kind]


@pytest.mark.parametrize("binary", ["emu-elf-x86_64/decode.O1", "emu-elf-i386/decode.O1"])
def test_a_decoded_string_is_reported(tmp_path: Path, binary: str) -> None:
    engine, _, entry = machine(tmp_path, binary)
    assert engine.start(entry, steps=20_000) == "the program exited with 0"
    assert told(engine, "system call")[0] == 'write(1, "hello from the table\\n", 0x15) = 0x15'
    (decoded,) = [event for event in engine.events if event.kind == "decoded text"]
    assert "'hello from the table'" in decoded.detail
    assert decoded.technique == "T1140"
    # The file holds the text nowhere, so only following the code finds it.
    assert b"hello from" not in (CORPUS / binary).read_bytes()


@pytest.mark.parametrize(
    "binary", ["unpack-elf-x86_64/selfdecode.O1", "unpack-elf-aarch64/selfdecode.O1"]
)
def test_code_the_program_wrote_is_followed_and_reported(tmp_path: Path, binary: str) -> None:
    engine, _, entry = machine(tmp_path, binary)
    # The hidden function adds 0x2a to main's first argument, which is 1.
    assert engine.start(entry, steps=20_000) == "main returned 0x2b"
    assert len(told(engine, "ran written memory")) == 1
    assert ".bss, which is not executable" in told(engine, "ran data")[0]


def test_strict_stops_where_hardware_would(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "unpack-elf-x86_64/selfdecode.O1")
    engine.strict = True
    assert engine.start(entry, steps=20_000).startswith("fetch of protected memory")


@pytest.mark.parametrize("binary", ["os-elf-x86_64/rawsys.O1", "os-elf-aarch64/rawsys.O1"])
def test_system_calls_are_answered_by_models(tmp_path: Path, binary: str) -> None:
    engine, _, entry = machine(tmp_path, binary)
    engine.start(entry, steps=20_000)
    calls = told(engine, "system call")
    assert calls[:3] == [
        'write(1, "hello\\n", 6) = 6',
        "getpid() = 0x3e8",
        "service 0x1f3: no name",
    ]


def test_a_run_repeats_and_a_snapshot_returns_to_it(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "emu-elf-x86_64/decode.O1")
    saved = engine.snapshot()
    engine.start(entry, steps=20_000)
    first = [(event.step, event.address, event.kind, event.detail) for event in engine.events]
    engine.restore(saved)
    engine.events.clear()
    engine.start(entry, steps=20_000)
    assert [(e.step, e.address, e.kind, e.detail) for e in engine.events] == first


def test_hooks_see_code_and_writes_and_can_be_removed(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "emu-elf-x86_64/decode.O1")
    seen: list[int] = []
    written: list[int] = []
    hook = engine.hook_add(CODE, lambda _engine, address: seen.append(address))
    engine.hook_add(WRITES, lambda _engine, address, _data: written.append(address))
    engine.start(entry, steps=40)
    assert seen[0] == entry and written
    engine.hook_del(hook)
    count = len(seen)
    engine.start(engine.cpu.pc, steps=40)
    assert len(seen) == count


def test_the_command_prints_the_timeline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / "decode"
    shutil.copy(CORPUS / "emu-elf-i386/decode.O1", copy)
    assert main(["emulate", str(copy), "--only", "decoded text"]) == 0
    assert "decoded text: " in capsys.readouterr().out


def test_a_windows_program_runs_from_its_entry_and_reads_its_blocks(tmp_path: Path) -> None:
    engine, _, entry = machine(tmp_path, "os-pe-x86_64/winblock.O1.exe")
    # Its main adds one for each of: a process block, an image base, a process id, and a
    # major version of 6 or more, each read from the blocks with no library call.
    assert engine.start(entry, steps=50_000) == "the program exited with 4"
    assert any(call.startswith("_initterm(") for call in told(engine, "library call"))


@pytest.mark.parametrize("binary", ["macho-x86_64/basic.O1", "macho-arm64/basic.O1"])
def test_a_macos_program_starts_at_main(tmp_path: Path, binary: str) -> None:
    engine, _, entry = machine(tmp_path, binary)
    assert engine.start(entry, steps=50_000) == "main returned 0"
    assert "printf(...) = nobody knows (no model)" in told(engine, "library call")


def test_every_system_shares_one_process_model() -> None:
    assert set(SYSTEMS) == {"linux", "windows", "macos"}
    assert all(issubclass(system, Process) for system in SYSTEMS.values())
