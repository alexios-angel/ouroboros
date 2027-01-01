"""`ouro headless`: Ghidra's analyzeHeadless command line on ouro's projects, its scripts,
and what they may change of a program."""

from __future__ import annotations

import io
import itertools
import random
import shutil
import stat
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.api.archives import members
from ouroboros.api.flat import FlatProgramAPI
from ouroboros.api.ghidra.errors import MemoryAccessException
from ouroboros.api.script import HeadlessContinuationOption as Option
from ouroboros.api.script import read_properties
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import LoaderError

BASIC = CORPUS / "elf-x86_64" / "basic.O0"


def headless(*words: object) -> int:
    return main(["headless", *map(str, words)])


def programs(project: Path) -> list[str]:
    return sorted(path.relative_to(project).as_posix() for path in project.rglob("*.ouro"))


@pytest.fixture
def scripts(tmp_path: Path) -> Path:
    """A folder for the scripts a test writes, which `-scriptPath` names."""
    folder = tmp_path / "scripts"
    folder.mkdir()
    return folder


def test_ghidras_own_command_line_and_a_moved_project(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "Bytes.py").write_text('println(getBytes(getFunction("gcd").entry, 8).hex())\n')
    words = ["-IMPORT", BASIC, "-ScriptPath", scripts, "-postScript", "Bytes.py"]
    assert (
        main(["ghidra", "analyzeHeadless", str(tmp_path / "a"), "proj/bins", *map(str, words)]) == 0
    )
    first = capsys.readouterr().out
    saved = tmp_path / "a" / "proj" / "bins" / "basic.O0"
    assert saved.read_bytes() == BASIC.read_bytes()
    assert not saved.stat().st_mode & 0o111, "the copy cannot be run"
    # The project file names its bytes from where it is, so the project can be moved.
    shutil.move(tmp_path / "a", tmp_path / "b")
    process = (
        "-process",
        "basic*",
        "-noanalysis",
        "-scriptPath",
        scripts,
        "-postScript",
        "Bytes.py",
    )
    assert headless(tmp_path / "b", "proj/bins", *process) == 0
    assert capsys.readouterr().out == first != ""
    # Worked on where it was, the program still names its bytes from where it is.
    shutil.move(tmp_path / "b", tmp_path / "c")
    assert headless(tmp_path / "c", "proj/bins", *process) == 0
    assert capsys.readouterr().out == first


def test_ouro_named_analyze_headless_is_that_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    words = [str(tmp_path), "p", "-import", str(BASIC), "-noanalysis"]
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "analyzeHeadless"), *words])
    assert main() == 0
    assert programs(tmp_path / "p") == ["basic.O0.ouro"]


ABORT, AND_DELETE = Option.ABORT, Option.ABORT_AND_DELETE
THEN_DELETE, CONTINUE = Option.CONTINUE_THEN_DELETE, Option.CONTINUE
# Ghidra's table: what an earlier script's option (the row) and a later one's (the
# column) come to.
COLUMNS = (ABORT, AND_DELETE, THEN_DELETE, CONTINUE)
TABLE = {
    ABORT: (ABORT, ABORT, ABORT, ABORT),
    AND_DELETE: (AND_DELETE, AND_DELETE, AND_DELETE, AND_DELETE),
    THEN_DELETE: (AND_DELETE, AND_DELETE, THEN_DELETE, THEN_DELETE),
    CONTINUE: (ABORT, AND_DELETE, THEN_DELETE, CONTINUE),
}


def test_options_combine_by_ghidras_table() -> None:
    for earlier, row in TABLE.items():
        for later, result in zip(COLUMNS, row, strict=True):
            assert earlier.then(later) is result, (earlier, later)


@pytest.mark.parametrize(
    ("option", "saved", "analysed"),
    [
        ("ABORT", True, False),
        ("ABORT_AND_DELETE", False, False),
        ("CONTINUE_THEN_DELETE", False, True),
        ("CONTINUE", True, True),
    ],
)
def test_what_a_pre_script_says_becomes_of_an_import(
    tmp_path: Path,
    scripts: Path,
    capsys: pytest.CaptureFixture[str],
    option: str,
    saved: bool,
    analysed: bool,
) -> None:
    (scripts / "After.py").write_text('println("after")\n')
    told = ("-preScript", "SetHeadlessContinuationOptionScript.py", option)
    after = ("-scriptPath", scripts, "-postScript", "After.py")
    assert headless(tmp_path, "p", "-import", BASIC, *told, *after) == 0
    report = capsys.readouterr()
    assert (tmp_path / "p" / "basic.O0.ouro").is_file() == saved
    assert ("analysis:" in report.err) == analysed
    assert (report.out == "after\n") == analysed, "a post-script runs unless the option aborts"


def test_a_subscripts_option_counts_once_the_outer_script_ends(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "Outer.py").write_text(
        'runScript("SetHeadlessContinuationOptionScript.py", ["ABORT"])\nprintln("still here")\n'
    )
    (scripts / "After.py").write_text('println("after")\n')
    run = ("-scriptPath", scripts, "-preScript", "Outer.py", "-postScript", "After.py")
    assert headless(tmp_path, "p", "-import", BASIC, *run) == 0
    report = capsys.readouterr()
    assert report.out == "still here\n"
    assert "analysis:" not in report.err
    assert programs(tmp_path / "p") == ["basic.O0.ouro"]


def test_process_keeps_discards_and_deletes_as_told(tmp_path: Path, scripts: Path) -> None:
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis") == 0
    (scripts / "Note.py").write_text('setEOLComment(currentAddress, "seen")\n')
    project = tmp_path / "p" / "basic.O0.ouro"

    def note() -> str | None:
        with FlatProgramAPI(project) as api:
            return api.getEOLComment(api.currentProgram.getMinAddress())

    noted = ("-process", "-noanalysis", "-scriptPath", scripts, "-postScript", "Note.py")
    assert headless(tmp_path, "p", *noted, "-readOnly") == 0
    assert note() is None, "a read-only run saves nothing"
    assert headless(tmp_path, "p", *noted) == 0
    assert note() == "seen"
    assert headless(tmp_path, "p", "-process", "basic", "-noanalysis") == 1, "no program is basic"
    told = ("-postScript", "SetHeadlessContinuationOptionScript.py", "CONTINUE_THEN_DELETE")
    assert headless(tmp_path, "p", "-process", "-noanalysis", *told) == 0
    assert project.is_file(), "a program is deleted only with -okToDelete"
    assert headless(tmp_path, "p", "-process", "-noanalysis", *told, "-okToDelete") == 0
    assert not project.exists() and not project.with_suffix("").exists()


def test_overwrite_read_only_and_delete_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis") == 0
    capsys.readouterr()
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis") == 0
    assert "skipped" in capsys.readouterr().err
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis", "-overwrite") == 0
    assert "saved basic.O0" in capsys.readouterr().err
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis", "-deleteProject") == 0
    assert programs(tmp_path / "p") == ["basic.O0.ouro"], "a project this run did not make stays"
    assert headless(tmp_path, "q", "-import", BASIC, "-noanalysis", "-readOnly") == 0
    assert not (tmp_path / "q").exists(), "a read-only import deletes the project it made"
    assert headless(tmp_path, "r", "-import", BASIC, "-noanalysis", "-deleteProject") == 0
    assert not (tmp_path / "r").exists()


def test_a_script_has_its_project_and_the_file_of_its_program(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "File.py").write_text(
        "file = currentProgram.getDomainFile()\n"
        "println('%s %s %s %s' % (file, file.exists(), file.getParent(), file.isReadOnly()))\n"
        "println('%s %s' % (getState().getProject(), getProjectRootFolder()))\n"
    )
    run = ("-scriptPath", scripts, "-postScript", "File.py", "-noanalysis")
    # An import is saved after its scripts, so they see the file of a program not saved yet.
    assert headless(tmp_path, "proj/bin", "-import", BASIC, *run) == 0
    assert capsys.readouterr().out == "/basic.O0 False None True\nproj proj:/\n"
    assert headless(tmp_path, "proj/bin", "-process", *run) == 0
    assert capsys.readouterr().out == "proj:/bin/basic.O0 True proj:/bin False\nproj proj:/\n"
    (scripts / "Ask.py").write_text(
        'println(askProjectFolder("Folder"))\n'
        'println(askDomainFile("File"))\n'
        'println(askProgram("Program").getDomainFile())\n'
    )
    asks = ("-scriptPath", scripts, "-postScript", "Ask.py")
    assert headless(tmp_path, "proj", *asks, "bin", "/bin/basic.O0", "bin/basic.O0") == 0
    assert capsys.readouterr().out == "proj:/bin\nproj:/bin/basic.O0\nproj:/bin/basic.O0\n"
    assert headless(tmp_path, "proj", *asks, "../bin", "x", "x") == 1
    assert "Invalid DomainFolder: /../bin" in capsys.readouterr().err
    assert headless(tmp_path, "proj", *asks, "bin", "nothing", "x") == 1
    assert "Invalid DomainFile: /nothing" in capsys.readouterr().err
    # A run with no program makes its project all the same, as Ghidra does.
    assert headless(tmp_path, "other", "-scriptPath", scripts, "-postScript", "File.py") == 1
    assert (tmp_path / "other" / ".ouro-project").is_file()


def test_a_folder_that_is_not_a_project_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "notes.txt").write_text("mine")
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis") == 1
    assert [path.name for path in (tmp_path / "p").iterdir()] == ["notes.txt"]
    assert headless(tmp_path, "q", "-process") == 1, "there is no project to process"


def test_delete_project_keeps_the_empty_folder_it_was_given(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis", "-deleteProject") == 0
    assert (tmp_path / "p").is_dir()
    assert not any((tmp_path / "p").iterdir())


def test_a_class_file_says_the_compiler_it_was_read_with(tmp_path: Path) -> None:
    choice = CORPUS / "bytecode" / "Choice.class"
    assert headless(tmp_path, "p", "-import", choice, "-noanalysis") == 0
    with FlatProgramAPI(tmp_path / "p" / "Choice.class.ouro") as api:
        # As Ghidra reads one: JVM's language has one compiler, "default".
        assert api.currentProgram.getCompiler() == "default"


def test_folders_hidden_files_and_mirror(tmp_path: Path) -> None:
    bins = tmp_path / "bins"
    (bins / "sub").mkdir(parents=True)
    for name in ("top", "sub/deep", ".hidden"):
        shutil.copy(BASIC, bins / name)
    assert headless(tmp_path, "p", "-import", bins, "-noanalysis") == 0
    assert programs(tmp_path / "p") == ["bins/top.ouro"]
    assert headless(tmp_path, "q", "-import", bins, "-noanalysis", "-recursive") == 0
    assert programs(tmp_path / "q") == ["bins/sub/deep.ouro", "bins/top.ouro"]
    assert headless(tmp_path, "r", "-import", bins / ".hidden", "-noanalysis") == 0
    assert programs(tmp_path / "r") == [".hidden.ouro"], "a hidden file is imported when named"
    assert headless(tmp_path, "s/in", "-import", BASIC, "-noanalysis", "-mirror") == 0
    mirrored = "/".join(("in", *BASIC.absolute().parts[1:]))
    assert programs(tmp_path / "s") == [f"{mirrored}.ouro"]


def ar(*members: tuple[bytes, bytes]) -> bytes:
    """An `ar` archive, as GNU's tools write one."""
    out = bytearray(b"!<arch>\n")
    for name, data in members:
        out += b"%-16s%-12s%-6s%-6s%-8s%-10d`\n" % (name, b"0", b"0", b"0", b"644", len(data))
        out += data + b"\n" * (len(data) & 1)
    return bytes(out)


@pytest.mark.parametrize(
    ("name", "size"),
    [
        (b"x/", b"-60"),
        (b"x/", b"+0"),
        (b"x/", b""),
        (b"#1/-9", b"0"),
        # More than there is: a name as long as that would be read into memory.
        (b"x/", b"1"),
        (b"//", b"9999999999"),
        (b"#1/9999999999999", b"0"),
        (b"/1", b"0"),
    ],
)
def test_an_archive_with_a_number_that_can_not_be_is_refused(
    tmp_path: Path, name: bytes, size: bytes
) -> None:
    whole = ar((name, b""))
    (tmp_path / "x.a").write_bytes(whole[:56] + b"%-10s" % size + whole[66:])
    with pytest.raises(LoaderError, match="not a whole ar archive"):
        # A few at most: the one of such a file may come again and again.
        list(itertools.islice(members(tmp_path / "x.a", "ar"), 3))


def test_archives_are_gone_into_and_nothing_reaches_out(tmp_path: Path) -> None:
    code = BASIC.read_bytes()
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as zipped:
        zipped.writestr("inner/basic.O0", code)
        zipped.writestr(".hidden/basic.O0", code)
        zipped.writestr("../escape", code)
        link = zipfile.ZipInfo("link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        zipped.writestr(link, "/etc/passwd")
    with tarfile.open(tmp_path / "b.tar", "w") as tarred:
        tarred.add(BASIC, "basic.O0")
        link = tarfile.TarInfo("link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tarred.addfile(link)
    long_names = (b"//", b"a_long_member_name.o/\n")
    (tmp_path / "c.a").write_bytes(ar(long_names, (b"/0", code), (b"short.o/", code)))
    for name in ("a.zip", "b.tar", "c.a"):
        assert headless(tmp_path, "p", "-import", tmp_path / name, "-noanalysis") == 0
    assert programs(tmp_path / "p") == [
        "a.zip/inner/basic.O0.ouro",
        "b.tar/basic.O0.ouro",
        "c.a/a_long_member_name.o.ouro",
        "c.a/short.o.ouro",
    ]
    assert not (tmp_path / "escape").exists() and not (tmp_path / "p" / "escape").exists()


def test_a_file_named_as_one_of_the_projects_is_not_imported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ["basic", "basic.ouro", "basic.ouro-wal", "basic.OURO", "my.ouroboros"]
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as zipped:
        for name in names:
            zipped.writestr(name, BASIC.read_bytes())
    words = ("-import", tmp_path / "a.zip", "-noanalysis", "-overwrite")
    assert headless(tmp_path, "p", *words) == 0
    assert programs(tmp_path / "p") == ["a.zip/basic.ouro", "a.zip/my.ouroboros.ouro"]
    assert capsys.readouterr().err.count("the project keeps files of such a name itself") == 3
    with ProgramDB(tmp_path / "p" / "a.zip" / "basic.ouro") as program:
        assert program.meta("loader") == "elf"


def test_a_program_of_a_project_reads_no_file_but_the_one_beside_it(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "note").write_text("private")
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis") == 0
    with ProgramDB(tmp_path / "p" / "basic.O0.ouro") as program:
        program.set_meta("binary", str(tmp_path / "note"))
    (scripts / "Where.py").write_text("println(str(getProgramFile()))\n")
    capsys.readouterr()
    run = ("-process", "-noanalysis", "-scriptPath", scripts, "-postScript", "Where.py")
    assert headless(tmp_path, "p", *run) == 0
    assert capsys.readouterr().out == f"{tmp_path / 'p' / 'basic.O0'}\n"
    with ProgramDB(tmp_path / "p" / "basic.O0.ouro") as program:
        assert program.meta("binary") == "basic.O0"
    (tmp_path / "p" / "basic.O0").unlink()
    (tmp_path / "p" / "basic.O0").symlink_to(tmp_path / "note")
    assert headless(tmp_path, "p", *run) == 1
    said = capsys.readouterr()
    assert "basic.O0 is a link, and the programs of a project are files of its own" in said.err
    assert not said.out


def test_the_folder_above_is_imported_under_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = tmp_path / "bins" / "inner"
    inner.mkdir(parents=True)
    shutil.copy(BASIC, tmp_path / "bins" / "basic")
    monkeypatch.chdir(inner)
    assert headless(inner, "p", "-import", "..", "-noanalysis") == 0
    assert programs(tmp_path) == ["bins/inner/p/bins/basic.ouro"]


def test_a_raw_blob_by_ghidras_loader_and_its_options(tmp_path: Path) -> None:
    blob = tmp_path / "blob.bin"
    blob.write_bytes(bytes.fromhex("554889e5b8070000005dc3"))
    language = ("-loader", "BinaryLoader", "-processor", "x86:LE:64:default", "-cspec", "gcc")
    placed = ("-loader-baseAddr", "1000", "-loader-blockName", "code")
    assert headless(tmp_path, "p", "-import", blob, *language, *placed) == 0
    with ProgramDB(tmp_path / "p" / "blob.bin.ouro") as program:
        (segment,) = program.segments()
        assert (segment.name, segment.start, program.meta("compiler")) == ("code", 0x1000, "gcc")
        assert program.function_at(0x1000) is not None


def test_a_raw_blob_keeps_the_entry_point_its_options_name(tmp_path: Path) -> None:
    blob = tmp_path / "blob.bin"
    blob.write_bytes(bytes.fromhex("554889e5b8070000005dc3"))
    language = ("-loader", "BinaryLoader", "-processor", "x86:LE:64:default")
    # Ghidra's `BinaryLoader` marks no entry point; `ouro`'s own option names one.
    placed = ("-loader-baseAddr", "1000", "-loader-entry", "0x1004")
    assert headless(tmp_path, "p", "-import", blob, *language, *placed, "-noanalysis") == 0
    with ProgramDB(tmp_path / "p" / "blob.bin.ouro") as program:
        assert [address for address, _ in program.entries()] == [0x1004]


@pytest.mark.parametrize(
    ("words", "named"),
    [
        # An option of Ghidra's loaders that ouro's have nothing for.
        (("-loader-applyLabels", "true"), "applyLabels"),
        # One the ELF loader does not read.
        (("-loader-fileOffset", "0"), "file_offset"),
        # Not what the file is.
        (("-processor", "AARCH64:LE:64:v8A"), "x86:LE:64:default"),
        (("-cspec", "gcc"), "-cspec"),
        (("-processor", "6502:LE:16:default"), "6502"),
        (("-loader", "NoSuchLoader"), "NoSuchLoader"),
        # Ghidra's project server.
        (("-connect", "someone"), "-connect"),
    ],
)
def test_what_cannot_be_done_is_refused_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], words: tuple[str, ...], named: str
) -> None:
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis", *words) == 1
    assert named in capsys.readouterr().err
    assert not list(tmp_path.rglob("*.ouro"))


def test_a_time_limit_stops_analysis_and_a_later_run_goes_on(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "Timed.py").write_text("println(analysisTimeoutOccurred())\n")
    timed = ("-scriptPath", scripts, "-postScript", "Timed.py")
    assert headless(tmp_path, "p", "-import", BASIC, "-analysisTimeoutPerFile", "1e-9", *timed) == 0
    assert capsys.readouterr().out == "True\n"
    assert headless(tmp_path, "p", "-process", *timed) == 0
    assert capsys.readouterr().out == "False\n"
    with FlatProgramAPI(tmp_path / "p" / "basic.O0.ouro") as api:
        assert api.program.execute("SELECT count(*) FROM worklist").fetchone() == (0,)
        assert api.getFunction("gcd") is not None


def test_scripts_share_values_and_choose_where_and_whether(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "Store.py").write_text(
        'if headlessStorageContainsKey("seen"):\n'
        '    println("after " + getStoredHeadlessValue("seen"))\n'
        'storeHeadlessValue("seen", currentProgram.getName())\n'
    )
    (scripts / "Elsewhere.py").write_text(
        'setHeadlessImportDirectory("kept")\nenableHeadlessAnalysis(False)\n'
    )
    bins = tmp_path / "bins"
    bins.mkdir()
    for name in ("a", "b"):
        shutil.copy(BASIC, bins / name)
    run = ("-scriptPath", scripts, "-preScript", "Elsewhere.py", "-preScript", "Store.py")
    assert headless(tmp_path, "p/given", "-import", bins, *run) == 0
    report = capsys.readouterr()
    assert report.out == "after a\n"
    assert "analysis:" not in report.err
    assert programs(tmp_path / "p") == ["kept/bins/a.ouro", "kept/bins/b.ouro"]


def test_what_a_post_script_queues_is_analysed(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "Queue.py").write_text(
        'currentProgram.analysis.schedule("disassemble", getFunction("gcd").entry)\n'
    )
    assert (
        headless(tmp_path, "p", "-import", BASIC, "-scriptPath", scripts, "-postScript", "Queue.py")
        == 0
    )
    assert capsys.readouterr().err.count("analysis:") == 2
    with ProgramDB(tmp_path / "p" / "basic.O0.ouro") as program:
        assert program.execute("SELECT count(*) FROM worklist").fetchone() == (0,)


def test_a_script_that_ends_itself_or_reaches_out(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "Done.py").write_text("raise SystemExit(0)\n")
    (scripts / "Fails.py").write_text("raise SystemExit(3)\n")
    (scripts / "Out.py").write_text('setHeadlessImportDirectory("../out")\n')
    assert headless(tmp_path, "none", "-scriptPath", scripts, "-postScript", "Done.py") == 0
    assert headless(tmp_path, "none", "-scriptPath", scripts, "-postScript", "Fails.py") == 1
    assert "status 3" in capsys.readouterr().err
    out = ("-scriptPath", scripts, "-preScript", "Out.py")
    assert headless(tmp_path, "p", "-import", BASIC, "-noanalysis", *out) == 1
    assert "../out" in capsys.readouterr().err
    assert not list(tmp_path.rglob("*.ouro"))


def test_ask_from_arguments_then_from_properties(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "Ask.py").write_text(
        'println(askString("Name", "Who"))\n'
        'println(askInt("Count", "How many") + 1)\n'
        'println(askYesNo("Go", "Really?"))\n'
        'println(hex(askAddress("Where", "At")))\n'
        'println(askChoices("Pick", "Some", ["x", "y", "z"]))\n'
    )
    run = ("-scriptPath", scripts, "-postScript", "Ask.py")
    assert headless(tmp_path, "none", *run, "ann", "41", "TRUE", "401000", "x;z") == 0
    assert capsys.readouterr().out == "ann\n42\nTrue\n0x401000\n['x', 'z']\n"
    (scripts / "Ask.properties").write_text(
        "# answers\n\nName Who = bob\nCount How many = 0x10\nGo Really? = false\n"
        'Where At = 10\nPick Some = "y"\n'
    )
    assert headless(tmp_path, "none", *run) == 0
    assert capsys.readouterr().out == "bob\n17\nFalse\n0x10\n['y']\n"
    (scripts / "Ask.properties").write_text("Name Who = bob\n")
    assert headless(tmp_path, "none", *run) == 1
    assert "Count How many" in capsys.readouterr().err


def test_properties_lines() -> None:
    text = "! a comment\n# another\n  Spaced   Key  =  some value  \nEmpty =\nlast=1"
    assert read_properties(text) == {"Spaced Key": "some value", "Empty": "", "last": "1"}


def test_a_script_path_comes_before_the_shipped_scripts(
    tmp_path: Path, scripts: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scripts / "ListFunctions.py").write_text('println("mine")\n')
    assert (
        headless(tmp_path, "none", "-scriptPath", scripts, "-postScript", "ListFunctions.py") == 0
    )
    assert capsys.readouterr().out == "mine\n"
    assert headless(tmp_path, "none", "-postScript", "ListFunctions.py") == 1, "it needs a program"
    assert headless(tmp_path, "none", "-postScript", "Missing.java") == 1


def test_decompile_keeps_every_functions_c(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert headless(tmp_path, "p", "-import", BASIC, "-decompile", "-max-cpu", "0") == 0
    assert ", 0 failed" in capsys.readouterr().err
    with ProgramDB(tmp_path / "p" / "basic.O0.ouro") as program:
        assert program.execute("SELECT count(*) FROM decompiled").fetchone()[0] > 0


def test_the_shell_has_a_scripts_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "basic.O0"
    shutil.copy(BASIC, target)
    typed = (
        'println(getFunction("gcd").entry)\ncurrentProgram.getName()\n'
        "from ghidra.program.model.address import AddressSet\nprintln(AddressSet())\n"
        "import pyghidra\nprint(pyghidra.__version__)\ncurrentProgram.getDomainFile()\n"
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
    assert main(["shell", str(target)]) == 0
    printed, said = capsys.readouterr()
    # The program the shell opens is in no project.
    assert "file of a program only where a project or a load opened it" in said
    with ProgramDB(f"{target}.ouro") as program:
        gcd = next(one for one in program.functions() if one.name == "gcd")
    assert f"{gcd.entry}\n" in printed and "'basic.O0'" in printed
    assert "[empty]\n" in printed
    assert "3.2.0\n" in printed


def test_writes_bookmarks_and_removing_a_function(tmp_path: Path) -> None:
    assert headless(tmp_path, "p", "-import", BASIC) == 0
    with FlatProgramAPI(tmp_path / "p" / "basic.O0.ouro") as api:
        gcd = api.getFunction("gcd")
        assert gcd is not None
        start = gcd.entry
        model = bytearray(api.getBytes(start, 64))
        # Ghidra refuses a change of memory under decoded code (`checkRangeForInstructions`),
        # naming the instruction it meets first; a script that patches code clears it first.
        with pytest.raises(MemoryAccessException) as refused:
            api.setBytes(start + 1, b"\0")
        said = refused.value.getMessage()
        assert said == f"Memory change conflicts with instruction at ram:{start:08x}"
        assert api.getBytes(start, 64) == model
        api.clearListing(start, start + 63)
        # Two patches that lie over each other, as the analysis may leave them; a write
        # that reaches the first must take in the second as well.
        api.program.add_patch(start + 2, bytes(range(16)))
        api.program.add_patch(start + 16, b"\xaa" * 8)
        model[2:18] = bytes(range(16))
        model[16:24] = b"\xaa" * 8
        assert api.getBytes(start, 64) == model
        writes = random.Random(30)
        places = [(0, 4)] + [(writes.randrange(60), writes.randrange(1, 20)) for _ in range(200)]
        for at, size in places:
            data = writes.randbytes(min(size, 64 - at))
            api.setBytes(start + at, data)
            model[at : at + len(data)] = data
            assert api.getBytes(start, 64) == model
        with pytest.raises(MemoryAccessException):
            api.setBytes(0, b"\0")
        mark = api.createBookmark(start, "Analysis", "looked at")
        assert api.getBookmarks(start) == [mark]
        api.removeBookmark(mark)
        assert api.getBookmarks(start) == []
        api.removeFunction(gcd)
        assert api.getFunctionAt(start) is None
        # Ghidra's gives nothing back, and where no function is does nothing.
        assert api.removeFunctionAt(start) is None
