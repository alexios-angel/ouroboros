"""The tool that measures how well contest winners are taken apart: what it takes for the same
behaviour, and that it says nothing of a winner that is held out."""

import importlib.util
import subprocess
from pathlib import Path
from threading import Timer
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def ioccc() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ioccc", ROOT / "tools/corpus/ioccc.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_run_says_what_a_program_writes_and_how_it_ends(
    ioccc: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "prog.c").write_text("int x;\n")
    program = tmp_path / "there"
    program.write_text('#!/bin/sh\ncat\necho "$1" >&2\nexit 3\n')
    program.chmod(0o755)
    assert ioccc.ran(tmp_path, program, "itself", 5) == ["int x;\n", "\n", 3]
    assert ioccc.ran(tmp_path, program, "number", 5) == ["", "7\n", 3]
    program.write_text("#!/bin/sh\necho a\nsleep 9\n")
    assert ioccc.ran(tmp_path, program, "nothing", 1) is None


def test_a_program_is_started_once_its_file_is_no_longer_written(
    ioccc: ModuleType, tmp_path: Path
) -> None:
    program = tmp_path / "prog"
    program.write_text("#!/bin/sh\nexit 3\n")
    program.chmod(0o755)
    held = program.open("ab")
    with pytest.raises(OSError, match="busy"):
        subprocess.run([program], check=False)
    Timer(0.2, held.close).start()
    assert ioccc.started([program]).wait(5) == 3


def test_an_input_counts_where_every_build_does_the_same_each_time(
    ioccc: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "prog.c").write_text("int x;\n")
    (tmp_path / "samples").mkdir()
    (tmp_path / "samples" / "one.inp").write_text("1\n")
    # It says how it was built where it has an argument, the time where it reads nothing, and
    # otherwise what it read.
    for build in ioccc.BUILDS:
        program = tmp_path / f"prog.{build}"
        said = f'if [ "$1" ]; then echo {build}; elif read x; then echo "$x"; else date +%s; fi'
        program.write_text(f"#!/bin/sh\n{said}\n")
        program.chmod(0o755)
    assert ioccc.sure(tmp_path, ["nothing", "itself", "number", "one.inp"]) == {
        "itself": ["int x;\n", "", 0],
        "one.inp": ["1\n", "", 0],
    }
    other = tmp_path / "other"
    other.write_text("#!/bin/sh\necho 1\n")
    other.chmod(0o755)
    assert ioccc.compared(tmp_path, other, "one.inp") == ""
    assert ioccc.compared(tmp_path, other, "itself") == "output: 'int x;\\n' is '1\\n'"
    assert ioccc.compared(tmp_path, other, "number") == "the winner is not sure itself"


def test_what_a_program_leaves_open_is_not_asked_for(ioccc: ModuleType) -> None:
    assert ioccc.steady([["a", "b", 1], ["a", "b", 2]]) == ["a", "b", None]
    stopped, silent, other = [["a", "", 0], None], [["", "", 0]] * 2, [["a", "", 0], ["b", "", 0]]
    assert [ioccc.steady(runs) for runs in (stopped, silent, other)] == [None] * 3
    assert ioccc.unlike(["a", "b", None], ["a", "b", 2]) == ""
    assert ioccc.unlike(["a", "b", 1], ["a", "c", 1]) == "errors: 'b' is 'c'"


def test_of_a_winner_that_is_held_out_only_totals_are_said(
    ioccc: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    told = {"some-name": {"compiles": True, "same": True, "was": 1, "now": 2, "why": "why"}}
    ioccc.show("O0", told, held=True)
    totals = "O0 (held out): 0 of 1 pass; 1 compile, 1 do the same, 0 are simpler\n"
    assert capsys.readouterr().out == totals
    ioccc.show("O0", told, held=False)
    assert "some-name" in capsys.readouterr().out
