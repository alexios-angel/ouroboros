"""PyGhidra's `pyghidra` (`api/pyghidra.py`): a program or script written for PyGhidra, run
unchanged by `ouro pyghidra`, writes what it writes when PyGhidra's own command line runs it,
and PyGhidra's command line is read as PyGhidra reads it."""

from __future__ import annotations

import importlib
import json
import logging
import shutil
import sys
from pathlib import Path

import pytest
from tests.support import (
    CORPUS,
    PYGHIDRA_FILES,
    equate_sample,
    golden_pyghidra,
    pyghidra_runs,
)

from ouroboros.__main__ import main
from ouroboros.api import headless, objects, pyghidra, script

RAW = {"language": "x86:LE:64:default", "loader": "ghidra.app.util.opinion.BinaryLoader"}
# PyGhidra's legacy functions say they are deprecated, as PyGhidra's do.
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(autouse=True)
def _new_process() -> None:
    """Each test starts as a process of its own does, with no script run in it yet: the
    first script of a process is the one `get_current_interpreter` gives."""
    script.FIRST_SCRIPT.clear()


@pytest.mark.parametrize("run", ["Legacy.txt", "Cli.txt"])
def test_a_program_or_script_for_pyghidra_writes_what_it_writes_under_pyghidra(
    tmp_path: Path, run: str
) -> None:
    ((name, out, words),) = [one for one in pyghidra_runs(tmp_path) if one[0] == run]
    assert main(["pyghidra", *words]) == 0
    assert out.read_text() == golden_pyghidra(name).read_text()
    # PyGhidra's modules were there for the script only.
    assert not [one for one in sys.modules if one.split(".")[0] in ("pyghidra", "ghidra")]


def _parsed(words: list[str]) -> dict[str, object]:
    """What `ouro pyghidra` makes of `words`, as the golden says what PyGhidra makes of them."""
    made = pyghidra.parser("pyghidra")
    try:
        args = made.parse_args(words, namespace=pyghidra._Words())
    except SystemExit as stop:
        return {"words": words, "error": stop.code}
    return {
        "words": words,
        "binary": None if args.binary_path is None else str(args.binary_path),
        "script": None if args.script_path is None else str(args.script_path),
        "args": args.script_args,
        "valid": args.valid,
        "skip_analysis": args.skip_analysis,
        "project_name": args.project_name,
        "project_path": None if args.project_path is None else str(args.project_path),
        "install_dir": None if args.install_dir is None else str(args.install_dir),
        "verbose": args.verbose,
        "debug": args.debug,
        "gui": args.gui,
        "java": [*(f"-D{one}" for one in args.java_d), *(f"-X{one}" for one in args.java_x)],
    }


def test_a_command_line_is_read_as_pyghidra_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in PYGHIDRA_FILES:
        (tmp_path / name).write_text("")
    monkeypatch.chdir(tmp_path)
    golden = json.loads(golden_pyghidra("command-lines.json").read_text())
    assert [_parsed(case["words"]) for case in golden] == golden
    capsys.readouterr()


def test_pyghidra_s_options_do_what_they_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    quiet = tmp_path / "Quiet.py"
    quiet.write_text("pass\n")
    logger = logging.getLogger("pyghidra")
    monkeypatch.setattr(logger, "level", logging.NOTSET)
    assert main(["pyghidra", "-d", "-Dkey=1", "-Xmx1g", str(quiet)]) == 0
    assert logger.level == logging.DEBUG
    assert "-Dkey=1 -Xmx1g are for Java, and ouro has no Java machine" in capsys.readouterr().err
    # A run stopped by Ctrl+C ends as a program its signal stopped does.
    quiet.write_text("raise KeyboardInterrupt\n")
    assert main(["pyghidra", str(quiet)]) == 130
    # The project goes where it is told, and its program is analysed unless it is told not.
    binary = tmp_path / "gate.O1"
    shutil.copyfile(CORPUS / "sym-elf-x86_64" / "gate.O1", binary)
    count = tmp_path / "Count.py"
    count.write_text("print(currentProgram.getFunctionManager().getFunctionCount())\n")
    capsys.readouterr()
    for name, skip in (("skipped", ["--skip-analysis"]), ("analysed", [])):
        words = [*skip, "--project-path", str(tmp_path / "place"), "--project-name", name]
        assert main(["pyghidra", *words, str(binary), str(count)]) == 0
        assert (tmp_path / "place" / name / name / "gate.O1.ouro").is_file()
    assert capsys.readouterr().out == "0\n17\n"


def test_open_program_keeps_a_project_where_pyghidra_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The project is made where PyGhidra makes it, whatever the current folder is.
    monkeypatch.chdir(tmp_path)
    sample = tmp_path / "bin" / "sample.bin"
    sample.parent.mkdir()
    sample.write_bytes(equate_sample())
    with pytest.warns(DeprecationWarning, match="open_program"):
        opened = pyghidra.open_program(sample, analyze=False, **RAW)
    with opened as flat_api:
        assert flat_api.getCurrentProgram().getName() == "sample.bin"
    # Beside the binary, in a folder of the project's name, as PyGhidra nests it.
    root = tmp_path / "bin" / "sample.bin_ghidra" / "sample.bin_ghidra"
    assert sorted(path.name for path in root.iterdir()) == [
        ".ouro-project", "sample.bin", "sample.bin.ouro",
    ]  # fmt: skip
    # Not nested, and named otherwise.
    elsewhere = {"program_name": "other", "nested_project_location": False}
    with pyghidra.open_program(
        sample, tmp_path / "place", "named", False, **elsewhere, **RAW
    ) as flat_api:
        assert flat_api.getCurrentProgram().getName() == "other"
        assert flat_api.getCurrentProgram().getExecutablePath() == str(sample.absolute())
    assert (tmp_path / "place" / "named" / "other.ouro").is_file()


def test_open_program_opens_the_program_the_project_has_and_keeps_what_was_done(
    tmp_path: Path,
) -> None:
    sample = tmp_path / "sample.bin"
    sample.write_bytes(equate_sample())
    place = {"project_location": tmp_path, "project_name": "p", "analyze": False}
    with pyghidra.open_program(sample, **place, **RAW) as flat_api:
        flat_api.createLabel(flat_api.toAddr(0x20), "kept", True)
    # The project's program is opened, not imported again, so the binary need not be there.
    sample.unlink()
    with (
        pytest.raises(RuntimeError, match="stopped"),
        pyghidra.open_program(sample, **place) as flat_api,
    ):
        program = flat_api.getCurrentProgram()
        assert not program.isClosed()
        assert str(flat_api.getSymbolAt(flat_api.toAddr(0x20))) == "kept"
        assert list(flat_api.getBytes(flat_api.toAddr(0), 1)) == [-72]
        flat_api.createLabel(flat_api.toAddr(0x21), "also", True)
        raise RuntimeError("stopped")
    # The program is closed however the block ends, and what was done before it stopped is
    # kept, as PyGhidra saves it.
    assert program.isClosed()
    with pyghidra.open_program(sample, **place) as flat_api:
        assert str(flat_api.getSymbolAt(flat_api.toAddr(0x21))) == "also"


def test_open_program_analyses_unless_it_is_told_not_to(tmp_path: Path) -> None:
    sample = tmp_path / "sample.bin"
    sample.write_bytes(equate_sample())
    with pyghidra.open_program(sample, tmp_path, "quiet", analyze=False, **RAW) as flat_api:
        assert flat_api.getFunctionAt(flat_api.toAddr(0)) is None
    with pyghidra.open_program(sample, tmp_path, "analysed", **RAW) as flat_api:
        assert flat_api.getFunctionAt(flat_api.toAddr(0)) is not None


def test_open_program_reads_a_file_with_the_loader_it_is_given(tmp_path: Path) -> None:
    elf = CORPUS / "sym-elf-x86_64" / "gate.O1"
    with pyghidra.open_program(elf, tmp_path, "raw", False, **RAW) as flat_api:
        assert flat_api.getCurrentProgram().getExecutableFormat() == "Raw Binary"


def test_open_program_says_why_an_import_failed(tmp_path: Path) -> None:
    junk = tmp_path / "junk.bin"
    junk.write_bytes(bytes(range(7)) * 3)
    # PyGhidra's classes: a run-time error with no language given, a value error with one.
    with pytest.raises(RuntimeError, match=r"junk\.bin': .*a raw file needs the language"):
        pyghidra.open_program(junk, tmp_path, "a", False).__enter__()
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    with pytest.raises(ValueError, match=r"empty\.bin': .*no loader recognises"):
        pyghidra.open_program(empty, tmp_path, "b", False, "x86:LE:64:default").__enter__()


def test_run_script_runs_a_script_where_pyghidra_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "Says.py").write_text("print(currentProgram, isHeadlessAnalysisEnabled())\n")
    monkeypatch.chdir(tmp_path)
    # A script's path is read from the current folder, and with a location and no binary
    # the project is opened, with no program.
    with pytest.warns(DeprecationWarning, match="run_script"):
        pyghidra.run_script(None, "Says.py", "place", "p", analyze=False)
    assert capsys.readouterr().out == "None False\n"
    assert (tmp_path / "place" / "p" / "p" / headless.MARK).is_file()
    pyghidra.run_script(None, "Says.py", "flat", "q", nested_project_location=False)
    assert capsys.readouterr().out == "None True\n"
    assert (tmp_path / "flat" / "q" / headless.MARK).is_file()


def test_the_current_interpreter_is_the_first_script_of_the_process(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # With no script run yet, one is made with no program, and kept.
    first = pyghidra.get_current_interpreter()
    assert first.getCurrentProgram() is None
    assert pyghidra.get_current_interpreter() is first
    later = tmp_path / "Later.py"
    later.write_text("import pyghidra\nprint(pyghidra.get_current_interpreter() is this)\n")
    pyghidra.run_script(None, later)
    assert capsys.readouterr().out == "False\n"
    assert pyghidra.get_current_interpreter() is first
    # Only the first is kept, not every script a long run makes, with the program of each.
    assert len(script.FIRST_SCRIPT) == 1


def test_pyghidra_is_one_package_for_the_life_of_the_process() -> None:
    made, again = pyghidra.modules(), pyghidra.modules()
    assert made["pyghidra"] is again["pyghidra"]
    # Its launcher module is there with it, as PyGhidra's package imports it.
    assert made["pyghidra"].launcher is made["pyghidra.launcher"]
    # A module it does not have is not found, by its name, as in a package.
    with (
        objects.importable(made),
        pytest.raises(ModuleNotFoundError, match=r"^No module named 'pyghidra\.nothing'$"),
    ):
        importlib.import_module("pyghidra.nothing")


def test_what_pyghidra_has_and_ouro_has_not_is_refused_by_name(tmp_path: Path) -> None:
    module = pyghidra.modules()["pyghidra"]
    with pytest.raises(AttributeError, match="open_project: PyGhidra 3's project"):
        _ = module.open_project
    with pytest.raises(AttributeError, match="no attribute 'nothing'"):
        _ = module.nothing
    launcher = module.start()
    with pytest.raises(AttributeError, match="install_plugin: it installs a Java"):
        _ = launcher.install_plugin
    with pytest.raises(NotImplementedError, match="no graphical interface"):
        pyghidra.GuiPyGhidraLauncher().start()
    with pytest.raises(TypeError, match=r"does not implement ghidra\.app\.util\.opinion\.Loader"):
        pyghidra.open_program(tmp_path / "x", loader=object()).__enter__()
    with pytest.raises(ValueError, match="no program"):
        pyghidra.open_program(None, tmp_path, "empty").__enter__()
    with pytest.raises(ValueError, match=r"no loader com\.example\.BinaryLoader in ouro"):
        pyghidra.open_program(tmp_path / "x", loader="com.example.BinaryLoader").__enter__()
    with pytest.raises(ValueError, match="a project's name is needed"):
        pyghidra.open_program(None, tmp_path).__enter__()


def test_a_script_of_ouro_headless_imports_pyghidra(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "Asks.py").write_text(
        "import pyghidra\n"
        "from pyghidra.launcher import HeadlessPyGhidraLauncher\n"
        "print(pyghidra.started(), pyghidra.__version__, HeadlessPyGhidraLauncher.__name__)\n"
        "print(pyghidra.get_current_interpreter().currentProgram.getName())\n"
    )
    sample = tmp_path / "sample.bin"
    sample.write_bytes(equate_sample())
    words = [str(tmp_path), "p", "-import", str(sample), "-loader", "BinaryLoader"]
    words += ["-processor", "x86:LE:64:default", "-noanalysis", "-scriptPath", str(scripts)]
    words += ["-postScript", "Asks.py", "-deleteProject"]
    assert main(["headless", *words]) == 0
    assert capsys.readouterr().out == "True 3.2.0 HeadlessPyGhidraLauncher\nsample.bin\n"
    # As Ghidra's pyghidraRun -H, which is analyzeHeadless with scripts in Python, in a
    # process of its own.
    script.FIRST_SCRIPT.clear()
    assert main(["ghidra", "pyghidraRun", "-H", *words]) == 0
    assert capsys.readouterr().out == "True 3.2.0 HeadlessPyGhidraLauncher\nsample.bin\n"
    # Its long option, and the ones for a console and for Ghidra's developers, which ouro
    # takes and has no use for.
    script.FIRST_SCRIPT.clear()
    assert main(["ghidra", "pyghidraRun", "--headless", "--console", "--dev", *words]) == 0
    assert capsys.readouterr().out == "True 3.2.0 HeadlessPyGhidraLauncher\nsample.bin\n"


def test_what_has_no_place_in_ouro_is_said(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ghidra", "pyghidraRun"]) == 2
    assert "Ghidra's window" in capsys.readouterr().err
    assert main(["pyghidra", "-g"]) == 2
    assert "no graphical interface" in capsys.readouterr().err
    assert main(["ghidra", "pyghidra", "-g"]) == 2
    assert "no graphical interface" in capsys.readouterr().err
    assert main(["pyghidra", "nofile"]) == 2
    assert "there is no nofile" in capsys.readouterr().err
