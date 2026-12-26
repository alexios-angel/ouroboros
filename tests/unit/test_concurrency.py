"""Programs made of several threads and processes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from tests.support import CORPUS, analysed

from ouroboros.__main__ import main as ouro
from ouroboros.db.program import ProgramDB
from ouroboros.emulation.threads import Threads
from ouroboros.passes.pcode.shared import STARTS, UNGUARDED

FOLDERS = ("mt-elf-x86_64", "mt-elf-aarch64")


def built(tmp_path: Path, folder: str, name: str, capsys) -> tuple[str, Path]:
    """Decompile one fixture through the command line; its C and its project file."""
    scratch = tmp_path / folder
    scratch.mkdir(parents=True, exist_ok=True)
    binary = scratch / name
    shutil.copy(CORPUS / folder / f"{name}.O1", binary)
    assert ouro(["decompile", str(binary), "-o", str(scratch / "out.c")]) == 0
    capsys.readouterr()
    return (scratch / "out.c").read_text(), binary


def findings(binary: Path) -> list[tuple[str, str]]:
    with ProgramDB(binary.with_name(binary.name + ".ouro")) as program:
        return [(kind, detail) for _, kind, detail in program.findings()]


def test_thread_starts_are_roots(tmp_path: Path) -> None:
    # Both creator calls are found, the second through a register set in an earlier block.
    for folder in FOLDERS:
        (tmp_path / folder).mkdir()
        with analysed(tmp_path / folder, CORPUS / folder / "threads.O1") as analysis:
            program = analysis.program
            worker = program.function_named("worker")
            assert worker is not None
            rows = list(program.execute("SELECT function, kind FROM roots"))
            assert rows == [(worker.entry, "thread")] * 2, folder


def test_atomic_operations_are_c11_calls(tmp_path: Path, capsys) -> None:
    for folder in FOLDERS:
        text, binary = built(tmp_path, folder, "atomic", capsys)
        assert "atomic_fetch_add(&hits, param_1);" in text, folder
        # A function by itself does not have the declaration that says so.
        with ProgramDB(binary.with_name(binary.name + ".ouro")) as program:
            texts = [program.output(function.entry, "c") for function in program.functions()]
        call = "atomic_fetch_add((_Atomic uint64_t *)&hits, param_1);"
        assert any(call in text for text in texts if text), folder
        assert "atomic_compare_exchange_strong(&owner, &(uint64_t){0}, param_1);" in text, folder
        assert "atomic_exchange(&owner, param_1);" in text, folder
        assert "_Atomic uint64_t hits; /* shared by main, worker */" in text, folder


def test_shared_globals_say_how_they_are_guarded(tmp_path: Path, capsys) -> None:
    for folder in FOLDERS:
        locked, guarded = built(tmp_path, folder, "locked", capsys)
        assert "uint64_t balance; /* shared by main, deposit; guarded by balance_lock" in locked
        assert UNGUARDED not in [kind for kind, _ in findings(guarded)], folder
        racy, bare = built(tmp_path, folder, "threads", capsys)
        assert (
            "volatile uint64_t total; /* shared by main, worker; written without a lock */" in racy
        )
        assert (UNGUARDED, "total, reached from main, worker") in findings(bare), folder


def test_thread_local_variables_are_named(tmp_path: Path, capsys) -> None:
    for folder in FOLDERS:
        text, _ = built(tmp_path, folder, "tls", capsys)
        assert "\n_Thread_local uint64_t mine = 3;\n" in text, folder
        assert "volatile" not in text, "one copy per thread is not shared"


def test_fork_sides_and_started_program(tmp_path: Path, capsys) -> None:
    for folder in FOLDERS:
        text, binary = built(tmp_path, folder, "forked", capsys)
        child, parent = text.index("/* in the child process */"), text.index("/* in the parent")
        assert child < text.index("execl(", child) < parent, folder
        assert (STARTS, "/bin/true") in findings(binary), folder


def test_threads_replay_to_the_same_memory(tmp_path: Path) -> None:
    for folder in FOLDERS:
        (tmp_path / folder).mkdir()
        with analysed(tmp_path / folder, CORPUS / folder / "threads.O1") as analysis:
            program = analysis.program
            total = program.symbol_named("total").address
            runs = []
            for _ in range(2):
                threads = Threads(analysis)
                first = threads.start(program.function_named("main").entry)
                ended = threads.run()
                steps = [thread.steps for thread in threads.threads]
                runs.append((ended, steps, first.read_memory(total, 8)))
            assert runs[0] == runs[1], folder
            assert len(runs[0][0]) == 3, "main and the two threads it starts"
            assert runs[0][2] > 0, folder


def test_link_finds_the_program_another_starts(tmp_path: Path, capsys) -> None:
    _, forked = built(tmp_path, "mt-elf-x86_64", "forked", capsys)
    started = tmp_path / "true"
    shutil.copy(CORPUS / "elf-x86_64/basic.O2", started)
    assert ouro(["analyze", str(started)]) == 0
    workspace = tmp_path / "both.json"
    assert ouro(["link", str(forked), str(started), "-o", str(workspace)]) == 0
    assert "1 links between 2 programs" in capsys.readouterr().err
    assert json.loads(workspace.read_text())["links"]
    assert ouro(["report", str(workspace)]) == 0
    assert "forked starts true: /bin/true" in capsys.readouterr().out
