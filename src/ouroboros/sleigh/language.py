"""One processor language, read on demand from its `.psla` database."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ouroboros.core.bits import as_signed
from ouroboros.sleigh.compile_sla import constructor_key, unpack
from ouroboros.sleigh.specs import psla_path

if TYPE_CHECKING:
    from ouroboros.sleigh.decoder import Walker

Expression = Callable[["Walker"], int]

_M64 = (1 << 64) - 1
CACHE_SIZE = 512
# Decision trees, by the file they were read from and their table. A tree is the
# same for every program of a language, and building the one every instruction
# starts at is most of what opening a language costs, so a tree is built once in
# a process. All the trees of a language together are a few megabytes.
_TREES: dict[tuple[str, int, int, int], Subtable] = {}


class DecodeError(Exception):
    """The bytes are not an instruction of this language."""


def _s64(value: int) -> int:
    """Wrap to a signed 64 bit number, as the specification's arithmetic does."""
    return as_signed(value & _M64, 64)


def _divide(a: int, b: int) -> int:
    quotient = abs(a) // abs(b)
    return quotient if (a < 0) == (b < 0) else -quotient


_BINARY: dict[str, Callable[[int, int], int]] = {
    "+": lambda a, b: _s64(a + b),
    "-": lambda a, b: _s64(a - b),
    "*": lambda a, b: _s64(a * b),
    "<<": lambda a, b: _s64(a << (b & 63)),
    ">>": lambda a, b: a >> (b & 63),
    "&": lambda a, b: a & b,
    "|": lambda a, b: a | b,
    "^": lambda a, b: a ^ b,
    "/": _divide,
}


class Space:
    __slots__ = ("bigendian", "index", "kind", "mask", "name", "size")

    def __init__(self, index: int, name: str, kind: str, size: int, bigendian: bool) -> None:
        self.index = index
        self.name = name
        self.kind = kind
        self.size = size
        self.mask = (1 << (8 * size)) - 1
        self.bigendian = bigendian


class Symbol:
    """Anything an operand can be defined by, other than a subtable.

    `kind` is one of varnode, value, context, valuemap, name, varlist, start,
    end, next2 and epsilon. `table` holds the values, names or varnodes that a
    map kind chooses from.
    """

    __slots__ = ("expression", "filled", "kind", "name", "table", "varnode")

    def __init__(self, kind: str, name: str) -> None:
        self.kind = kind
        self.name = name
        self.expression: Expression | None = None
        self.table: list[Any] = []
        self.filled = True
        self.varnode: tuple[int, int, int] | None = None


class Subtable:
    __slots__ = ("id", "name", "tree")

    def __init__(self, ident: int, name: str, tree: Any) -> None:
        self.id = ident
        self.name = name
        self.tree = tree


class Operand:
    __slots__ = ("base", "code", "expression", "index", "minlen", "offset", "subtable", "symbol")

    def __init__(self) -> None:
        self.offset = 0
        self.base = -1
        self.minlen = 0
        self.index = 0
        self.code = False
        self.expression: Expression | None = None
        self.symbol: Symbol | None = None
        self.subtable: Subtable | None = None


class Constructor:
    __slots__ = (
        "context", "first", "flowthru", "index", "minlen", "named", "operands", "pieces",
        "source", "table", "template",
    )  # fmt: skip

    def __init__(self, table: int, index: int) -> None:
        self.table = table
        self.index = index
        self.minlen = 0
        self.first = -1
        self.flowthru = -1
        self.source = (0, 0)
        self.operands: list[Operand] = []
        self.pieces: list[str | int] = []
        self.context: list[tuple[Any, ...]] = []
        self.template: list[Any] | None = None
        self.named: dict[int, list[Any]] = {}


class Language:
    """Hands out constructors, decision trees and symbols.

    Few constructors and symbols are kept in memory at a time. A decision tree,
    once built, is kept for every later opening of the same file.
    """

    def __init__(self, language_id: str, path: Path | None = None) -> None:
        self.id = language_id
        self.path = path or psla_path(language_id)
        # A file that was written again is another file.
        stat = self.path.stat()
        self._file = (str(self.path), stat.st_mtime_ns, stat.st_size)
        self._db = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True)
        meta = dict(self._db.execute("SELECT key, value FROM meta"))
        self.bigendian = bool(meta["bigendian"])
        self.align = int(meta["align"])
        self.unique_base = int(meta["uniqbase"])
        self.unique_mask = int(meta.get("uniqmask", 0))
        self.max_delay = int(meta.get("maxdelay", 0))
        self.sections = int(meta.get("numsections", 0))
        self._dictionary: bytes = meta["zdict"]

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

        # The caches belong to the instance, so that they go when it does.
        self.subtable = lru_cache(CACHE_SIZE)(self._subtable)
        (root,) = self._db.execute("SELECT id FROM subtables WHERE name = 'instruction'").fetchone()
        self.root: Subtable = self.subtable(root)
        self.context_bits = self._context_size() * 32
        self.constructor = lru_cache(CACHE_SIZE)(self._constructor)
        self.symbol = lru_cache(CACHE_SIZE)(self._symbol)
        self._userops: dict[int, str] | None = None

    def close(self) -> None:
        self._db.close()

    # Symbols and tables

    def _context_size(self) -> int:
        """How many 32 bit words the context register takes."""
        row = self._db.execute("SELECT data FROM symbols WHERE kind = 'context' LIMIT 1").fetchone()
        if row is None:
            return 0
        (register,) = self._db.execute(
            "SELECT data FROM symbols WHERE id = ?", (unpack_text(row[0])[1],)
        ).fetchone()
        return (unpack_text(register)[2] + 3) // 4

    def _subtable(self, ident: int) -> Subtable:
        key = (*self._file, ident)
        found = _TREES.get(key)
        if found is None:
            name, tree = self._db.execute(
                "SELECT name, tree FROM subtables WHERE id = ?", (ident,)
            ).fetchone()
            built = None if tree is None else _tree(unpack(tree))
            found = Subtable(ident, name, built)
            _TREES[key] = found
        return found

    def _symbol(self, ident: int) -> Symbol | Subtable:
        row = self._db.execute("SELECT kind, name, data FROM symbols WHERE id = ?", (ident,))
        found = row.fetchone()
        if found is None:
            return self.subtable(ident)
        kind, name, text = found
        data = unpack_text(text)
        symbol = Symbol(kind, name)
        if kind == "varnode":
            symbol.varnode = (data[0], data[1], data[2])
        elif kind in ("value", "context", "valuemap", "name", "varlist"):
            symbol.expression = self.expression(data[0])
            if kind in ("valuemap", "name"):
                symbol.table = data[1]
                missing: Any = 0xBADBEEF if kind == "valuemap" else None
                symbol.filled = missing not in symbol.table
            elif kind == "varlist":
                for member in data[1]:
                    varnode = None if member is None else self.symbol(member)
                    assert varnode is None or isinstance(varnode, Symbol)
                    symbol.table.append(varnode)
                symbol.filled = None not in symbol.table
        elif kind == "start":
            symbol.expression = lambda w: w.address
        elif kind == "end":
            symbol.expression = lambda w: w.next_address
        elif kind == "next2":
            symbol.expression = lambda w: w.next2_address()
        return symbol

    def _constructor(self, table: int, index: int) -> Constructor:
        (blob,) = self._db.execute(
            "SELECT data FROM constructors WHERE key = ?", (constructor_key(table, index),)
        ).fetchone()
        data = unpack(blob, self._dictionary)
        constructor = Constructor(table, index)
        constructor.minlen = data["len"]
        constructor.first = data["first"]
        constructor.source = (data["src"][0], data["src"][1])
        constructor.pieces = data["print"]
        if len(constructor.pieces) == 1 and isinstance(constructor.pieces[0], int):
            constructor.flowthru = constructor.pieces[0]
        constructor.template = data["tpl"]
        constructor.named = {template[0]: template for template in data["named"]}
        for entry in data["ops"]:
            operand = Operand()
            operand.offset = entry["off"]
            operand.base = entry["base"]
            operand.minlen = entry["minlen"]
            operand.index = entry["index"]
            operand.code = entry["code"]
            if entry["exp"] is not None:
                operand.expression = self.expression(entry["exp"])
            if entry["sym"] is not None:
                symbol = self.symbol(entry["sym"])
                if isinstance(symbol, Subtable):
                    operand.subtable = symbol
                else:
                    operand.symbol = symbol
            constructor.operands.append(operand)
        for change in data["ctx"]:
            if change[0] == "op":
                constructor.context.append(
                    ("op", change[1], change[2], change[3], self.expression(change[4]))
                )
            else:
                constructor.context.append(tuple(change))
        return constructor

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

    # Expressions

    def expression(self, data: list[Any]) -> Expression:
        """A function that computes a pattern expression at the walker's position."""
        kind = data[0]
        if kind == "tok":
            return _token(*data[1:])
        if kind == "ctx":
            return _context(self.context_bits, *data[1:])
        if kind == "int":
            value: int = data[1]
            return lambda w: value
        if kind == "start":
            return lambda w: w.address
        if kind == "end":
            return lambda w: w.next_address
        if kind == "next2":
            return lambda w: w.next2_address()
        if kind == "opnd":
            return self._operand_value(data[1], data[2], data[3])
        if kind == "neg":
            inner = self.expression(data[1])
            return lambda w: _s64(-inner(w))
        if kind == "not":
            inner = self.expression(data[1])
            return lambda w: ~inner(w)
        operation = _BINARY[kind]
        left, right = self.expression(data[1]), self.expression(data[2])
        return lambda w: operation(left(w), right(w))

    def _operand_value(self, index: int, table: int, ct: int) -> Expression:
        """The value of operand `index` of another constructor on the path to the root."""

        def value(w: Walker) -> int:
            constructor = self.constructor(table, ct)
            operand = constructor.operands[index]
            expression = operand.expression
            if expression is None and operand.symbol is not None:
                expression = operand.symbol.expression
            if expression is None:
                return 0
            return w.out_of_band(constructor, index, operand, expression)

        return value


def unpack_text(text: str) -> Any:
    import json

    return json.loads(text)


def _token(
    bigendian: bool,
    sign: bool,
    bitstart: int,
    bitend: int,
    bytestart: int,
    byteend: int,
    shift: int,
) -> Expression:
    size = byteend - bytestart + 1
    order = "big" if bigendian else "little"
    top = bitend - bitstart
    mask = (1 << (top + 1)) - 1

    def value(w: Walker) -> int:
        start = w.point.offset + bytestart
        raw = w.data[start : start + size]
        if len(raw) < size:
            raw = bytes(raw) + bytes(size - len(raw))
        number = (int.from_bytes(raw, order) >> shift) & mask
        if sign and number >> top:
            number -= mask + 1
        return number

    return value


def _context(
    total: int, sign: bool, startbit: int, endbit: int, startbyte: int, endbyte: int, shift: int
) -> Expression:
    size = endbyte - startbyte + 1
    down = total - 8 * (endbyte + 1)
    bytemask = (1 << (8 * size)) - 1
    top = endbit - startbit
    mask = (1 << (top + 1)) - 1

    def value(w: Walker) -> int:
        number = (((w.context >> down) & bytemask) >> shift) & mask
        if sign and number >> top:
            number -= mask + 1
        return number

    return value


def _tree(node: list[Any]) -> tuple[Any, ...]:
    """A decision tree in the shape the decoder walks.

    An inner node is (on context, byte offset, bit shift, bit mask, byte
    count, children). A leaf is (None, pairs), each pair being a constructor
    index with its instruction and context blocks.
    """
    on_context, startbit, bitsize, below = node
    if bitsize == 0:
        return (None, tuple((pair[0], _block(pair[1]), _block(pair[2])) for pair in below))
    byte = startbit // 8
    bit = startbit % 8
    count = (bit + bitsize - 1) // 8 + 1
    shift = count * 8 - bit - bitsize
    children = tuple(_tree(child) for child in below)
    if on_context:
        return (True, startbit, bitsize, (1 << bitsize) - 1, 0, children)
    return (False, byte, shift, (1 << bitsize) - 1, count, children)


def _block(block: list[Any] | None) -> tuple[int, int, int, int] | bool | None:
    """(byte offset, byte count, mask, value); True or False when it always or never matches."""
    if block is None:
        return None
    offset, nonzero, words, mask, value = block
    if nonzero <= 0:
        return nonzero == 0
    return (offset, 4 * words, mask, value)
