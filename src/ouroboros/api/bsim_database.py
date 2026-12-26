"""The database of `ouro bsim`: one SQLite file with the tables of its functions' signatures, made,
opened, described and deleted by the URL Ghidra gives a local database.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

# Ghidra's status for a command line or URL it cannot take (EINVAL).
INVALID = 22


# Ghidra's templates for a new database. They set how Ghidra's own vectors are made; the
# sketches here are made one way, whichever is named.
TEMPLATES = ("large_32", "medium_32", "medium_64", "medium_cpool", "medium_nosize")
# The suffix of a database's file, added to the name its URL gives.
DATABASE = ".sqlite"
# What a database's `meta` table says it is, and the layout of its tables.
KIND, LAYOUT = "ouro bsim", "1"


# Ghidra's servers, which a URL can name and `ouro` never connects to.
SERVERS = ("postgresql", "https", "elastic")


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


class BSimError(Exception):
    """A command that cannot be done, and the status it ends with."""

    def __init__(self, message: str, status: int = 1) -> None:
        super().__init__(message)
        self.status = status


def say(text: str) -> None:
    print(text, file=sys.stderr)


def local_path(path: str) -> Path:
    """The path of a local URL; Ghidra writes a drive as /C:/folder."""
    if len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return Path(path)


def database_file(url: str) -> Path:
    """The file a BSim URL names: `file:/<folder>/<name>` is `/<folder>/<name>.sqlite`."""
    parts = urlsplit(url)
    if len(parts.scheme) <= 1:
        # A path, perhaps with a drive letter.
        path = Path(url)
    elif parts.scheme == "file" and not parts.netloc:
        path = local_path(unquote(parts.path))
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
