"""PyGhidra's `pyghidra` (`api/pyghidra.py`): a program or script written for PyGhidra, run
unchanged by `ouro pyghidra`, writes what it writes when PyGhidra's own command line runs it,
and PyGhidra's command line is read as PyGhidra reads it."""

from __future__ import annotations

import importlib
import io
import json
import logging
import shutil
import sys
import zipfile
from pathlib import Path

import pytest
from tests.support import (
    CORPUS,
    PYGHIDRA,
    PYGHIDRA_FILES,
    equate_sample,
    golden_pyghidra,
    pyghidra_runs,
)

from ouroboros.__main__ import main
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.api import headless, java, pyghidra, pyghidra_command, script
from ouroboros.api.ghidra import objects
from ouroboros.api.ghidra.program import ReadOnlyException
from ouroboros.api.java import (
    FileNotFoundException,
    IllegalArgumentException,
    IllegalStateException,
    IOException,
    UnsupportedOperationException,
)
from ouroboros.api.program_loader import ClosedException, LoadException
from ouroboros.api.project import DomainFile, Project, parts_of, remove, safe
from ouroboros.db.program import ProgramDB

RAW = {"language": "x86:LE:64:default", "loader": "ghidra.app.util.opinion.BinaryLoader"}
# PyGhidra's legacy functions say they are deprecated, as PyGhidra's do.
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(autouse=True)
def _new_process() -> None:
    """Each test starts as a process of its own does, with no script run in it yet: the
    first script of a process is the one `get_current_interpreter` gives."""
    script.FIRST_SCRIPT.clear()


@pytest.mark.parametrize("run", ["Legacy.txt", "Cli.txt", "Projects.txt"])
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
    made = pyghidra_command.parser("pyghidra")
    try:
        args = made.parse_args(words, namespace=pyghidra_command._Words())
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


def test_an_instruction_of_one_program_is_not_one_of_another(tmp_path: Path) -> None:
    sample = tmp_path / "sample.bin"
    sample.write_bytes(equate_sample())
    with (
        pyghidra.open_program(sample, tmp_path, "one", analyze=False, **RAW) as one,
        pyghidra.open_program(sample, tmp_path, "two", analyze=False, **RAW) as two,
    ):
        for flat_api in (one, two):
            flat_api.disassemble(flat_api.toAddr(0))
        mine = one.getInstructionAt(one.toAddr(0))
        assert mine == one.getInstructionAt(one.toAddr(0))
        assert mine != two.getInstructionAt(two.toAddr(0))


def test_open_program_reads_a_file_with_the_loader_it_is_given(tmp_path: Path) -> None:
    elf = CORPUS / "sym-elf-x86_64" / "gate.O1"
    with pyghidra.open_program(elf, tmp_path, "raw", False, **RAW) as flat_api:
        assert flat_api.getCurrentProgram().getExecutableFormat() == "Raw Binary"
        # The program is the project's, in its top folder.
        file = flat_api.getCurrentProgram().getDomainFile()
        assert str(file) == "raw:/gate.O1" and file.exists()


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
    (tmp_path / "Says.py").write_text(
        "print(currentProgram, isHeadlessAnalysisEnabled(), getState().getProject())\n"
    )
    monkeypatch.chdir(tmp_path)
    # A script's path is read from the current folder, and with a location and no binary
    # the project is opened, with no program.
    with pytest.warns(DeprecationWarning, match="run_script"):
        pyghidra.run_script(None, "Says.py", "place", "p", analyze=False)
    assert capsys.readouterr().out == "None False p\n"
    assert (tmp_path / "place" / "p" / "p" / headless.MARK).is_file()
    pyghidra.run_script(None, "Says.py", "flat", "q", nested_project_location=False)
    assert capsys.readouterr().out == "None True q\n"
    assert (tmp_path / "flat" / "q" / headless.MARK).is_file()
    # With neither, there is no project to name a program of.
    (tmp_path / "Asks.py").write_text('askDomainFile("File")\n')
    with pytest.raises(script.ScriptError, match="this run has no project"):
        pyghidra.run_script(None, "Asks.py", script_args=["x"])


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
    with pytest.raises(AttributeError, match="open_filesystem: ouro has no file systems"):
        _ = module.open_filesystem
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


def test_pyghidra_s_console_has_the_project_and_the_program_s_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    typed = "print(getState().getProject(), currentProgram.getDomainFile())\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
    binary = CORPUS / "elf-x86_64" / "basic.O0"
    words = ["--skip-analysis", "--project-path", str(tmp_path), "--project-name", "c"]
    assert main(["pyghidra", *words, str(binary)]) == 0
    assert "c c:/basic.O0\n" in capsys.readouterr().out


def test_what_has_no_place_in_ouro_is_said(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ghidra", "pyghidraRun"]) == 2
    assert "Ghidra's window" in capsys.readouterr().err
    assert main(["pyghidra", "-g"]) == 2
    assert "no graphical interface" in capsys.readouterr().err
    assert main(["ghidra", "pyghidra", "-g"]) == 2
    assert "no graphical interface" in capsys.readouterr().err
    assert main(["pyghidra", "nofile"]) == 2
    assert "there is no nofile" in capsys.readouterr().err


# PyGhidra 3's functions for projects, where the program for PyGhidra does not reach


def _project_with_blob(place: Path) -> Project:
    """A project made by PyGhidra's functions, with `equate_sample` saved in it as `/blob`."""
    project = pyghidra.open_project(place, "proj", create=True)
    loader = pyghidra.program_loader().project(project).source(equate_sample()).name("blob")
    with loader.loaders("BinaryLoader").language(RAW["language"]).load() as results:
        results.save()
    return project


def test_a_transaction_is_kept_or_taken_back_whole(tmp_path: Path) -> None:
    project = _project_with_blob(tmp_path)
    with pyghidra.program_context(project, "/blob") as program:
        flat_api = objects.FlatProgramAPI(program)
        place = flat_api.toAddr(0x10)
        with pytest.raises(IllegalStateException, match="Transaction not found"):
            program.endTransaction(7, True)
        # What is taken back leaves the program as it was, and not changed.
        number = program.startTransaction("dropped")
        flat_api.createLabel(place, "dropped", True)
        assert program.endTransaction(number, False) is False
        assert flat_api.getSymbolAt(place) is None and not program.isChanged()
        # One that writes nothing changes nothing.
        program.endTransaction(program.startTransaction("empty"), True)
        assert not program.isChanged()
        # An inner transaction ends nothing; the outer one keeps what both did.
        outer = program.startTransaction("outer")
        inner = program.startTransaction("inner")
        flat_api.createLabel(place, "inner", True)
        assert program.endTransaction(inner, True) is False
        assert program.endTransaction(outer, True) is True
        assert str(flat_api.getSymbolAt(place)) == "inner" and program.isChanged()


def test_a_unit_of_work_taken_back_in_a_transaction_leaves_the_rest(tmp_path: Path) -> None:
    project = _project_with_blob(tmp_path)
    with pyghidra.program_context(project, "/blob") as program:
        database = program._inner.database
        number = program.startTransaction("units")
        database.set_meta("first", "1")
        database.commit()
        database.set_meta("second", "2")
        database.rollback()
        program.endTransaction(number, True)
        assert (database.meta("first"), database.meta("second")) == ("1", None)
    # A transaction still open when the program closes is taken back.
    with ProgramDB(tmp_path / "proj" / "blob.ouro") as database:
        database.hold()
        database.set_meta("open", "1")
    with ProgramDB(tmp_path / "proj" / "blob.ouro") as database:
        assert database.meta("open") is None


def test_a_program_is_saved_only_where_ghidra_saves_it(tmp_path: Path) -> None:
    project = _project_with_blob(tmp_path)
    with pyghidra.program_context(project, "/blob") as program:
        with pytest.raises(IllegalArgumentException, match="unknown consumer"):
            program.release(object())
        number = program.startTransaction("open")
        with pytest.raises(IOException, match="Unable to lock due to active transaction"):
            program.save("busy", None)
        program.endTransaction(number, True)
        file = project.getProjectData().getFile("/blob")
        # What is told of a program that is open is the program's.
        assert file.isOpen() and file.getMetadata()["Language ID"] == "x86:LE:64:default (4.9)"
    (tmp_path / "proj" / "blob.ouro").chmod(0o444)
    with pyghidra.program_context(project, "/blob") as program:
        assert program.getDomainFile().isReadOnly() and not program.canSave()
        with pytest.raises(ReadOnlyException, match="File is read-only"):
            program.save("read only", None)


def test_a_load_is_saved_once_into_its_project(tmp_path: Path) -> None:
    project = pyghidra.open_project(tmp_path, "proj", create=True)
    builder = pyghidra.program_loader().source(equate_sample()).name("blob")
    builder = builder.loaders("BinaryLoader").language(RAW["language"])
    with builder.load() as results:
        loaded = results.getPrimary()
        program = loaded.getDomainObject()
        # A load in no project has the file of a program not saved yet, and cannot be saved.
        file = program.getDomainFile()
        assert loaded.getProject() is None and str(file) == "/blob" and not file.exists()
        assert file.getParent() is None and file.isReadOnly() and file.getMetadata() == {}
        with pytest.raises(IOException, match="Cannot save to null project"):
            loaded.save()
        with pytest.raises(ReadOnlyException, match="File is read-only"):
            program.save("no file", None)
    with builder.project(project).load() as results:
        loaded = results.getPrimary()
        file = loaded.save()
        assert file == loaded.getSavedDomainFile() and str(loaded) == "/blob"
        with pytest.raises(IOException, match="Already saved to proj:/blob"):
            loaded.save()
        # A program saved and then taken out of the project may be saved again.
        for one in (file.file(), file.file().with_suffix("")):
            one.unlink()
        with pytest.raises(FileNotFoundException, match="no longer exists: proj:/blob"):
            loaded.getSavedDomainFile()
        assert loaded.save() == file
        # Saved, it is the program of its file, open for as long as anything uses it.
        program, consumer = pyghidra.consume_program(project, "/blob")
        assert program is loaded.getDomainObject()
        results.close()
        assert not program.isClosed()
    program.release(consumer)
    with pytest.raises(ClosedException, match="Cannot saved closed DomainObject: blob"):
        loaded.save()


def test_a_load_is_told_what_it_is_as_ghidra_s_builder_is(tmp_path: Path) -> None:
    sample = tmp_path / "in" / "sample.bin"
    sample.parent.mkdir()
    sample.write_bytes(equate_sample())
    raw = pyghidra.program_loader().source(sample).loaders("BinaryLoader")
    raw = raw.language(RAW["language"]).mirror(True)
    with pytest.raises(LoadException, match="Cannot override import name if mirror"):
        raw.name("named").load()
    # A mirror puts the program in the folders the file is in.
    with raw.name(None).load() as results:
        mirrored = "/" + "/".join(sample.parent.absolute().parts[1:]) + "/"
        assert results.getPrimary().getProjectFolderPath() == mirrored
    with raw.mirror(False).projectFolderPath("bin").load() as results:
        assert results.getPrimary().getProjectFolderPath() == "/bin/"
    # Options for the loader, by Ghidra's names for them.
    with raw.loaderArgs([("baseAddr", "0x1000")]).load() as results:
        flat_api = objects.FlatProgramAPI(results.getPrimaryDomainObject())
        assert list(flat_api.getBytes(flat_api.toAddr(0x1000), 1)) == [-72]
    with pytest.raises(UnsupportedOperationException, match="has no file systems"):
        raw.source(object())
    with pytest.raises(UnsupportedOperationException, match="simple name"):
        raw.loaders(object())


def test_a_monitor_cancels_what_it_watches(tmp_path: Path) -> None:
    project = _project_with_blob(tmp_path)
    with pyghidra.program_context(project, "/blob") as program:
        scheduler = Scheduler(program._inner.analysis)
        # Cancelled from the start, the analysis queues its work and does none of it.
        assert pyghidra.analyze(program, pyghidra.task_monitor(0)) == ""
        assert scheduler.pending() > 0
        monitor = pyghidra.task_monitor(600)
        monitor.checkCancelled()
        pyghidra.analyze(program, monitor)
        assert scheduler.pending() == 0
        # It is cancelled once the analysis is done, as PyGhidra's is.
        with pytest.raises(pyghidra.CancelledException, match="Operation cancelled"):
            monitor.checkCancelled()
        # Ghidra's monitor that is never cancelled stays so.
        pyghidra.analyze(program)
        assert not pyghidra.task_monitor().isCancelled()


def test_a_program_s_options_are_kept_in_it(tmp_path: Path) -> None:
    project = _project_with_blob(tmp_path)
    with pyghidra.program_context(project, "/blob") as program:
        info = pyghidra.program_info(program)
        assert info.contains("Executable MD5") and not info.contains("Compiler ID")
        with pyghidra.transaction(program):
            info.setInt("Count", 3)
        assert info.getInt("Count", 0) == 3
        assert info.getOptionNames() == [
            "Analyzed", "Count", "Executable Format", "Executable Location",
            "Executable MD5", "Executable SHA256",
        ]  # fmt: skip
        assert pyghidra.analysis_properties(program).getOptionNames() == []


def test_a_project_is_walked_and_scripted_as_pyghidra_does_it(tmp_path: Path) -> None:
    project = _project_with_blob(tmp_path)
    seen: list[str] = []
    pyghidra.walk_project(project, seen.append, file_filter=lambda one: False)
    assert seen == []
    for name in ("notes.txt", "Script.java"):
        (tmp_path / name).write_text("")
    with pytest.raises(TypeError, match=r"notes\.txt\" is not a supported GhidraScript"):
        pyghidra.ghidra_script(tmp_path / "notes.txt", project)
    with pytest.raises(script.ScriptError, match="a Java script; ouro runs scripts written in"):
        pyghidra.ghidra_script(tmp_path / "Script.java", project)


def test_a_path_that_would_reach_out_of_a_project_is_refused(tmp_path: Path) -> None:
    assert safe("/etc/passwd") is None and safe("a/../b") is None and safe("a/b") == ("a", "b")
    # A path in a project; the project's own files start with a dot.
    assert parts_of("/") == () and parts_of("/bin/ls/") == ("bin", "ls")
    assert parts_of("/.work/x") is None
    # A program is taken away with the files SQLite keeps beside it.
    for name in ("x.ouro", "x.ouro-wal", "x.ouro-shm", "x"):
        (tmp_path / name).write_bytes(b"")
    remove(tmp_path / "x.ouro")
    assert list(tmp_path.iterdir()) == []


def test_a_project_s_folders_are_listed_as_ghidra_lists_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project_with_blob(tmp_path)
    root = tmp_path / "proj"
    # Folders by Java's order of names, its UTF-16 code units; not a link, nor the
    # project's own folders, whose names start with a dot.
    for name in ("b", "c/d", "\uffff", "\U00010000", ".work"):
        (root / name).mkdir(parents=True)
    (root / "link").symlink_to(root / "b")
    data = project.getProjectData()
    top = data.getRootFolder()
    assert [one.getName() for one in top.getFolders()] == ["b", "c", "\U00010000", "\uffff"]
    # A program is a project file with its bytes beside it.
    shutil.copyfile(root / "blob", root / "b" / "x")
    shutil.copyfile(root / "blob.ouro", root / "b" / "x.ouro")
    (root / "b" / "y.ouro").write_bytes(b"")
    folder = data.getFolder("/b")
    assert [one.getName() for one in folder.getFiles()] == ["x"] and folder.getFile("y") is None
    assert folder.getFile("x") == data.getFile("/b/x") and folder != DomainFile(project, ("b",))
    assert top.getFolder("b") == folder and folder.getFolder("b") is None
    inner = data.getFolder("/c/d")
    assert not data.getFolder("/c").isEmpty() and inner.isEmpty()
    # A folder taken away while it is held holds nothing.
    shutil.rmtree(root / "c")
    assert inner.getFiles() == [] and inner.getFolders() == []
    # A project opened by a path from the current folder stays where it was.
    monkeypatch.chdir(tmp_path)
    again = pyghidra.open_project(".", "proj")
    monkeypatch.chdir("/")
    assert again.getProjectData().getFileCount() == 2


def test_a_program_of_a_project_is_one_until_its_last_user_lets_it_go(tmp_path: Path) -> None:
    project = _project_with_blob(tmp_path)
    program, consumer = pyghidra.consume_program(project, "/blob")
    opened = program._inner.opened
    assert type(consumer) is java.Object and not program.isUsedBy(java.Object())
    with (
        pytest.raises(RuntimeError, match="stop"),
        pyghidra.program_context(project, "/blob") as again,
    ):
        assert again is program
        raise RuntimeError("stop")
    # The block let it go though it stopped; the last user closes it and drops its copy.
    assert program.isUsedBy(consumer) and not program.isClosed()
    program.release(consumer)
    assert program.isClosed() and not opened.work.exists()
    # A program saved reads its bytes beside its file, wherever the project is moved.
    with pyghidra.program_context(project, "/blob") as program:
        program.save("again", None)
    (tmp_path / "proj").rename(tmp_path / "moved")
    with pyghidra.program_context(pyghidra.open_project(tmp_path, "moved"), "/blob") as program:
        flat_api = objects.FlatProgramAPI(program)
        assert list(flat_api.getBytes(flat_api.toAddr(0), 1)) == [-72]


def test_a_transaction_taken_back_takes_back_all_it_held(tmp_path: Path) -> None:
    project = _project_with_blob(tmp_path)
    with pyghidra.program_context(project, "/blob") as program:
        flat_api = objects.FlatProgramAPI(program)
        info = pyghidra.program_info(program)
        # Analysis changes the program, in a transaction of its own.
        pyghidra.analyze(program)
        assert program.isChanged()
        outer = program.startTransaction("outer")
        flat_api.createLabel(flat_api.toAddr(0x10), "outer", True)
        flat_api.createMemoryBlock("extra", flat_api.toAddr(0x1000), b"\x90" * 16, False)
        inner = program.startTransaction("inner")
        info.setString("Kept", "no")
        program.endTransaction(inner, True)
        program.endTransaction(outer, False)
        assert flat_api.getSymbolAt(flat_api.toAddr(0x10)) is None
        assert flat_api.getMemoryBlock("extra") is None and not info.contains("Kept")
        # A unit of work taken back takes back none of an option set before it.
        with pyghidra.transaction(program):
            info.setString("Kept", "yes")
            program._inner.database.rollback()
        assert info.getString("Kept", None) == "yes"
        # A program whose changes are to be thrown away is not changed.
        program.setTemporary(True)
        assert not program.isChanged()


def test_ghidra_script_writes_what_the_script_wrote_unless_told_not_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _project_with_blob(tmp_path)
    capsys.readouterr()
    run = PYGHIDRA / "ProjectsScript.py"
    out, err = pyghidra.ghidra_script(run, project, echo_stdout=False)
    assert tuple(capsys.readouterr()) == ("", err) and out.endswith("printed\n")
    pyghidra.ghidra_script(run, project, echo_stderr=False)
    assert tuple(capsys.readouterr()) == (out, "")


def test_a_load_reads_what_it_was_last_told(tmp_path: Path) -> None:
    project = pyghidra.open_project(tmp_path, "proj", create=True)
    sample = tmp_path / "sample.bin"
    sample.write_bytes(bytes(8))
    raw = pyghidra.program_loader().project(project).loaders("BinaryLoader")
    raw = raw.language(RAW["language"])
    # The last source given is the one loaded; bytes need a name, a file has its own.
    with raw.source(sample).source(equate_sample()).name("blob").load() as results:
        flat_api = objects.FlatProgramAPI(results.getPrimaryDomainObject())
        assert list(flat_api.getBytes(flat_api.toAddr(0), 1)) == [-72]
    with raw.name(None).source(equate_sample()).source(sample).load() as results:
        assert results.getPrimary().getName() == "sample.bin"
    # The loader asked for reads it, with the compiler named and the options given one by one.
    with pytest.raises(LoadException, match=r"sample\.bin"):
        raw.loaders("ElfLoader").load()
    raw = raw.loaders("BinaryLoader").compiler("gcc").addLoaderArg("baseAddr", "0x2000")
    with raw.load() as results:
        file = results.getPrimary().save()
        flat_api = objects.FlatProgramAPI(results.getPrimaryDomainObject())
        assert list(flat_api.getBytes(flat_api.toAddr(0x2000), 1)) == [0]
    assert file.getMetadata()["Compiler ID"] == "gcc"
    # A name with folders in it is saved in those folders, under a name whose bytes are
    # not there already.
    (tmp_path / "proj" / "dir").mkdir()
    (tmp_path / "proj" / "dir" / "blob").write_bytes(b"")
    with raw.source(equate_sample()).name("dir/blob").load() as results:
        assert results.getPrimary().getProjectFolderPath() == "/dir/"
        assert results.getPrimary().save().getPathname() == "/dir/blob.0"
    with raw.projectFolderPath("/bin").name("/top").load() as results:
        assert str(results.getPrimary()) == "/bin/top"
    # A load that loads nothing says so.
    with zipfile.ZipFile(tmp_path / "empty.zip", "w"):
        pass
    with pytest.raises(LoadException, match="nothing was loaded"):
        pyghidra.program_loader().source(tmp_path / "empty.zip").load()


def test_a_load_gives_its_program_then_the_libraries_it_loaded(tmp_path: Path) -> None:
    disk = tmp_path / "disk"
    disk.mkdir()
    shutil.copyfile(CORPUS / "elf-x86_64" / "basic.O2", disk / "basic.O2")
    shutil.copyfile(CORPUS / "elf-x86_64" / "basic.static", disk / "libc.so.6")
    project = pyghidra.open_project(tmp_path, "proj", create=True)
    loader = pyghidra.program_loader().project(project).source(disk / "basic.O2")
    with loader.addLoaderArg("loadLibraries", "true").load() as results:
        assert [str(one) for one in results] == ["/basic.O2", "/libc.so.6"]
        assert [one.getName() for one in results.getNonPrimary()] == ["libc.so.6"]
        library = results.getNonPrimary()[0].getDomainObject()
        results.save()
    assert library.isClosed()
    found: list[str] = []
    pyghidra.walk_project(project, lambda one: found.append(one.getPathname()))
    assert sorted(found) == ["/basic.O2", "/libc.so.6"]
