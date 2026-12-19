"""`ouro bsim`, after Ghidra's `bsim`: a database of function signatures.

    bsim <command> <bsimURL | ghidraURL> [parameters...] [options...]

A database is one SQLite file. Ghidra's URL of a local database names it, so that
`file:/<folder>/<name>` is the file `/<folder>/<name>.sqlite`; a path names it too. It
keeps each program's functions with the sketches section 17 makes of them
(`analysis/similarity.py`), and the bands those sketches are found by as a table of their
own, so a query compares a function only with those that share a band.

The commands and options are Ghidra's, as its own `bsim` spells them, for a local
database. A program is named as Ghidra names one, by the URL of a local project,
`ghidra:/<folder>/<project>[?/<folder-path>]` (a project `ouro headless` made), or by a
path: a program, its `.ouro` file, or a project's folder. `query` is `ouro`'s own: Ghidra
asks a database from its scripts and its window, not from this command. What Ghidra does
with a server, a password, or a thing `ouro` does not keep is refused by name.

The exit status is Ghidra's: 0, 22 for a command line or URL that cannot be taken, and 1
for any other error.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import itertools
import json
import os
import sqlite3
import sys
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Any, NoReturn
from urllib.parse import unquote, urlsplit

from ouroboros.analysis import similarity
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.api.headless import MARK, SUFFIX
from ouroboros.core.registry import PluginError
from ouroboros.loaders.common import LoaderError, open_project

# Ghidra's status for a command line or URL it cannot take (EINVAL).
INVALID = 22
# The exit status of a command the user interrupted.
INTERRUPTED = 130
# Ghidra's templates for a new database. They set how Ghidra's own vectors are made; the
# sketches here are made one way, whichever is named.
TEMPLATES = ("large_32", "medium_32", "medium_64", "medium_cpool", "medium_nosize")
# The suffix of a database's file, added to the name its URL gives.
DATABASE = ".sqlite"
# What a database's `meta` table says it is, and the layout of its tables.
KIND, LAYOUT = "ouro bsim", "1"
# What the first line of a signature or update file says it is.
FILE_KIND = "ouro bsim signatures"
# How many executables `listexes`, and functions `listfuncs`, print unless told.
LIST_EXES, LIST_FUNCTIONS = 20, 1000
# How many matches `query` prints for a function, and the least score it prints.
MATCHES, LEAST = 10, similarity.ALIKE
# Ghidra's servers, which a URL can name and `ouro` never connects to.
SERVERS = ("postgresql", "https", "elastic")
# Ghidra's commands that have no meaning here, with the reason.
REFUSED = {
    "addexecategory": "ouro gives a program no categories, so a database has none to keep",
    "addfunctiontag": "ouro gives a function no tags, so a database has none to keep",
    "dropindex": "not supported by a file database; its index is kept as functions are added",
    "rebuildindex": "not supported by a file database; its index is kept as functions are added",
    "prewarm": "not supported by a file database",
    "changepassword": "a file database has no password",
}
# What a database and a file record of an executable, in this order.
RECORD = ("md5", "name", "arch", "compiler", "repository", "path")
# How a program in the database may differ from the same bytes added again, in the order
# Ghidra looks; a difference in one of the first three stops the command.
DIFFERENCES = (
    ("arch", "with different architecture field", True),
    ("compiler", "with different compiler field", True),
    ("repository", "from a different repository", True),
    ("name", "with a different name", False),
    ("path", "under a different path", False),
)

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE executables (
    id INTEGER PRIMARY KEY,
    md5 TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    arch TEXT NOT NULL,
    compiler TEXT NOT NULL,
    repository TEXT NOT NULL,
    path TEXT NOT NULL
);
CREATE TABLE functions (
    id INTEGER PRIMARY KEY,
    executable INTEGER NOT NULL REFERENCES executables (id) ON DELETE CASCADE,
    entry INTEGER NOT NULL,
    name TEXT NOT NULL,
    views TEXT NOT NULL,
    UNIQUE (executable, entry)
);
CREATE TABLE bands (
    band TEXT NOT NULL,
    function INTEGER NOT NULL REFERENCES functions (id) ON DELETE CASCADE
);
CREATE INDEX bands_by_band ON bands (band);
CREATE INDEX bands_by_function ON bands (function);
CREATE TABLE calls (
    function INTEGER NOT NULL REFERENCES functions (id) ON DELETE CASCADE,
    callee TEXT NOT NULL
);
CREATE INDEX calls_by_function ON calls (function);
"""

Line = dict[str, Any]


class BSimError(Exception):
    """A command that cannot be done, and the status it ends with."""

    def __init__(self, message: str, status: int = 1) -> None:
        super().__init__(message)
        self.status = status


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise BSimError(message, INVALID)


def say(text: str) -> None:
    print(text, file=sys.stderr)


def _local(path: str) -> Path:
    """The path of a local URL; Ghidra writes a drive as /C:/folder."""
    if len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return Path(path)


# Databases


def database_file(url: str) -> Path:
    """The file a BSim URL names: `file:/<folder>/<name>` is `/<folder>/<name>.sqlite`."""
    parts = urlsplit(url)
    if len(parts.scheme) <= 1:
        # A path, perhaps with a drive letter.
        path = Path(url)
    elif parts.scheme == "file" and not parts.netloc:
        path = _local(unquote(parts.path))
    elif parts.scheme in SERVERS:
        raise BSimError(
            f"{url}: ouro connects to no server; a database is a file, file:/<folder>/<name>",
            INVALID,
        )
    else:
        raise BSimError(f"Invalid URL specified: {url}", INVALID)
    if not path.name:
        raise BSimError(f"{url} names no database", INVALID)
    return path if path.suffix == DATABASE else path.with_name(path.name + DATABASE)


def short_name(path: Path) -> str:
    """A database's name, as its URL gives it."""
    return path.name.removesuffix(DATABASE)


@contextmanager
def connected(url: str) -> Generator[sqlite3.Connection]:
    """The database a URL names, open; it must be one this command made."""
    path = database_file(url)
    if not path.is_file():
        raise BSimError(f"no database {path}")
    with closing(sqlite3.connect(path)) as db:
        try:
            kind = dict(db.execute("SELECT key, value FROM meta WHERE key IN ('kind', 'layout')"))
        except sqlite3.DatabaseError:
            kind = {}
        if kind != {"kind": KIND, "layout": LAYOUT}:
            raise BSimError(f"{path} is not a database ouro bsim made")
        # A deleted executable takes its functions, bands and calls with it.
        db.execute("PRAGMA foreign_keys = ON")
        yield db


def meta(db: sqlite3.Connection) -> dict[str, str]:
    return dict(db.execute("SELECT key, value FROM meta"))


def described(values: dict[str, str]) -> None:
    print(f"   Database:     {values['name']}")
    print(f"   Owner:        {values['owner']}")
    print(f"   Description:  {values['description']}")


def create(args: argparse.Namespace) -> int:
    if args.config_template not in TEMPLATES:
        raise BSimError(
            f"Unknown template: {args.config_template}; Ghidra's are {', '.join(TEMPLATES)}",
            INVALID,
        )
    path = database_file(args.url)
    if path.exists():
        raise BSimError(f"Unable to create database: {path} exists")
    values = {
        "kind": KIND,
        "layout": LAYOUT,
        "name": short_name(path) if args.name is None else args.name,
        "owner": args.owner or "",
        "description": args.description or "",
        "template": args.config_template,
        "callgraph": "0" if args.nocallgraph else "1",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(path)) as db:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO meta VALUES (?, ?)", values.items())
            db.commit()
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    print(f"Created database: {values['name']}")
    print(f"   owner       = {values['owner']}")
    print(f"   description = {values['description']}")
    print(f"   template    = {values['template']}")
    say(f"{args.prog}: the template is kept; the sketches are made one way whichever is named")
    return 0


def drop(args: argparse.Namespace) -> int:
    path = database_file(args.url)
    # Opened first, so that only a file this command made is ever deleted.
    with connected(args.url):
        pass
    if not args.force:
        if not sys.stdin.isatty():
            print("Could not acquire console")
            return 0
        print("Are you sure you want to drop the database? (y/n): ", end="", flush=True)
        if sys.stdin.readline().strip().lower() != "y":
            print("Database NOT dropped")
            return 0
    for leftover in ("-journal", "-wal", "-shm"):
        path.with_name(path.name + leftover).unlink(missing_ok=True)
    path.unlink()
    print(f'Successfully dropped database "{short_name(path)}"')
    return 0


def list_databases(args: argparse.Namespace) -> int:
    with connected(args.url) as db:
        values = meta(db)
        (executables,) = db.execute("SELECT COUNT(*) FROM executables").fetchone()
        (functions,) = db.execute("SELECT COUNT(*) FROM functions").fetchone()
    print(f"Found 1 BSim database(s) at {database_file(args.url)}")
    described(values)
    print(f"   Template:     {values['template']}")
    print(f"   Call graph:   {'kept' if values['callgraph'] == '1' else 'not kept'}")
    print(f"   Executables:  {executables}")
    print(f"   Functions:    {functions}")
    return 0


def get_metadata(args: argparse.Namespace) -> int:
    with connected(args.url) as db:
        values = meta(db)
    print("BSim metadata:")
    described(values)
    return 0


def set_metadata(args: argparse.Namespace) -> int:
    given = {"name": args.name, "owner": args.owner, "description": args.description}
    if all(value is None for value in given.values()):
        raise BSimError(
            "Missing one or more metadata options: --name, --owner, --description", INVALID
        )
    with connected(args.url) as db:
        db.executemany(
            "UPDATE meta SET value = ? WHERE key = ?",
            [(value, key) for key, value in given.items() if value is not None],
        )
        db.commit()
        values = meta(db)
    print("Updated BSim metadata:")
    described(values)
    return 0


# Programs


@dataclass(frozen=True, slots=True)
class Source:
    """A program to read (its project file, or a binary that has none yet), and the
    repository and path recorded for it: the project's URL and the folder in it, or for a
    program in no project, nothing and the folder it is in."""

    target: Path
    repository: str
    path: str


def ghidra_url(text: str) -> tuple[Path, str] | None:
    """A local Ghidra URL's project folder and the folder in it; None for a path."""
    parts = urlsplit(text)
    if len(parts.scheme) <= 1:
        return None
    if parts.scheme != "ghidra":
        raise BSimError(f"URL is not ghidra protocol: {text}", INVALID)
    if parts.netloc:
        raise BSimError(
            f"{text}: ouro has no Ghidra server; name a local project, ghidra:/<folder>/<name>",
            INVALID,
        )
    return _local(unquote(parts.path)), parts.query.removeprefix("/")


def sources(where: str) -> list[Source]:
    """The programs a Ghidra URL or a path names."""
    found = ghidra_url(where)
    if found is None:
        path = Path(where)
        if path.is_file():
            return [Source(path, "", path.resolve().parent.as_posix())]
        if not path.is_dir():
            raise BSimError(f"{where}: no such program or project")
        found = path, ""
    root, folder = found
    if not (root / MARK).is_file():
        raise BSimError(f"{root} is not a project")
    start = root.joinpath(*PurePosixPath(folder).parts)
    if not start.is_dir():
        raise BSimError(f"the project has no folder {folder}")
    repository = project_url(root)
    return [
        Source(path, repository, project_folder(path.parent.relative_to(root).as_posix()))
        for path in _programs(start)
    ]


def project_url(root: Path) -> str:
    """A project's URL as Ghidra records it, ghidra:/<folder>/<name>."""
    text = root.resolve().as_posix()
    return "ghidra:" + (text if text.startswith("/") else "/" + text)


def project_folder(folder: str) -> str:
    """A folder of a project, given with no slash in front, as Ghidra records the path of a
    program in it: with none at the end either, and the project's top folder as nothing."""
    folder = folder.removesuffix("/")
    return "" if folder == "." else folder


def _programs(folder: Path) -> Iterator[Path]:
    """The project files in a project's folder and the folders under it, by name."""
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_dir() and not entry.is_symlink():
            yield from _programs(entry)
        elif entry.suffix == SUFFIX and entry.with_suffix("").is_file():
            yield entry


@contextmanager
def opened(source: Source) -> Generator[Analysis]:
    program = open_project(source.target)
    analysis = Analysis(program)
    try:
        yield analysis
    finally:
        analysis.close()
        program.close()


def executable(analysis: Analysis, source: Source) -> dict[str, str]:
    """What a database records of a program."""
    program = analysis.program
    with program.binary_path.open("rb") as handle:
        md5 = hashlib.file_digest(handle, "md5").hexdigest()
    return {
        "md5": md5,
        "name": program.path.with_suffix("").name,
        "arch": str(program.meta("language")),
        "compiler": str(program.meta("compiler", "default")),
        "repository": source.repository,
        "path": source.path,
    }


def signatures(analysis: Analysis) -> Iterator[Line]:
    """Each function's sketches and the library functions it calls, one at a time."""
    # The analysis is finished first; its sketches are kept in its project after.
    Scheduler(analysis).run()
    try:
        similarity.sketch_all(analysis)
    except ValueError as problem:
        name = analysis.program.path.with_suffix("").name
        raise BSimError(f"Program signature generation failure: {name}: {problem}") from None
    for function in similarity.stored(analysis.program):
        called = similarity.direct_calls(analysis, function.entry)[0]
        yield {
            "entry": function.entry,
            "name": function.name,
            "views": function.views,
            "calls": list(dict.fromkeys(n for n in called if not n.startswith("syscall "))),
        }


def names(analysis: Analysis) -> Iterator[Line]:
    """Each function's name, for an update: of the functions a signature file holds, those
    with code of their own."""
    Scheduler(analysis).run()
    program = analysis.program
    kept = set(similarity.sketched_functions(program))
    for entry, name in program.execute("SELECT entry, name FROM functions ORDER BY entry"):
        if entry in kept:
            yield {"entry": entry, "name": name}


# Signature and update files: a line for the executable, then a line for each function.


def write_lines(path: Path, record: dict[str, str], lines: Iterable[Line]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps({"kind": FILE_KIND, "executable": record}) + "\n")
            for line in lines:
                handle.write(json.dumps(line, separators=(",", ":")) + "\n")
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def peeked(lines: Iterator[Line]) -> Iterator[Line] | None:
    """The lines, or None when there are none."""
    first = next(lines, None)
    return None if first is None else itertools.chain([first], lines)


def folder_for_files(directory: Path) -> None:
    """Make the folder files are written to if it is missing, one level, as Ghidra does."""
    if directory.exists() and not directory.is_dir():
        raise BSimError(f"{directory.absolute()}: is not a directory")
    try:
        directory.mkdir(exist_ok=True)
    except OSError:
        raise BSimError(f"Unable to create temp directory: {directory.absolute()}") from None


def read_lines(handle: IO[str], path: Path) -> tuple[dict[str, str], Iterator[Line]]:
    try:
        head = json.loads(handle.readline())
    except json.JSONDecodeError:
        head = None
    if not isinstance(head, dict) or head.get("kind") != FILE_KIND:
        raise BSimError(f"{path.name}: not a file ouro bsim wrote")
    return head["executable"], (json.loads(line) for line in handle)


# Adding and changing


def band_keys(views: dict[str, Any]) -> list[str]:
    return [":".join(map(str, band)) for band in similarity.bands(views)]


def insert(
    db: sqlite3.Connection, record: dict[str, str], lines: Iterable[Line], label: str = ""
) -> None:
    """Add one program and its functions, in one transaction. Ghidra's messages name the
    file they came in, `label`, which is `sigs_<md5>` unless it was renamed."""
    label = label or f"sigs_{record['md5']}"
    found = peeked(iter(lines))
    if found is None:
        say(f"{label}: does not define any functions")
        return
    kept = RECORD[1:]
    stored = db.execute(
        f"SELECT {', '.join(kept)} FROM executables WHERE md5 = ?", (record["md5"],)
    ).fetchone()
    if stored is not None:
        say(already(dict(zip(kept, stored, strict=True)), record, label))
        return
    calls = meta(db)["callgraph"] == "1"
    made = db.execute(
        f"INSERT INTO executables ({', '.join(RECORD)}) VALUES (?, ?, ?, ?, ?, ?)",
        [record[key] for key in RECORD],
    ).lastrowid
    for line in found:
        views = line["views"]
        function = db.execute(
            "INSERT INTO functions (executable, entry, name, views) VALUES (?, ?, ?, ?)",
            (made, line["entry"], line["name"], json.dumps(views, separators=(",", ":"))),
        ).lastrowid
        db.executemany("INSERT INTO bands VALUES (?, ?)", [(k, function) for k in band_keys(views)])
        if calls:
            called = [(function, callee) for callee in line["calls"]]
            db.executemany("INSERT INTO calls VALUES (?, ?)", called)
    # One program, one transaction: a stopped run keeps the programs it finished.
    db.commit()


def already(stored: dict[str, str], record: dict[str, str], label: str) -> str:
    """What Ghidra says of a program whose bytes are in the database already."""
    for key, words, stops in DIFFERENCES:
        if stored[key] != record[key]:
            message = f"{label}: {record['name']} already ingested {words}: {stored[key]}"
            if stops:
                raise BSimError(message)
            return message
    return f"{label}: {record['name']} is already ingested"


def update(db: sqlite3.Connection, record: dict[str, str], lines: Iterable[Line]) -> None:
    """Bring a program's record and its functions' names up to date; nothing is added."""
    kept = RECORD[1:]
    row = db.execute(
        f"SELECT id, {', '.join(kept)} FROM executables WHERE md5 = ?", (record["md5"],)
    ).fetchone()
    if row is None:
        say(f"Unable to find executable: {record['name']}")
        return
    found, *had = row
    changed = int(had != [record[key] for key in kept])
    if changed:
        db.execute(
            f"UPDATE executables SET {', '.join(f'{key} = ?' for key in kept)} WHERE id = ?",
            [*(record[key] for key in kept), found],
        )
    renamed = 0
    missing = []
    for line in lines:
        known = db.execute(
            "SELECT id, name FROM functions WHERE executable = ? AND entry = ?",
            (found, line["entry"]),
        ).fetchone()
        if known is None:
            missing.append(line["name"])
        elif known[1] != line["name"]:
            db.execute("UPDATE functions SET name = ? WHERE id = ?", (line["name"], known[0]))
            renamed += 1
    db.commit()
    if len(missing) > 3:
        say(f"Could not find {len(missing)} functions")
    for name in missing[:3]:
        say(f"Could not update function {name}")
    if changed:
        say(f"Updated {changed} executables")
    if renamed:
        say(f"Updated {renamed} functions")
    if not changed and not renamed:
        say("No changes")


def generate(args: argparse.Namespace, prefix: str) -> int:
    """`generatesigs` and `generateupdates`: read the programs a URL names, and write
    files, add what they hold to a database, or both."""
    directory: Path | None = args.directory
    if args.config is not None and args.bsim is not None:
        raise BSimError("--bsim and --config options may not both be present", INVALID)
    if args.config is None and args.bsim is None:
        raise BSimError("Must specify either --bsim or --config option", INVALID)
    if args.config is not None and args.config not in TEMPLATES:
        raise BSimError(f"Unknown template: {args.config}", INVALID)
    if args.config is not None and directory is None:
        raise BSimError("--config writes files only, and needs a folder for them", INVALID)
    if args.config is not None and args.commit:
        raise BSimError("Invalid option use with --config option: --commit", INVALID)
    if args.overwrite and directory is None:
        raise BSimError("Invalid option use: --overwrite", INVALID)
    if directory is not None:
        folder_for_files(directory)
    signing = prefix == "sigs_"
    read = signatures if signing else names
    apply = insert if signing else update
    commit = args.bsim is not None and (args.commit or directory is None)
    # A database that is named is opened even when nothing is added to it, as Ghidra opens
    # it for its settings.
    with connected(args.bsim) if args.bsim is not None else nullcontext() as db:
        adding = db if commit else None
        for source in sources(args.source):
            with opened(source) as analysis:
                record = executable(analysis, source)
                name = record["name"]
                path = None if directory is None else directory / f"{prefix}{record['md5']}"
                if path is not None and path.exists() and not args.overwrite:
                    say(f"{'Signature' if signing else 'Update'} file already exists for: {name}")
                else:
                    say(f"Generating {'signatures' if signing else 'metadata'} for: {name}")
                    lines = peeked(read(analysis))
                    if lines is None:
                        kind = "signatures" if signing else "bodies"
                        say(f"{name} contains no functions with {kind}")
                        if signing:
                            continue
                        lines = iter(())
                    if path is None:
                        # Added straight from the analysis, with no file between.
                        if adding is not None:
                            apply(adding, record, lines)
                        continue
                    write_lines(path, record, lines)
                if adding is not None and path is not None:
                    with path.open(encoding="utf-8") as handle:
                        apply(adding, *read_lines(handle, path))
    return 0


def commit_files(args: argparse.Namespace, prefix: str) -> int:
    """`commitsigs` and `commitupdates`: add what the files in a folder hold."""
    override = None
    if getattr(args, "override", None) is not None:
        override = ghidra_url(args.override)
        if override is None:
            raise BSimError(f"URL is not ghidra protocol: {args.override}", INVALID)
    if not args.directory.exists():
        raise BSimError(f"Commit directory does not exist: {args.directory}")
    if not args.directory.is_dir():
        raise BSimError(f"{args.directory}: is not a directory")
    chosen = prefix + (getattr(args, "md5", None) or "")
    found = sorted(path for path in args.directory.iterdir() if path.name.startswith(chosen))
    signing = prefix == "sigs_"
    if not found:
        kind = "signature" if signing else "update"
        raise BSimError(f"No {kind} files found in {args.directory.absolute()}")
    with connected(args.url) as db:
        for path in found:
            say(f"{'Writing signatures' if signing else 'Updating metadata'} for {path.name}")
            with path.open(encoding="utf-8") as handle:
                record, lines = read_lines(handle, path)
                if override is not None:
                    root, folder = override
                    record = {
                        **record,
                        "repository": project_url(root),
                        "path": project_folder(folder),
                    }
                if signing:
                    insert(db, record, lines, path.name)
                else:
                    update(db, record, lines)
    return 0


# Asking


def _filters(args: argparse.Namespace) -> tuple[str, list[str]]:
    """The rows of `executables` the options choose."""
    chosen = [
        (column, value)
        for column, value in (
            ("md5", args.md5),
            ("name", args.name),
            ("arch", args.arch),
            ("compiler", args.compiler),
        )
        if value is not None
    ]
    where = " AND ".join(f"{column} = ?" for column, _ in chosen)
    return (f"WHERE {where}" if where else ""), [value for _, value in chosen]


def exe_line(row: Sequence[Any]) -> str:
    """An executable as Ghidra prints one: its MD5, name, architecture and compiler."""
    return " ".join(map(str, row))


def list_exes(args: argparse.Namespace) -> int:
    where, values = _filters(args)
    order = "name, md5" if args.sortcol == "name" else "md5"
    limit = LIST_EXES if args.limit is None else args.limit
    with connected(args.url) as db:
        rows = db.execute(
            f"SELECT md5, name, arch, compiler FROM executables {where} ORDER BY {order}"
            + (" LIMIT ?" if limit else ""),
            [*values, limit] if limit else values,
        ).fetchall()
    for row in rows:
        print(exe_line(row))
    reached = " (results limit reached)" if limit and len(rows) == limit else ""
    print(f"{len(rows)} executables found{reached}")
    return 0


def get_count(args: argparse.Namespace) -> int:
    where, values = _filters(args)
    with connected(args.url) as db:
        (count,) = db.execute(f"SELECT COUNT(*) FROM executables {where}", values).fetchone()
    print(f"Matching executable count: {count}")
    return 0


def chosen(db: sqlite3.Connection, args: argparse.Namespace) -> list[tuple[Any, ...]]:
    """The executables `--md5`, or `--name` with `--arch` and `--compiler`, choose."""
    if args.md5 is not None and (args.name, args.arch, args.compiler) != (None, None, None):
        raise BSimError(
            "The --name, --arch, --compiler options are not valid when --md5 option is specified.",
            INVALID,
        )
    if args.md5 is None and args.name is None:
        raise BSimError("Must specify either --md5 or --name option", INVALID)
    where, values = _filters(args)
    return db.execute(
        f"SELECT id, md5, name, arch, compiler FROM executables {where} ORDER BY md5", values
    ).fetchall()


def delete(args: argparse.Namespace) -> int:
    with connected(args.url) as db:
        rows = chosen(db, args)
        if len(rows) != 1:
            say(f"Unable to uniquely identify: {args.md5 or args.name}")
            return 1
        found, md5, name, *_ = rows[0]
        (count,) = db.execute(
            "SELECT COUNT(*) FROM functions WHERE executable = ?", (found,)
        ).fetchone()
        db.execute("DELETE FROM executables WHERE id = ?", (found,))
        db.commit()
    print(f"Successfully deleted {name}({count} functions){md5}")
    return 0


def list_funcs(args: argparse.Namespace) -> int:
    if args.printselfsig:
        raise BSimError(
            "--printselfsig: the sketches have no self-significance; a query prints what each"
            " view says instead",
            INVALID,
        )
    limit = LIST_FUNCTIONS if args.maxfunc is None else args.maxfunc
    with connected(args.url) as db:
        rows = chosen(db, args)
        if len(rows) != 1:
            print("Unable to resolve unique executable")
            for row in rows:
                print(exe_line(row[1:]))
            return 0
        found, *record = rows[0]
        line = exe_line(record)
        if not (args.printjustexe and args.callgraph):
            print(line)
        if not args.printjustexe:
            for (name,) in db.execute(
                "SELECT name FROM functions WHERE executable = ? ORDER BY entry"
                + (" LIMIT ?" if limit else ""),
                (found, limit) if limit else (found,),
            ):
                print(f"  {name} {line}")
        if args.callgraph:
            if meta(db)["callgraph"] != "1":
                say("--callgraph: this database keeps no calls (it was made with --nocallgraph)")
                return 0
            print("Library functions called:")
            for (callee,) in db.execute(
                "SELECT DISTINCT callee FROM calls JOIN functions ON calls.function = functions.id"
                " WHERE executable = ? ORDER BY callee",
                (found,),
            ):
                print(f"  {callee}")
    return 0


def dump_sigs(args: argparse.Namespace) -> int:
    if not args.directory.is_dir():
        raise BSimError(f"{args.directory.absolute()} is not a valid directory")
    with connected(args.url) as db:
        rows = chosen(db, args)
        if len(rows) != 1:
            raise BSimError("Could not determine unique executable")
        found = rows[0][0]
        record = dict(
            zip(
                RECORD,
                db.execute(
                    f"SELECT {', '.join(RECORD)} FROM executables WHERE id = ?", (found,)
                ).fetchone(),
                strict=True,
            )
        )
        write_lines(args.directory / f"sigs_{record['md5']}", record, _stored(db, found))
    return 0


def _stored(db: sqlite3.Connection, executable: int) -> Iterator[Line]:
    """An executable's functions as a signature file holds them."""
    rows = db.execute(
        "SELECT id, entry, name, views FROM functions WHERE executable = ? ORDER BY entry",
        (executable,),
    )
    for function, entry, name, views in rows:
        calls = db.execute(
            "SELECT callee FROM calls WHERE function = ? ORDER BY rowid", (function,)
        )
        yield {
            "entry": entry,
            "name": name,
            "views": json.loads(views),
            "calls": [callee for (callee,) in calls],
        }


def candidates(db: sqlite3.Connection, views: dict[str, Any]) -> Iterator[tuple[Any, ...]]:
    """The functions worth comparing with one: those that share a band with it, or, when
    they are too few to choose by, every function, as `similarity.Index` chooses."""
    keys = band_keys(views)
    marks = ", ".join("?" * len(keys))
    found = [
        function
        for (function,) in db.execute(
            f"SELECT DISTINCT function FROM bands WHERE band IN ({marks}) ORDER BY function", keys
        )
    ]
    columns = (
        "SELECT executables.name, functions.entry, functions.name, functions.views"
        " FROM functions JOIN executables ON functions.executable = executables.id"
    )
    if len(found) < similarity.FEW_CANDIDATES:
        # ponytail: every function is compared, a row at a time; a database of millions
        # wants another index for the functions the opcode view sees too little of.
        yield from db.execute(f"{columns} ORDER BY functions.id")
        return
    for function in found:
        yield db.execute(f"{columns} WHERE functions.id = ?", (function,)).fetchone()


def query(args: argparse.Namespace) -> int:
    """`ouro`'s own: the functions of a database most like each function of a program."""
    asked = 0
    with connected(args.url) as db:
        for source in sources(args.program):
            with opened(source) as analysis:
                for function in signatures(analysis):
                    if args.function not in (None, function["name"], f"{function['entry']:#x}"):
                        continue
                    asked += 1
                    best = nearest(db, function["views"], args.max, args.similarity)
                    if best:
                        print(f"{function['name']} {function['entry']:#x}")
                    for likeness, exe, _, name in best:
                        print(f"  {likeness.score:.2f}  {exe}:{name}  {likeness.explain()}")
    if args.function is not None and not asked:
        raise BSimError(f"no function {args.function}")
    return 0


def nearest(
    db: sqlite3.Connection, views: dict[str, Any], most: int, least: float
) -> list[tuple[similarity.Likeness, str, int, str]]:
    """The functions most like one, the most alike first; `most` 0 means all of them."""
    scored = (
        (similarity.compare(views, json.loads(theirs)), exe, entry, name)
        for exe, entry, name, theirs in candidates(db, views)
    )
    kept = (found for found in scored if found[0].score >= least)

    def order(found: tuple[similarity.Likeness, str, int, str]) -> tuple[float, str, int]:
        return -found[0].score, found[1], found[2]

    return heapq.nsmallest(most, kept, key=order) if most else sorted(kept, key=order)


# The command line


def _count(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"Invalid integer value specified: {text}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"Negative value not permitted: {text}")
    return value


def parser(prog: str) -> argparse.ArgumentParser:
    made = _Parser(
        prog=prog,
        allow_abbrev=False,
        description="A database of function signatures, after Ghidra's bsim: one SQLite file, "
        "named by a file: URL. Each command and option is taken as Ghidra spells it.",
    )
    commands = made.add_subparsers(dest="command", metavar="command", required=True)

    def command(name: str, run: Callable[[argparse.Namespace], int], text: str) -> Any:
        one = commands.add_parser(name, help=text, description=text, allow_abbrev=False)
        one.set_defaults(run=run)
        return one

    def database(one: argparse.ArgumentParser) -> None:
        one.add_argument("url", metavar="bsimURL", help="the database, file:/<folder>/<name>")

    def describing(one: argparse.ArgumentParser) -> None:
        one.add_argument("-n", "--name", help="a formal name for the database")
        one.add_argument("-o", "--owner", help="who owns the database, or what it holds")
        one.add_argument("-d", "--description", help="what the database is for")

    def executables(one: argparse.ArgumentParser) -> None:
        one.add_argument("-m", "--md5", help="the executable with this MD5")
        one.add_argument("-n", "--name", help="executables of this name")
        one.add_argument("-a", "--arch", help="executables of this language id")
        one.add_argument("--compiler", help="executables of this compiler id")

    def generating(one: argparse.ArgumentParser) -> None:
        one.add_argument(
            "source", metavar="ghidraURL", help="a project, ghidra:/<folder>/<name>, or a path"
        )
        one.add_argument("directory", nargs="?", type=Path, help="where to write the files")
        one.add_argument("-c", "--config", metavar="TEMPLATE", help="write the files only")
        one.add_argument("-b", "--bsim", metavar="bsimURL", help="the database")
        one.add_argument("--commit", action="store_true", help="add the files to the database")
        one.add_argument("--overwrite", action="store_true", help="write over files there")

    one = command("createdatabase", create, "make a new, empty database")
    database(one)
    one.add_argument("config_template", help=f"one of Ghidra's: {', '.join(TEMPLATES)}")
    describing(one)
    one.add_argument("--nocallgraph", action="store_true", help="keep no calls")
    one = command("dropdatabase", drop, "delete a database")
    database(one)
    one.add_argument("-f", "--force", action="store_true", help="do not ask first")
    database(command("listdatabases", list_databases, "describe a database"))
    one = command("setmetadata", set_metadata, "change a database's name, owner or description")
    database(one)
    describing(one)
    database(command("getmetadata", get_metadata, "print a database's name and owner"))
    one = command("generatesigs", lambda a: generate(a, "sigs_"), "sketch programs")
    generating(one)
    one = command("commitsigs", lambda a: commit_files(a, "sigs_"), "add signature files")
    database(one)
    one.add_argument("directory", type=Path, help="the folder of sigs_ files")
    one.add_argument("-m", "--md5", help="only the file of the executable with this MD5")
    one.add_argument("--override", metavar="ghidraURL", help="record this project and path")
    one = command("generateupdates", lambda a: generate(a, "update_"), "read names again")
    generating(one)
    one = command("commitupdates", lambda a: commit_files(a, "update_"), "apply update files")
    database(one)
    one.add_argument("directory", type=Path, help="the folder of update_ files")
    one = command("listexes", list_exes, "list executables")
    database(one)
    executables(one)
    one.add_argument("-s", "--sortcol", choices=("md5", "name"), default="md5")
    one.add_argument("-l", "--limit", type=_count, help=f"at most this many ({LIST_EXES})")
    one.add_argument("--includelibs", action="store_true", help="no library records are made")
    one = command("getexecount", get_count, "count executables")
    database(one)
    executables(one)
    one.add_argument("--includelibs", action="store_true", help="no library records are made")
    one = command("delete", delete, "remove an executable and its functions")
    database(one)
    executables(one)
    one = command("listfuncs", list_funcs, "list an executable's functions")
    database(one)
    executables(one)
    one.add_argument("--printselfsig", action="store_true", help="refused: no such score")
    one.add_argument("--callgraph", action="store_true", help="list the library calls too")
    one.add_argument("--printjustexe", action="store_true", help="print the executable only")
    one.add_argument("--maxfunc", type=_count, help=f"at most this many ({LIST_FUNCTIONS})")
    one = command("dumpsigs", dump_sigs, "write an executable's signatures to a file")
    database(one)
    one.add_argument("directory", type=Path, help="where to write its sigs_ file")
    executables(one)
    one = command("query", query, "the functions most like each of a program's, and why")
    database(one)
    one.add_argument("program", help="a program, its .ouro file, or a project")
    one.add_argument("-f", "--function", help="only this function, by name or 0x address")
    one.add_argument("--max", type=_count, default=MATCHES, help=f"matches each ({MATCHES})")
    one.add_argument("--similarity", type=float, default=LEAST, help=f"least score ({LEAST})")
    return made


def main(argv: Sequence[str], prog: str = "ouro bsim") -> int:
    made = parser(prog)
    if not argv:
        made.print_help()
        return 0
    try:
        if argv[0] in REFUSED:
            raise BSimError(f"{argv[0]}: {REFUSED[argv[0]]}", INVALID)
        for word in argv:
            option = word.split("=")[0]
            if option in ("-u", "--user", "--cert"):
                raise BSimError(f"{option}: a file database has no users", INVALID)
        args = made.parse_args(argv)
        args.prog = prog
        return args.run(args)
    except BSimError as problem:
        say(f"{prog}: {problem}")
        if problem.status == INVALID:
            say(f'Execute "{prog}" without arguments to display usage details')
        return problem.status
    except (OSError, ValueError, LoaderError, PluginError, sqlite3.Error) as problem:
        say(f"{prog}: {problem}")
        return 1
    except KeyboardInterrupt:
        say(f"{prog}: stopped; the programs added before the one being read are kept")
        return INTERRUPTED
