"""One processor language, read on demand from its `.psla` database."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ouroboros.sleigh.compile_sla import unpack
from ouroboros.sleigh.specs import psla_path


class Space:
    __slots__ = ("bigendian", "index", "kind", "mask", "name", "size")

    def __init__(self, index: int, name: str, kind: str, size: int, bigendian: bool) -> None:
        self.index = index
        self.name = name
        self.kind = kind
        self.size = size
        self.mask = (1 << (8 * size)) - 1
        self.bigendian = bigendian


class Language:
    """What a language says of its spaces, its registers and its context, and the files of
    settings that come with it. Its constructors are read by `image.py`, for the decoder."""

    def __init__(self, language_id: str, path: Path | None = None) -> None:
        self.id = language_id
        self.path = path or psla_path(language_id)
        self._db = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True)
        meta = dict(self._db.execute("SELECT key, value FROM meta"))
        self.bigendian = bool(meta["bigendian"])
        self.align = int(meta["align"])
        self.unique_base = int(meta["uniqbase"])
        self.unique_mask = int(meta.get("uniqmask", 0))

        self.spaces: list[Space] = [Space(0, "const", "const", 8, False)]
        rows = self._db.execute("SELECT idx, name, kind, size, bigendian FROM spaces ORDER BY idx")
        for index, name, kind, size, bigendian in rows:
            while len(self.spaces) < index:
                self.spaces.append(Space(len(self.spaces), "", "none", 0, False))
            self.spaces.append(Space(index, name, kind, size, bool(bigendian)))
        by_name = {space.name: space for space in self.spaces}
        self.default_space = by_name[meta["defaultspace"]]
        self.unique_space = next(space for space in self.spaces if space.kind == "unique")
        self.register_space = by_name["register"]

        self.context_bits = self._context_size() * 32
        self._userops: dict[int, str] | None = None

    def close(self) -> None:
        self._db.close()

    def _context_size(self) -> int:
        """How many 32 bit words the context register takes."""
        row = self._db.execute("SELECT data FROM symbols WHERE kind = 'context' LIMIT 1").fetchone()
        if row is None:
            return 0
        (register,) = self._db.execute(
            "SELECT data FROM symbols WHERE id = ?", (unpack_text(row[0])[1],)
        ).fetchone()
        return (unpack_text(register)[2] + 3) // 4

    def userop_name(self, index: int) -> str:
        if self._userops is None:
            self._userops = dict(self._db.execute("SELECT idx, name FROM userops"))
        return self._userops.get(index, f"userop_{index}")

    def register_name(self, space: int, offset: int, size: int) -> str | None:
        row = self._db.execute(
            "SELECT name FROM registers WHERE space = ? AND offset = ? AND size = ?",
            (space, offset, size),
        ).fetchone()
        return None if row is None else row[0]

    def register_named(self, name: str) -> tuple[str, int, int, int] | None:
        """The register Ghidra's language gives for a name: the one whose name, lower-cased
        or upper-cased, it is; its own name, space, offset and size. No two registers' names
        differ in case alone."""
        row = self._db.execute(
            "SELECT name, space, offset, size FROM registers "
            "WHERE ? IN (name, lower(name), upper(name))",
            (name,),
        ).fetchone()
        return None if row is None else (row[0], row[1], row[2], row[3])

    def register_holding(self, space: int, offset: int, size: int) -> tuple[str, int, int] | None:
        """The register Ghidra's language gives for `size` bytes at `offset` of `space`
        (`getRegister(address, size)`): the smallest that holds them from its first byte,
        or on a big-endian space up to its last."""
        # ponytail: the context register is among them, where Ghidra leaves it out; no
        # p-code names it.
        big = self.spaces[space].bigendian
        where = "offset + size" if big else "offset"
        row = self._db.execute(
            f"SELECT name, offset, size FROM registers WHERE space = ? AND {where} = ? "
            "AND size >= ? ORDER BY size LIMIT 1",
            (space, offset + size if big else offset, size),
        ).fetchone()
        return None if row is None else (row[0], row[1], row[2])

    def registers_end(self) -> int:
        """One past the last byte of the register space that a named register takes up."""
        (end,) = self._db.execute(
            "SELECT max(offset + size) FROM registers WHERE space = ?",
            (self.register_space.index,),
        ).fetchone()
        return end or 0

    def register(self, name: str) -> tuple[int, int, int] | None:
        row = self._db.execute(
            "SELECT space, offset, size FROM registers WHERE name = ?", (name,)
        ).fetchone()
        return None if row is None else (row[0], row[1], row[2])

    def spec(self, kind: str, ident: str) -> Any:
        """The stored tree of a `.pspec` or `.cspec` file, or of this language's `.ldefs` entry."""
        row = self._db.execute(
            "SELECT data FROM specs WHERE kind = ? AND id = ?", (kind, ident)
        ).fetchone()
        return None if row is None else unpack(row[0])

    def spec_ids(self, kind: str) -> list[str]:
        return [
            ident for (ident,) in self._db.execute("SELECT id FROM specs WHERE kind = ?", (kind,))
        ]

    def compilers(self) -> list[str]:
        """The compilers this language's `.ldefs` entry lists, in its order; the first is the
        one Ghidra gives a program loaded with none named."""
        row = self._db.execute("SELECT data FROM specs WHERE kind = 'ldefs'").fetchone()
        return [] if row is None else [one["id"] for one in unpack(row[0])["compilers"]]

    # Context

    def context_field(self, name: str) -> tuple[int, int] | None:
        """The first and last bit of a named context variable."""
        row = self._db.execute(
            "SELECT data FROM symbols WHERE kind = 'context' AND name = ?", (name,)
        ).fetchone()
        if row is None:
            return None
        field = unpack_text(row[0])[0]
        return field[2], field[3]

    def context_mask(self, name: str, value: int) -> tuple[int, int]:
        """The mask and shifted value that set context variable `name` to `value`."""
        field = self.context_field(name)
        if field is None:
            raise KeyError(f"{self.id} has no context variable {name!r}")
        first, last = field
        width = last - first + 1
        shift = self.context_bits - last - 1
        mask = ((1 << width) - 1) << shift
        return mask, (value << shift) & mask

    def default_context(self) -> int:
        """The context the processor specification sets for all of memory."""
        context = 0
        pspec = self.spec("pspec", self.spec_ids("pspec")[0])
        for tag, _, _, children in pspec[3]:
            if tag != "context_data":
                continue
            for group, _, _, entries in children:
                if group != "context_set":
                    continue
                for _, attrs, _, _ in entries:
                    if self.context_field(attrs["name"]) is None:
                        continue
                    mask, value = self.context_mask(attrs["name"], int(attrs["val"], 0))
                    context = (context & ~mask) | value
        return context


def unpack_text(text: str) -> Any:
    import json

    return json.loads(text)
