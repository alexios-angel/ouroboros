"""The tables of a `.ouro` project file, and how an older file is brought up to date.

The version of a file is SQLite's `user_version`. Each entry of `MIGRATIONS`
takes a file from one version to the next, so a change to the tables is a new
entry at the end and never an edit to an old one.
"""

from __future__ import annotations

import sqlite3

MIGRATIONS: list[str] = [
    # 1: the first layout.
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value) WITHOUT ROWID;
    CREATE TABLE segments (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, start INTEGER NOT NULL,
        size INTEGER NOT NULL, file_offset INTEGER NOT NULL, file_size INTEGER NOT NULL,
        readable INTEGER NOT NULL, writable INTEGER NOT NULL, executable INTEGER NOT NULL);
    CREATE INDEX segments_by_start ON segments (start);
    -- Bytes that differ from the file, such as relocated pointers.
    CREATE TABLE patches (address INTEGER PRIMARY KEY, data BLOB NOT NULL);
    CREATE TABLE symbols (
        id INTEGER PRIMARY KEY, address INTEGER NOT NULL, name TEXT NOT NULL,
        kind TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL);
    CREATE INDEX symbols_by_address ON symbols (address);
    CREATE INDEX symbols_by_name ON symbols (name);
    -- A pointer slot that the system loader fills with the address of `name`.
    CREATE TABLE imports (
        slot INTEGER PRIMARY KEY, name TEXT NOT NULL, library TEXT NOT NULL DEFAULT '');
    CREATE TABLE entries (address INTEGER PRIMARY KEY, name TEXT NOT NULL);
    CREATE TABLE instructions (
        address INTEGER PRIMARY KEY, length INTEGER NOT NULL, text TEXT NOT NULL,
        flow TEXT NOT NULL, fallthrough INTEGER NOT NULL);
    CREATE TABLE blocks (
        start INTEGER PRIMARY KEY, stop INTEGER NOT NULL, function INTEGER NOT NULL);
    CREATE INDEX blocks_by_function ON blocks (function);
    CREATE TABLE functions (
        entry INTEGER PRIMARY KEY, name TEXT NOT NULL, noreturn INTEGER NOT NULL DEFAULT 0,
        thunk TEXT, convention TEXT, signature TEXT);
    CREATE TABLE xrefs (
        source INTEGER NOT NULL, target INTEGER NOT NULL, kind TEXT NOT NULL,
        PRIMARY KEY (source, target, kind)) WITHOUT ROWID;
    CREATE INDEX xrefs_by_target ON xrefs (target);
    CREATE TABLE comments (
        address INTEGER NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
        PRIMARY KEY (address, kind)) WITHOUT ROWID;
    CREATE TABLE datatypes (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, body TEXT NOT NULL);
    CREATE TABLE strings (
        address INTEGER PRIMARY KEY, length INTEGER NOT NULL, value TEXT NOT NULL);
    -- Printed output per function, compressed.
    CREATE TABLE decompiled (
        function INTEGER NOT NULL, emitter TEXT NOT NULL, text BLOB NOT NULL,
        PRIMARY KEY (function, emitter)) WITHOUT ROWID;
    -- Work the analyzers still have to do; it survives an interrupted run.
    CREATE TABLE worklist (
        id INTEGER PRIMARY KEY, priority INTEGER NOT NULL, analyzer TEXT NOT NULL,
        address INTEGER NOT NULL, UNIQUE (analyzer, address));
    CREATE INDEX worklist_order ON worklist (priority, id);
    """,
    # 2: decompilation that can stop and go on.
    """
    -- Functions still to decompile, in the order to do them.
    CREATE TABLE decompile_queue (
        position INTEGER PRIMARY KEY, function INTEGER UNIQUE NOT NULL);
    -- What each function's stored output was made from, and why it failed if it did.
    CREATE TABLE decompile_state (
        function INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, error TEXT);
    """,
    # 3: names a suggester proposed, kept as given so they can be replayed.
    """
    -- `hash` is of the function's unnamed text; an answer for other text is ignored.
    CREATE TABLE suggestions (
        function INTEGER NOT NULL, hash TEXT NOT NULL, model TEXT NOT NULL,
        prompt INTEGER NOT NULL, answer TEXT NOT NULL,
        PRIMARY KEY (function, model, prompt)) WITHOUT ROWID;
    """,
    # 4: things worth a reader's attention, and the kernel service each raw call asks for.
    """
    -- `function` is set when decompiling that function found it, so that doing
    -- the function over replaces what it found.
    CREATE TABLE findings (
        address INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL, function INTEGER,
        PRIMARY KEY (address, kind, detail)) WITHOUT ROWID;
    CREATE TABLE services (address INTEGER PRIMARY KEY, number INTEGER NOT NULL);
    """,
    # 5: programs with several threads and processes.
    """
    -- Variables each thread has a copy of, by offset into that copy.
    CREATE TABLE thread_locals (
        offset INTEGER PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL);
    -- Where a thread, a process or a handler starts, and the call that makes it so.
    CREATE TABLE roots (
        site INTEGER NOT NULL, function INTEGER NOT NULL, kind TEXT NOT NULL,
        PRIMARY KEY (site, function)) WITHOUT ROWID;
    -- The globals each function reads and writes, found when it was decompiled.
    -- `how` is empty, "atomic", or "lock <name>" for an access made holding that lock.
    CREATE TABLE accesses (
        function INTEGER NOT NULL, address INTEGER NOT NULL, size INTEGER NOT NULL,
        write INTEGER NOT NULL, how TEXT NOT NULL,
        PRIMARY KEY (function, address, write, how)) WITHOUT ROWID;
    """,
    # 6: code the program decrypts or decompresses into itself at run time,
    # recovered by emulation and read back as if it were in the file.
    """
    CREATE TABLE recovered (
        address INTEGER NOT NULL, data BLOB NOT NULL,
        source INTEGER NOT NULL, writer INTEGER NOT NULL,
        PRIMARY KEY (address)) WITHOUT ROWID;
    """,
    # 7: what each function looks like through every similarity view.
    """
    -- `fingerprint` is of the code the sketches were made from; `data` is JSON, a
    -- sketch for each view by the view's name.
    CREATE TABLE sketches (
        function INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, data TEXT NOT NULL);
    """,
    # 8: what decoding at every byte offset of a window of code gave.
    """
    -- `record` is the packed arrays of `analysis/superset.py`, an entry an offset.
    -- `hash` is of the window's bytes and the settings, so a changed window is decoded again.
    CREATE TABLE superset (
        start INTEGER PRIMARY KEY, size INTEGER NOT NULL, hash TEXT NOT NULL,
        record BLOB NOT NULL);
    """,
    # 9: functions that only pass control on.
    """
    -- `target` is where one goes next and `final` where the chain of them ends;
    -- `register` is set instead when it ends in a jump through a register the
    -- caller set. `chain` is every address on the way, as a JSON list.
    CREATE TABLE trampolines (
        entry INTEGER PRIMARY KEY, kind TEXT NOT NULL, target INTEGER, final INTEGER,
        register TEXT NOT NULL DEFAULT '', chain TEXT NOT NULL DEFAULT '[]');
    """,
    # 10: places a person or a script marked, as Ghidra's bookmarks are.
    """
    CREATE TABLE bookmarks (
        id INTEGER PRIMARY KEY, address INTEGER NOT NULL, type TEXT NOT NULL,
        category TEXT NOT NULL, comment TEXT NOT NULL);
    CREATE INDEX bookmarks_by_address ON bookmarks (address);
    """,
    # 11: the libraries a program names, and the names it lets other programs link to.
    """
    -- In the order the program names them. `path` is the program of the project a
    -- library is linked to, as Ghidra writes a project path (`/folder/name`).
    CREATE TABLE libraries (
        position INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, path TEXT);
    -- A global symbol of an ELF file, an export of a PE or Mach-O file.
    CREATE TABLE exports (
        name TEXT NOT NULL, address INTEGER NOT NULL,
        PRIMARY KEY (name, address)) WITHOUT ROWID;
    """,
    # 12: data of a type, as Ghidra's listing defines it, and the type of each string.
    """
    -- A string's type by Ghidra's name: `string` (what the analysis finds),
    -- `TerminatedCString`, `unicode` or `TerminatedUnicode`.
    ALTER TABLE strings ADD COLUMN type TEXT NOT NULL DEFAULT 'string';
    -- Data of another type (`byte`, `word`, `dword`, `qword`, `float`, `double`,
    -- `char`); its value is read from memory.
    CREATE TABLE data (address INTEGER PRIMARY KEY, length INTEGER NOT NULL, type TEXT NOT NULL);
    """,
    # 13: equates, as Ghidra's equate table holds them.
    """
    -- A name for a number, with the number as Ghidra keeps it, a signed 64-bit integer. The
    -- rowid is the order equates were made in.
    CREATE TABLE equates (name TEXT NOT NULL UNIQUE, value INTEGER NOT NULL);
    -- Where an equate is shown: an operand of the instruction at `address`, or operand 0 of
    -- the data there. The rowid is the order they were put there in.
    CREATE TABLE equate_references (
        address INTEGER NOT NULL, operand INTEGER NOT NULL, name TEXT NOT NULL);
    CREATE INDEX equate_references_at ON equate_references (address, operand);
    """,
    # 14: memory blocks a script made from bytes the file does not have.
    """
    -- What a segment was loaded with, in place of the file's bytes: its `file_size` bytes
    -- are these, and its `file_offset` is not read.
    CREATE TABLE block_bytes (segment INTEGER PRIMARY KEY, data BLOB NOT NULL);
    """,
    # 15: what Ghidra's symbol table keeps of a name beside the name.
    """
    -- Symbols numbered as Ghidra numbers them, each number given once, so that a script's
    -- object of a symbol that is deleted stays deleted; the table is made again for that.
    -- `is_primary` marks the label a script made the primary one of its place; where none
    -- of a place's labels is marked, the first made is the primary one.
    CREATE TABLE symbols_numbered (
        id INTEGER PRIMARY KEY AUTOINCREMENT, address INTEGER NOT NULL, name TEXT NOT NULL,
        kind TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL,
        is_primary INTEGER NOT NULL DEFAULT 0);
    INSERT INTO symbols_numbered (id, address, name, kind, size, source)
        SELECT id, address, name, kind, size, source FROM symbols;
    DROP TABLE symbols;
    ALTER TABLE symbols_numbered RENAME TO symbols;
    CREATE INDEX symbols_by_address ON symbols (address);
    CREATE INDEX symbols_by_name ON symbols (name);
    -- Where a function's name came from, as `symbols.source` keeps it (`user`, `loader`,
    -- else Ghidra's name for it); none in a file made before.
    ALTER TABLE functions ADD COLUMN source TEXT;
    -- The last number a label was given when the function was made: Ghidra makes a
    -- function's own symbol with the function, and orders the symbols of a place by when
    -- they were made.
    ALTER TABLE functions ADD COLUMN made_after INTEGER NOT NULL DEFAULT 0;
    UPDATE functions SET made_after = (SELECT coalesce(max(id), 0) FROM symbols);
    -- The number of the function's own symbol, which no other function's is given, so that
    -- a function made again where one was has a symbol of its own; `function_symbols`
    -- holds the last given.
    ALTER TABLE functions ADD COLUMN symbol INTEGER NOT NULL DEFAULT 0;
    UPDATE functions SET symbol = numbered.n FROM
        (SELECT entry, row_number() OVER (ORDER BY entry) AS n FROM functions) AS numbered
        WHERE functions.entry = numbered.entry;
    CREATE TABLE function_symbols (last INTEGER NOT NULL);
    INSERT INTO function_symbols SELECT count(*) FROM functions;
    """,
    # The references of an address whose list a script changed, as Ghidra's reference
    # manager keeps them; any other instruction's are worked out from it when asked for.
    """
    CREATE TABLE reference_sources (source INTEGER PRIMARY KEY);
    -- Each reference from such an address, in its place in the list: where it goes, on
    -- which operand (-1 for the mnemonic), its type and whether it is its operand's primary
    -- one, the name of what made it (Ghidra's `SourceType`), and when it was made among
    -- those kept (0 for one Ghidra makes when it disassembles).
    CREATE TABLE refs (
        source INTEGER NOT NULL,
        position INTEGER NOT NULL,
        target INTEGER NOT NULL,
        operand INTEGER NOT NULL,
        type TEXT NOT NULL,
        is_primary INTEGER NOT NULL,
        origin TEXT NOT NULL,
        made INTEGER NOT NULL,
        PRIMARY KEY (source, position)
    ) WITHOUT ROWID;
    CREATE INDEX refs_by_target ON refs (target);
    """,
]

VERSION = len(MIGRATIONS)


class SchemaError(Exception):
    pass


def migrate(db: sqlite3.Connection) -> None:
    """Bring `db` to the newest version. A new file starts at version zero."""
    (version,) = db.execute("PRAGMA user_version").fetchone()
    if version > VERSION:
        raise SchemaError(
            f"the project file is version {version}; this program reads up to {VERSION}"
        )
    for number in range(version, VERSION):
        db.executescript(f"BEGIN;{MIGRATIONS[number]}PRAGMA user_version = {number + 1};COMMIT;")
