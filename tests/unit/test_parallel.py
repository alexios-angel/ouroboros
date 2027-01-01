"""Several worker processes give what one gives, and a kill among them loses nothing whole."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from tests.support import CORPUS, decompile_binaries, golden_c, golden_high
from tests.unit.test_resume import KILLED_CHILD, binary_in, counts, outputs

from ouroboros.__main__ import main
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import load_binary
from ouroboros.passes.pipeline import PassPipeline, _refers_to

BINARIES = decompile_binaries()


@pytest.mark.parametrize("binary", BINARIES, ids=[f"{b.parent.name}/{b.name}" for b in BINARIES])
def test_four_processes_give_the_golden(binary: Path, tmp_path: Path) -> None:
    target = tmp_path / binary.name
    shutil.copy(binary, target)
    out = tmp_path / "out.c"
    assert main(["decompile", str(target), "-j", "4", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == golden_c(binary).read_text(encoding="utf-8")


def test_a_worker_takes_no_module_from_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "multiprocessing.py").write_text("open('ran', 'w').close()\n")
    shutil.copy(CORPUS / "elf-x86_64" / "basic.O2", tmp_path / "program")
    monkeypatch.chdir(tmp_path)
    before = dict(os.environ)
    assert main(["decompile", "program", "-j", "2", "-o", "out.c"]) == 0
    assert not Path("ran").exists()
    assert dict(os.environ) == before, "what this process starts later is not ours"


@pytest.mark.parametrize("name", ["basic.O2", "data.O2"])
def test_four_processes_give_the_golden_where_functions_are_found_in_others(
    name: str, tmp_path: Path
) -> None:
    binary = CORPUS / "elf-x86_64" / name
    target = tmp_path / name
    shutil.copy(binary, target)
    out = tmp_path / "out.c"
    assert main(["decompile", str(target), "--high", "-j", "4", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == golden_high(binary).read_text(encoding="utf-8")


def test_kill_among_four_processes_resumes_to_the_same_output(tmp_path: Path) -> None:
    (tmp_path / "whole").mkdir()
    whole = binary_in(tmp_path / "whole")
    assert main(["decompile", str(whole), "-o", os.devnull]) == 0
    (tmp_path / "killed").mkdir()
    killed = binary_in(tmp_path / "killed")
    script = KILLED_CHILD.replace('"-o", os.devnull', '"-j", "4", "-o", os.devnull')
    assert script != KILLED_CHILD
    child = subprocess.run([sys.executable, "-c", script, str(killed)], capture_output=True)
    assert child.returncode == -9, child.stderr.decode()[-400:]
    project = Path(f"{killed}.ouro")
    done, left = counts(project)
    assert done == 3 and left > 0, "the parent alone writes, one function at a time"
    assert main(["resume", str(killed), "-j", "4"]) == 0
    assert counts(project)[1] == 0
    assert outputs(project) == outputs(Path(f"{whole}.ouro"))


def test_a_batch_holds_no_function_that_refers_to_another(tmp_path: Path) -> None:
    project = tmp_path / "p.ouro"
    load_binary(CORPUS / "elf-x86_64" / "basic.O0", project).close()
    with ProgramDB(project) as program:
        analysis = Analysis(program)
        Scheduler(analysis).run()
        pipeline = PassPipeline()
        assert pipeline.enqueue(analysis) > 4
        batch = pipeline._batch(analysis, 100, None)
        assert len(batch) > 1, "some functions can be done side by side"
        for entry in batch:
            assert not set(_refers_to(analysis, entry)) & (set(batch) - {entry})
        assert pipeline._batch(analysis, 100, 1) == batch[:1], "a limit is kept"
        analysis.close()


def test_jobs_are_refused_when_memory_is_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = binary_in(tmp_path, "basic.O0")
    monkeypatch.setattr("ouroboros.passes.pipeline.free_memory", lambda: 1000 * 4096)
    assert main(["decompile", str(target), "-j", "4", "-o", os.devnull]) == 1
    assert "needs 2048 MiB free" in capsys.readouterr().err
    assert main(["decompile", str(target), "-j", "1", "-o", os.devnull]) == 0
