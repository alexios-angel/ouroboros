"""`ouro bsim` keeps a database of function signatures, and takes Ghidra's command line.

Where Ghidra's `bsim` prints a line, the line held here is the one its sources print.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main as ouro
from ouroboros.analysis import similarity
from ouroboros.api import bsim, bsim_database, headless
from ouroboros.api.bsim_database import INVALID, BSimError, database_file
from ouroboros.db.program import ProgramDB

NAMES = ("basic.O0", "basic.O2", "data.O0")
LANGUAGE = "x86:LE:64:default"
HINT = 'Execute "ouro bsim" without arguments to display usage details'


@pytest.fixture(scope="module")
def programs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Copies of three small corpus programs, each analysed and sketched once."""
    folder = tmp_path_factory.mktemp("programs")
    files = tmp_path_factory.mktemp("files")
    for name in NAMES:
        shutil.copy(CORPUS / "elf-x86_64" / name, folder / name)
        assert run("generatesigs", folder / name, files, "--config", "medium_nosize") == 0
    return folder


def run(*words: object) -> int:
    return bsim.main([str(word) for word in words])


def lines(text: str) -> list[str]:
    return text.splitlines()


def made(folder: Path, *options: str) -> str:
    url = f"file:{folder / 'db'}"
    assert run("createdatabase", url, "medium_nosize", *options) == 0
    return url


def rows(url: str, sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(database_file(url))) as db:
        return db.execute(sql).fetchall()


def changed(url: str, sql: str, *values: object) -> None:
    with closing(sqlite3.connect(database_file(url))) as db:
        db.execute(sql, values)
        db.commit()


def contents(url: str) -> list[list[tuple[Any, ...]]]:
    """Everything a database holds, but the numbers it gives its rows."""
    joined = (
        " JOIN functions f ON x.function = f.id JOIN executables e ON f.executable = e.id"
        " ORDER BY e.md5, f.entry, x.rowid"
    )
    return [
        rows(url, f"SELECT {', '.join(bsim.RECORD)} FROM executables ORDER BY md5"),
        rows(
            url,
            "SELECT e.md5, f.entry, f.name, f.views FROM functions f"
            " JOIN executables e ON f.executable = e.id ORDER BY e.md5, f.entry",
        ),
        rows(url, f"SELECT e.md5, f.entry, x.band FROM bands x{joined}"),
        rows(url, f"SELECT e.md5, f.entry, x.callee FROM calls x{joined}"),
    ]


def md5(program: Path) -> str:
    return hashlib.md5(program.read_bytes()).hexdigest()


def exe(program: Path) -> str:
    return f"{md5(program)} {program.name} {LANGUAGE} gcc"


def copied(program: Path, folder: Path, name: str | None = None) -> Path:
    """A copy of a program in another folder, with its project file; by another name, the
    copy is read anew."""
    folder.mkdir(parents=True, exist_ok=True)
    copy = folder / (name or program.name)
    shutil.copy(program, copy)
    if name is None:
        shutil.copy(program.with_name(program.name + ".ouro"), folder / (copy.name + ".ouro"))
    return copy


def functions_of(program: Path) -> list[str]:
    database = ProgramDB(program.with_name(program.name + ".ouro"))
    try:
        return [function.name for function in similarity.stored(database)]
    finally:
        database.close()


def test_a_database_is_made_and_described(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    url = f"file:{tmp_path / 'db'}"
    words = ["--name=Corpus", "-o", "me", "-d", "small programs"]
    assert run("createdatabase", url, "medium_32", *words) == 0
    assert lines(capsys.readouterr().out) == [
        "Created database: Corpus",
        "   owner       = me",
        "   description = small programs",
        "   template    = medium_32",
    ]
    assert (tmp_path / "db.sqlite").is_file()
    assert run("getmetadata", url) == 0
    assert lines(capsys.readouterr().out) == [
        "BSim metadata:",
        "   Database:     Corpus",
        "   Owner:        me",
        "   Description:  small programs",
    ]
    assert run("setmetadata", url, "--owner", "you") == 0
    assert lines(capsys.readouterr().out) == [
        "Updated BSim metadata:",
        "   Database:     Corpus",
        "   Owner:        you",
        "   Description:  small programs",
    ]
    assert run("setmetadata", url) == INVALID
    assert "Missing one or more metadata options" in capsys.readouterr().err
    assert run("listdatabases", tmp_path / "db") == 0
    assert lines(capsys.readouterr().out) == [
        f"Found 1 BSim database(s) at {tmp_path / 'db.sqlite'}",
        "   Database:     Corpus",
        "   Owner:        you",
        "   Description:  small programs",
        "   Template:     medium_32",
        "   Call graph:   kept",
        "   Executables:  0",
        "   Functions:    0",
    ]
    # A database is made once, and only from one of Ghidra's templates.
    assert run("createdatabase", url, "medium_32") == 1
    assert run("getmetadata", url) == 0
    assert lines(capsys.readouterr().out)[2] == "   Owner:        you"
    assert run("createdatabase", f"file:{tmp_path / 'other'}", "small_99") == INVALID
    assert not (tmp_path / "other.sqlite").exists()
    # Its name is the file's unless one is given.
    assert run("createdatabase", f"file:{tmp_path / 'deeper' / 'plain'}", "medium_64") == 0
    assert lines(capsys.readouterr().out)[0] == "Created database: plain"


def test_a_database_that_cannot_be_made_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(bsim_database, "SCHEMA", "CREATE TABLE meta (")
    assert run("createdatabase", f"file:{tmp_path / 'db'}", "medium_nosize") == 1
    assert not (tmp_path / "db.sqlite").exists()


def test_a_database_is_named_as_ghidra_names_one():
    assert database_file("file:/C:/dir/db") == Path("C:/dir/db.sqlite")
    assert database_file("file:///abs/db.sqlite") == Path("/abs/db.sqlite")
    assert database_file("file:/dir/my%20db") == Path("/dir/my db.sqlite")
    assert database_file("rel/db") == Path("rel/db.sqlite")
    for url in ("file:/", "ftp:/folder/db", "postgresql://host/db", "file://host/db"):
        with pytest.raises(BSimError) as raised:
            database_file(url)
        assert raised.value.status == INVALID, url


class Console(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_a_database_is_dropped_only_when_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    url = made(tmp_path)
    capsys.readouterr()
    # With no console to ask on, nothing is dropped.
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert run("dropdatabase", url) == 0
    assert lines(capsys.readouterr().out) == ["Could not acquire console"]
    monkeypatch.setattr("sys.stdin", Console("n\n"))
    assert run("dropdatabase", url) == 0
    asked = "Are you sure you want to drop the database? (y/n): "
    assert capsys.readouterr().out == f"{asked}Database NOT dropped\n"
    assert (tmp_path / "db.sqlite").is_file()
    monkeypatch.setattr("sys.stdin", Console("Y\n"))
    assert run("dropdatabase", url) == 0
    assert capsys.readouterr().out == f'{asked}Successfully dropped database "db"\n'
    assert not (tmp_path / "db.sqlite").exists()
    url = made(tmp_path)
    journal = tmp_path / "db.sqlite-journal"
    journal.write_bytes(b"")
    assert run("dropdatabase", "--force", url) == 0
    assert not (tmp_path / "db.sqlite").exists()
    assert not journal.exists()
    # A file it did not make is never dropped.
    other = tmp_path / "other.sqlite"
    with closing(sqlite3.connect(other)) as db:
        db.execute("CREATE TABLE meta (key, value)")
    assert run("dropdatabase", f"file:{tmp_path / 'other'}", "-f") == 1
    assert other.is_file()
    text = tmp_path / "text.sqlite"
    text.write_text("not a database\n")
    capsys.readouterr()
    assert run("dropdatabase", f"file:{tmp_path / 'text'}", "-f") == 1
    assert f"{text} is not a database ouro bsim made" in capsys.readouterr().err
    assert text.is_file()
    assert run("dropdatabase", f"file:{tmp_path / 'missing'}", "-f") == 1


def test_programs_are_added_listed_and_deleted(
    programs: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    url = made(tmp_path)
    low, high = programs / "basic.O0", programs / "basic.O2"
    for program in (low, high):
        assert run("generatesigs", program, "--bsim", url) == 0
    # A program in no project is recorded with the folder it is in.
    assert rows(url, "SELECT name, repository, path FROM executables WHERE name = 'basic.O0'") == [
        ("basic.O0", "", programs.resolve().as_posix())
    ]
    capsys.readouterr()
    assert run("listexes", url) == 0
    assert lines(capsys.readouterr().out) == [*sorted((exe(low), exe(high))), "2 executables found"]
    assert run("listexes", url, "--sortcol", "name", "-l", "1") == 0
    reached = "1 executables found (results limit reached)"
    assert lines(capsys.readouterr().out) == [exe(low), reached]
    assert run("getexecount", url, "--arch", LANGUAGE, "--name", "basic.O2") == 0
    assert lines(capsys.readouterr().out) == ["Matching executable count: 1"]
    assert run("getexecount", url, "--compiler", "gcc") == 0
    assert lines(capsys.readouterr().out) == ["Matching executable count: 2"]
    assert run("getexecount", url, "--arch", "AARCH64:LE:64:v8A") == 0
    assert lines(capsys.readouterr().out) == ["Matching executable count: 0"]
    assert run("getexecount", url, "-m", md5(low), "--compiler", "clang") == 0
    assert lines(capsys.readouterr().out) == ["Matching executable count: 0"]
    # Each function is listed under its executable, as Ghidra lists it.
    names = functions_of(high)
    assert run("listfuncs", url, "--name", "basic.O2") == 0
    listed = [exe(high), *(f"  {name} {exe(high)}" for name in names)]
    assert lines(capsys.readouterr().out) == listed
    assert run("listfuncs", url, "-m", md5(high), "--maxfunc", "2") == 0
    assert lines(capsys.readouterr().out) == listed[:3]
    assert run("listfuncs", url, "--md5", md5(high), "--printjustexe") == 0
    assert lines(capsys.readouterr().out) == [exe(high)]
    assert run("listfuncs", url, "--arch", LANGUAGE) == INVALID
    assert run("listfuncs", url, "--md5", md5(high), "--name", "basic.O2") == INVALID
    assert run("listfuncs", url, "--arch", LANGUAGE, "--name", "nothing") == 0
    assert lines(capsys.readouterr().out) == ["Unable to resolve unique executable"]
    # Ghidra's limits when none is given, and 0 for none at all.
    monkeypatch.setattr(bsim, "LIST_EXES", 1)
    assert run("listexes", url) == 0
    assert lines(capsys.readouterr().out) == [min(exe(low), exe(high)), reached]
    assert run("listexes", url, "-l", "0") == 0
    assert lines(capsys.readouterr().out)[-1] == "2 executables found"
    monkeypatch.setattr(bsim, "LIST_FUNCTIONS", 2)
    assert run("listfuncs", url, "--name", "basic.O2") == 0
    assert lines(capsys.readouterr().out) == listed[:3]
    assert run("listfuncs", url, "--name", "basic.O2", "--maxfunc", "0") == 0
    assert lines(capsys.readouterr().out) == listed
    # A program goes with its functions, bands and calls; the other stays.
    before = rows(url, "SELECT COUNT(*) FROM bands")
    assert run("delete", url, "--name", "basic.O2") == 0
    deleted = f"Successfully deleted basic.O2({len(names)} functions){md5(high)}"
    assert lines(capsys.readouterr().out) == [deleted]
    assert rows(url, "SELECT name FROM executables") == [("basic.O0",)]
    assert rows(url, "SELECT COUNT(*) FROM functions") == [(len(functions_of(low)),)]
    for table in ("bands", "calls"):
        orphans = f"SELECT COUNT(*) FROM {table} WHERE function NOT IN (SELECT id FROM functions)"
        assert rows(url, orphans) == [(0,)]
    assert 0 < rows(url, "SELECT COUNT(*) FROM bands")[0][0] < before[0][0]
    assert run("delete", url, "--name", "basic.O2") == 1
    assert "Unable to uniquely identify: basic.O2" in lines(capsys.readouterr().err)
    # A program is added once, and Ghidra's words say so.
    kept = contents(url)
    assert run("generatesigs", low, "--bsim", url) == 0
    said = f"sigs_{md5(low)}: basic.O0 is already ingested"
    assert said in lines(capsys.readouterr().err)
    assert contents(url) == kept
    # The same bytes for another processor or compiler stop the command.
    for column, words, was in (
        ("arch", "with different architecture field", LANGUAGE),
        ("compiler", "with different compiler field", "gcc"),
    ):
        changed(url, f"UPDATE executables SET {column} = 'other'")
        assert run("generatesigs", low, "--bsim", url) == 1
        assert (
            f"sigs_{md5(low)}: basic.O0 already ingested {words}: other" in capsys.readouterr().err
        )
        changed(url, f"UPDATE executables SET {column} = ?", was)
    assert contents(url) == kept


def test_programs_that_share_a_name_are_told_apart_by_md5(
    programs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    url = made(tmp_path)
    low = programs / "basic.O0"
    other = copied(programs / "basic.O2", tmp_path / "other", "basic.O0")
    for program in (low, other):
        assert run("generatesigs", program, "--bsim", url) == 0
    capsys.readouterr()
    assert run("delete", url, "--name", "basic.O0") == 1
    assert "Unable to uniquely identify: basic.O0" in lines(capsys.readouterr().err)
    assert run("listfuncs", url, "--name", "basic.O0") == 0
    unresolved = ["Unable to resolve unique executable", *sorted((exe(low), exe(other)))]
    assert lines(capsys.readouterr().out) == unresolved
    out = tmp_path / "out"
    out.mkdir()
    assert run("dumpsigs", url, out, "--name", "basic.O0") == 1
    assert "Could not determine unique executable" in capsys.readouterr().err
    assert not any(out.iterdir())
    assert run("dumpsigs", url, tmp_path / "nowhere", "--name", "basic.O0") == 1
    assert f"{tmp_path / 'nowhere'} is not a valid directory" in capsys.readouterr().err
    # Bytes stored under one name, added under another, are said to be stored.
    assert run("generatesigs", programs / "basic.O2", "--bsim", url) == 0
    renamed = f"sigs_{md5(other)}: basic.O2 already ingested with a different name: basic.O0"
    assert renamed in lines(capsys.readouterr().err)
    assert run("delete", url, "--md5", md5(other)) == 0
    assert rows(url, "SELECT md5 FROM executables") == [(md5(low),)]


def test_the_stored_index_finds_what_the_index_in_memory_finds(programs: Path, tmp_path: Path):
    url = made(tmp_path)
    for name in NAMES:
        assert run("generatesigs", programs / name, "--bsim", url) == 0
    with closing(sqlite3.connect(database_file(url))) as db:
        stored = [
            similarity.Sketched(project, entry, name, json.loads(views))
            for project, entry, name, views in db.execute(
                "SELECT e.name, f.entry, f.name, f.views FROM functions f"
                " JOIN executables e ON f.executable = e.id ORDER BY f.id"
            )
        ]
        index = similarity.Index(stored)
        everything = []
        for function in stored:
            ours = {(row[0], row[1]) for row in bsim.candidates(db, function.views)}
            theirs = index.candidates(function)
            assert ours == {(other.project, other.entry) for other in theirs}
            everything.append(len(theirs) == len(stored))
            found = bsim.nearest(db, function.views, 5, 0.0)
            assert [(likeness.score, project, entry) for likeness, project, entry, _ in found] == [
                (likeness.score, other.project, other.entry)
                for likeness, other in index.nearest(function, 5)
            ]
    # Both ways of choosing are taken: by the bands, and every function.
    assert set(everything) == {True, False}


def test_signature_files_carry_programs_between_databases(
    programs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    program = programs / "basic.O0"
    folder = tmp_path / "sigs"
    # A folder that is not there is made, one level, as Ghidra makes it.
    assert run("generatesigs", program, folder, "--config", "medium_nosize") == 0
    written = folder / f"sigs_{md5(program)}"
    first = written.read_bytes()
    capsys.readouterr()
    assert run("generatesigs", program, folder, "--config", "medium_nosize") == 0
    said = lines(capsys.readouterr().err)
    assert "Signature file already exists for: basic.O0" in said
    assert "Generating signatures for: basic.O0" not in said
    written.write_bytes(b"")
    assert run("generatesigs", program, folder, "-c", "medium_nosize", "--overwrite") == 0
    assert "Generating signatures for: basic.O0" in lines(capsys.readouterr().err)
    assert written.read_bytes() == first
    deeper = tmp_path / "a" / "b"
    assert run("generatesigs", program, deeper, "-c", "medium_nosize") == 1
    assert f"Unable to create temp directory: {deeper}" in capsys.readouterr().err
    assert run("generatesigs", program, written, "-c", "medium_nosize") == 1
    assert f"{written}: is not a directory" in capsys.readouterr().err
    # Committed, the file gives what adding the program itself gives.
    direct = made(tmp_path / "a")
    assert run("generatesigs", program, "--bsim", direct) == 0
    later = made(tmp_path / "b")
    assert run("commitsigs", later, folder) == 0
    assert contents(later) == contents(direct)
    # A database gives the file back.
    out = tmp_path / "out"
    out.mkdir()
    assert run("dumpsigs", later, out, "--name", "basic.O0") == 0
    assert (out / written.name).read_bytes() == first
    # The project and path a file records can be put aside for others.
    moved = made(tmp_path / "c")
    assert run("commitsigs", moved, folder, "--override", "ghidra:/elsewhere/project?/bin/b/") == 0
    assert rows(moved, "SELECT repository, path FROM executables") == [
        ("ghidra:/elsewhere/project", "bin/b")
    ]
    top = made(tmp_path / "top")
    assert run("commitsigs", top, folder, "--override", "ghidra:/elsewhere/project") == 0
    assert rows(top, "SELECT repository, path FROM executables") == [
        ("ghidra:/elsewhere/project", "")
    ]
    assert run("commitsigs", top, folder, "--override", "/elsewhere/project") == INVALID
    assert run("commitsigs", made(tmp_path / "d"), folder, "-m", "0" * 32) == 1
    capsys.readouterr()
    # The same bytes from another project stop the command; from another folder, they are
    # only said to be stored.
    assert run("commitsigs", later, folder, "--override", "ghidra:/elsewhere/project") == 1
    stopped = f"sigs_{md5(program)}: basic.O0 already ingested from a different repository: "
    assert stopped in capsys.readouterr().err
    copy = copied(program, tmp_path / "elsewhere")
    assert run("generatesigs", copy, "--bsim", later) == 0
    stored = programs.resolve().as_posix()
    elsewhere = f"sigs_{md5(program)}: basic.O0 already ingested under a different path: {stored}"
    assert elsewhere in lines(capsys.readouterr().err)
    assert contents(later) == contents(direct)
    # Written and added in one command.
    both = made(tmp_path / "e")
    assert run("generatesigs", program, folder, "--bsim", both, "--commit") == 0
    assert contents(both) == contents(direct)
    # Written only, from a database that is named; one that is not there stops it.
    only = made(tmp_path / "f")
    files = tmp_path / "files"
    assert run("generatesigs", program, files, "--bsim", only) == 0
    assert (files / written.name).read_bytes() == first
    assert rows(only, "SELECT COUNT(*) FROM executables") == [(0,)]
    gone = f"file:{tmp_path / 'missing'}"
    assert run("generatesigs", program, tmp_path / "more", "--bsim", gone) == 1
    assert not (tmp_path / "more" / written.name).exists()
    # What Ghidra does not take.
    capsys.readouterr()
    for words, message in (
        ([folder], "Must specify either --bsim or --config option"),
        (["--config", "medium_nosize"], "--config writes files only"),
        ([folder, "-c", "medium_nosize", "-b", both], "--bsim and --config options may not"),
        (["--bsim", both, "--overwrite"], "Invalid option use: --overwrite"),
        ([folder, "-c", "medium_nosize", "--commit"], "Invalid option use with --config option"),
        ([folder, "--config", "large_99"], "Unknown template: large_99"),
    ):
        assert run("generatesigs", program, *words) == INVALID, words
        assert message in capsys.readouterr().err, words
    assert run("commitsigs", both, tmp_path / "nothing") == 1
    assert f"Commit directory does not exist: {tmp_path / 'nothing'}" in capsys.readouterr().err
    assert run("commitsigs", both, written) == 1
    assert f"{written}: is not a directory" in capsys.readouterr().err
    empty = tmp_path / "empty"
    empty.mkdir()
    assert run("commitsigs", both, empty) == 1
    assert f"No signature files found in {empty}" in capsys.readouterr().err
    # A file this command did not write is refused by name.
    for text in ("<description/>\n", '{"kind": "other"}\n'):
        (empty / "sigs_0").write_text(text)
        assert run("commitsigs", both, empty) == 1
        assert "sigs_0: not a file ouro bsim wrote" in capsys.readouterr().err


def test_updates_bring_names_up_to_date(
    programs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    program = copied(programs / "basic.O0", tmp_path)
    url = made(tmp_path)
    assert run("generatesigs", program, "--bsim", url) == 0
    capsys.readouterr()
    assert run("generateupdates", program, "--bsim", url) == 0
    assert capsys.readouterr().err == (
        f"going on with {program}.ouro\nGenerating metadata for: basic.O0\nNo changes\n"
    )
    with closing(sqlite3.connect(tmp_path / "basic.O0.ouro")) as project:
        project.execute("UPDATE functions SET name = 'greatest' WHERE name = 'gcd'")
        project.commit()
    folder = tmp_path / "updates"
    folder.mkdir()
    assert run("generateupdates", program, folder, "--bsim", url) == 0
    # Written, and not yet applied.
    assert rows(url, "SELECT COUNT(*) FROM functions WHERE name = 'gcd'") == [(1,)]
    capsys.readouterr()
    assert run("commitupdates", url, folder) == 0
    assert "Updated 1 functions" in lines(capsys.readouterr().err)
    assert rows(url, "SELECT COUNT(*) FROM functions WHERE name IN ('gcd', 'greatest')") == [(1,)]
    assert rows(url, "SELECT COUNT(*) FROM functions WHERE name = 'greatest'") == [(1,)]
    # A program read from elsewhere is recorded there.
    moved = copied(program, tmp_path / "moved")
    assert run("generateupdates", moved, "--bsim", url) == 0
    assert lines(capsys.readouterr().err)[2:] == ["Updated 1 executables"]
    assert rows(url, "SELECT path FROM executables") == [(moved.parent.resolve().as_posix(),)]
    # The functions the database does not have are named, three at most.
    known = rows(url, "SELECT entry, name FROM functions ORDER BY entry")
    for count in (3, 4):
        for entry, _ in known[:count]:
            changed(url, "DELETE FROM functions WHERE entry = ?", entry)
        assert run("commitupdates", url, folder) == 0
        said = [line for line in lines(capsys.readouterr().err) if line.startswith("Could not")]
        missing = [f"Could not update function {name}" for _, name in known[:3]]
        assert said == (missing if count == 3 else ["Could not find 4 functions", *missing])
    # An update adds nothing.
    empty = made(tmp_path / "empty")
    assert run("commitupdates", empty, folder) == 0
    assert "Unable to find executable: basic.O0" in lines(capsys.readouterr().err)
    assert rows(empty, "SELECT COUNT(*) FROM executables") == [(0,)]
    assert run("commitupdates", empty, tmp_path / "nothing") == 1
    empty_folder = tmp_path / "none"
    empty_folder.mkdir()
    assert run("commitupdates", empty, empty_folder) == 1
    assert f"No update files found in {empty_folder}" in capsys.readouterr().err


def test_a_project_is_named_by_its_ghidra_url(
    programs: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    location = tmp_path / "projects"
    location.mkdir()
    imported = ["-import", programs / "basic.O0", "-noanalysis"]
    assert headless.main([str(word) for word in (location, "p/bin", *imported)]) == 0
    root = (location / "p").resolve().as_posix()
    url = made(tmp_path)
    assert run("generatesigs", f"ghidra:{root}?/bin", "--bsim", url) == 0
    # Ghidra records the folder a program is in, with no slash at either end.
    record = [("basic.O0", f"ghidra:{root}", "bin")]
    assert rows(url, "SELECT name, repository, path FROM executables") == record
    # A program being imported, and a project file whose program is gone, are not read.
    copied(programs / "basic.O2", location / "p" / headless.WORK)
    shutil.copy(programs / "data.O0.ouro", location / "p" / "bin" / "data.O0.ouro")
    whole = made(tmp_path / "whole")
    assert run("generatesigs", f"ghidra:{root}", "--bsim", whole) == 0
    assert rows(whole, "SELECT name, repository, path FROM executables") == record
    # A program in the project's top folder has no path.
    assert headless.main([str(word) for word in (location, "q", *imported)]) == 0
    top = made(tmp_path / "top")
    assert run("generatesigs", f"ghidra:{(location / 'q').resolve().as_posix()}", "-b", top) == 0
    assert rows(top, "SELECT path FROM executables") == [("",)]
    # An update reads the program analysed, as a signature does.
    assert headless.main([str(word) for word in (location, "u", *imported)]) == 0
    capsys.readouterr()
    assert (
        run("generateupdates", f"ghidra:{(location / 'u').resolve().as_posix()}", "-b", whole) == 0
    )
    assert "contains no functions with bodies" not in capsys.readouterr().err
    # Programs are read in the order of their names, and a link to a folder is not followed.
    both = ["-import", programs / "data.O0", programs / "basic.O0", "-noanalysis"]
    assert headless.main([str(word) for word in (location, "r", *both)]) == 0
    copied(programs / "basic.O2", tmp_path / "linked")
    (location / "r" / "linked").symlink_to(tmp_path / "linked", target_is_directory=True)
    ordered = made(tmp_path / "ordered")
    real = Path.iterdir
    with monkeypatch.context() as backwards:
        backwards.setattr(Path, "iterdir", lambda self: iter(sorted(real(self), reverse=True)))
        assert (
            run("generatesigs", f"ghidra:{(location / 'r').resolve().as_posix()}", "-b", ordered)
            == 0
        )
    assert rows(ordered, "SELECT name FROM executables ORDER BY id") == [
        ("basic.O0",),
        ("data.O0",),
    ]
    monkeypatch.chdir(location)
    relative = made(tmp_path / "relative")
    assert run("generatesigs", "ghidra:p?/bin", "--bsim", relative) == 0
    assert rows(relative, "SELECT repository FROM executables") == [(f"ghidra:{root}",)]
    capsys.readouterr()
    for words, status, message in (
        (["ghidra://server/repository"], INVALID, "ouro has no Ghidra server"),
        ([f"ghidra:{root}?/elsewhere"], 1, "the project has no folder elsewhere"),
        ([f"ghidra:{location.as_posix()}"], 1, f"{location} is not a project"),
        (["http://server/repository"], INVALID, "URL is not ghidra protocol: http://server"),
        ([tmp_path / "nothing"], 1, f"{tmp_path / 'nothing'}: no such program or project"),
    ):
        assert run("generatesigs", *words, "--bsim", url) == status, words
        assert message in capsys.readouterr().err, words


def test_a_query_says_what_each_view_found(
    programs: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    url = made(tmp_path)
    low, high = programs / "basic.O0", programs / "basic.O2"
    for program in (low, high):
        assert run("generatesigs", program, "--bsim", url) == 0
    capsys.readouterr()
    assert run("query", url, high, "--function", "gcd", "--max", "1") == 0
    printed = lines(capsys.readouterr().out)
    assert len(printed) == 2
    assert printed[0].startswith("gcd 0x")
    # Each view says what it found and how much it counted.
    assert printed[1].startswith("  1.00  basic.O2:gcd  opcode 1.00 x ")
    assert "  graph 1.00 x " in printed[1]
    # A function is named by its address too.
    assert run("query", url, high, "-f", printed[0].split()[1], "--max", "1") == 0
    assert lines(capsys.readouterr().out) == printed
    assert run("query", url, high, "-f", "gcd", "--max", "0", "--similarity", "0") == 0
    every = lines(capsys.readouterr().out)[1:]
    scores = [float(line.split()[0]) for line in every]
    assert len(every) > 1 and scores == sorted(scores, reverse=True)
    # A function nothing is like enough to prints nothing.
    assert run("query", url, high, "-f", "gcd", "--similarity", "1.01") == 0
    assert capsys.readouterr().out == ""
    # How many, and how alike, unless told.
    monkeypatch.setattr(bsim, "MATCHES", 1)
    assert run("query", url, high, "-f", "gcd", "--similarity", "0") == 0
    assert lines(capsys.readouterr().out) == printed
    monkeypatch.setattr(bsim, "LEAST", 1.01)
    assert run("query", url, high, "-f", "gcd") == 0
    assert capsys.readouterr().out == ""
    assert run("query", url, high, "-f", "nothing") == 1
    assert "no function nothing" in capsys.readouterr().err


def test_calls_are_kept_unless_asked_not_to(
    programs: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    program = programs / "basic.O2"
    kept = made(tmp_path / "kept")
    assert run("generatesigs", program, "--bsim", kept) == 0
    capsys.readouterr()
    assert run("listfuncs", kept, "--name", "basic.O2", "--callgraph", "--printjustexe") == 0
    printed = lines(capsys.readouterr().out)
    assert printed[0] == "Library functions called:"
    assert "  strtol" in printed
    assert printed[1:] == sorted(set(printed[1:]))
    assert run("listfuncs", kept, "--name", "basic.O2", "--callgraph") == 0
    assert lines(capsys.readouterr().out)[0] == exe(program)
    none = made(tmp_path / "none", "--nocallgraph")
    assert run("generatesigs", program, "--bsim", none) == 0
    assert rows(none, "SELECT COUNT(*) FROM calls") == [(0,)]
    capsys.readouterr()
    assert run("listfuncs", none, "--name", "basic.O2", "--callgraph", "--printjustexe") == 0
    assert "keeps no calls" in capsys.readouterr().err
    assert run("listdatabases", none) == 0
    assert "   Call graph:   not kept" in lines(capsys.readouterr().out)
    # A library function is kept once for each function that calls it, in the order it is
    # first called, and a system call is no library function.

    def called(analysis: object, entry: int) -> tuple[list[str], list[int]]:
        return ["puts", "syscall write", "puts", "abort"], []

    monkeypatch.setattr(similarity, "direct_calls", called)
    once = made(tmp_path / "once")
    assert run("generatesigs", copied(program, tmp_path / "copy"), "--bsim", once) == 0
    (count,) = rows(once, "SELECT COUNT(*) FROM functions")[0]
    assert rows(once, "SELECT callee, COUNT(*) FROM calls GROUP BY callee") == [
        ("abort", count),
        ("puts", count),
    ]
    capsys.readouterr()
    assert run("listfuncs", once, "--name", "basic.O2", "--callgraph", "--printjustexe") == 0
    assert lines(capsys.readouterr().out) == ["Library functions called:", "  abort", "  puts"]
    out = tmp_path / "out"
    out.mkdir()
    assert run("dumpsigs", once, out, "--name", "basic.O2") == 0
    (dumped,) = out.iterdir()
    functions = dumped.read_text().splitlines()[1:]
    assert len(functions) == count
    assert all(json.loads(line)["calls"] == ["puts", "abort"] for line in functions)


def test_a_program_with_no_functions_is_not_added(
    programs: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    url = made(tmp_path)

    def nothing(analysis: object) -> Iterator[dict[str, Any]]:
        return iter(())

    monkeypatch.setattr(bsim, "signatures", nothing)
    capsys.readouterr()
    assert run("generatesigs", programs / "basic.O0", "--bsim", url) == 0
    assert "basic.O0 contains no functions with signatures" in lines(capsys.readouterr().err)
    assert rows(url, "SELECT COUNT(*) FROM executables") == [(0,)]
    folder = tmp_path / "sigs"
    assert run("generatesigs", programs / "basic.O0", folder, "-c", "medium_nosize") == 0
    assert not any(folder.iterdir())
    # A file that holds no function is not added either, and is named as it is.
    bsim.write_lines(folder / "sigs_renamed", dict.fromkeys(bsim.RECORD, "x"), [])
    capsys.readouterr()
    assert run("commitsigs", url, folder) == 0
    assert "sigs_renamed: does not define any functions" in lines(capsys.readouterr().err)
    assert rows(url, "SELECT COUNT(*) FROM executables") == [(0,)]


def test_a_program_that_is_not_machine_code_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    url = made(tmp_path)
    source = tmp_path / "tiny.py"
    source.write_text("def f(x):\n    return x + 1\n")
    capsys.readouterr()
    assert run("generatesigs", source, "--bsim", url) == 1
    said = capsys.readouterr().err
    assert "Program signature generation failure: tiny.py: functions are compared" in said
    assert rows(url, "SELECT COUNT(*) FROM executables") == [(0,)]


def test_a_stopped_run_keeps_whole_programs_only(
    programs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    url = made(tmp_path)
    assert run("generatesigs", programs / "basic.O2", "--bsim", url) == 0
    kept = contents(url)
    real = bsim.band_keys
    called = 0

    def stopped(views: dict[str, Any]) -> list[str]:
        nonlocal called
        called += 1
        if called == 3:
            raise KeyboardInterrupt
        return real(views)

    monkeypatch.setattr(bsim, "band_keys", stopped)
    assert run("generatesigs", programs / "basic.O0", "--bsim", url) == bsim.INTERRUPTED
    assert contents(url) == kept
    # A file being written is not left half written.

    def interrupted(analysis: object) -> Iterator[dict[str, Any]]:
        yield {"entry": 1, "name": "f", "views": {}, "calls": []}
        raise KeyboardInterrupt

    folder = tmp_path / "sigs"
    assert run("generatesigs", programs / "basic.O0", folder, "-c", "medium_nosize") == 0
    (written,) = folder.iterdir()
    first = written.read_bytes()
    monkeypatch.setattr(bsim, "signatures", interrupted)
    fresh = tmp_path / "fresh"
    assert run("generatesigs", programs / "basic.O0", fresh, "-c", "medium_nosize") == 130
    assert not any(fresh.iterdir())
    # And a file written over is kept as it was.
    words = ["-c", "medium_nosize", "--overwrite"]
    assert run("generatesigs", programs / "basic.O0", folder, *words) == 130
    assert list(folder.iterdir()) == [written]
    assert written.read_bytes() == first


def test_what_ghidra_does_with_a_server_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    url = made(tmp_path)
    capsys.readouterr()
    for command in bsim.REFUSED:
        assert run(command, url, "x") == INVALID
        assert capsys.readouterr().err.startswith(f"ouro bsim: {command}: ")
    for words, message in (
        (["listexes", url, "--user", "admin"], "--user: a file database has no users"),
        (["listexes", url, "-u", "admin"], "-u: a file database has no users"),
        (["listexes", url, "--cert=me.pem"], "--cert: a file database has no users"),
        (["listexes", "postgresql://host/db"], "ouro connects to no server"),
        (["listexes", "elastic://host/db"], "ouro connects to no server"),
        (["listexes", "ftp:/folder/db"], "Invalid URL specified: ftp:/folder/db"),
        (["listfuncs", url, "--md5", "0" * 32, "--printselfsig"], "no self-significance"),
        (["listexes", url, "--limit", "-1"], "Negative value not permitted: -1"),
        (["listexes", url, "--limit", "x"], "Invalid integer value specified: x"),
        (["nothing", url], "invalid choice: 'nothing'"),
    ):
        assert run(*words) == INVALID, words
        said = lines(capsys.readouterr().err)
        assert said[0].startswith("ouro bsim: ") and message in said[0], said
        assert said[1:] == [HINT], said
    assert run("getmetadata", f"file:{tmp_path / 'missing'}") == 1
    assert lines(capsys.readouterr().err) == [
        f"ouro bsim: no database {tmp_path / 'missing'}.sqlite"
    ]
    assert run() == 0
    assert "createdatabase" in capsys.readouterr().out


def test_it_is_ghidras_bsim_by_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    url = f"file:{tmp_path / 'db'}"
    assert ouro(["ghidra", "bsim", "createdatabase", url, "medium_nosize"]) == 0
    assert ouro(["bsim", "getmetadata", url]) == 0
    assert "   Database:     db" in lines(capsys.readouterr().out)
    # Ghidra's server for BSim is not here, and says so.
    assert ouro(["ghidra", "bsim_ctl", "start", str(tmp_path)]) == 2
    assert "bsim_ctl: it runs a PostgreSQL server" in capsys.readouterr().err
