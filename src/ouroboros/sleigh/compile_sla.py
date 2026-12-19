"""Compiles a Ghidra language bundle into one `.psla` SQLite database.

The bundle is four files: `.ldefs` names the languages of a processor,
`.pspec` and `.cspec` describe the processor and its compilers, and `.sla` is
the compiled SLEIGH specification. The `.sla` is read as a stream and written
row by row, so memory use stays flat however large the processor is.
"""

from __future__ import annotations

import json
import sqlite3
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Iterator
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from ouroboros.sleigh.packed import Event, Value, events

PSLA_VERSION = 1

SCHEMA = """
PRAGMA page_size = 1024;
CREATE TABLE meta (key TEXT PRIMARY KEY, value) WITHOUT ROWID;
CREATE TABLE spaces (
    idx INTEGER PRIMARY KEY, name TEXT, kind TEXT, size INTEGER,
    wordsize INTEGER, bigendian INTEGER, delay INTEGER, physical INTEGER);
CREATE TABLE symbols (id INTEGER PRIMARY KEY, kind TEXT, name TEXT, data TEXT);
CREATE TABLE userops (idx INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE registers (
    name TEXT PRIMARY KEY, space INTEGER, offset INTEGER, size INTEGER) WITHOUT ROWID;
CREATE INDEX registers_by_place ON registers (space, offset, size);
CREATE TABLE subtables (id INTEGER PRIMARY KEY, name TEXT, numct INTEGER, tree BLOB);
CREATE TABLE constructors (key INTEGER PRIMARY KEY, data BLOB);
CREATE TABLE specs (kind TEXT, id TEXT, data BLOB, PRIMARY KEY (kind, id)) WITHOUT ROWID;
CREATE TEMP TABLE operands (id INTEGER PRIMARY KEY, data TEXT);
"""

Attrs = dict[str, Value]

_BINARY = {
    "plus_exp": "+",
    "sub_exp": "-",
    "mult_exp": "*",
    "lshift_exp": "<<",
    "rshift_exp": ">>",
    "and_exp": "&",
    "or_exp": "|",
    "xor_exp": "^",
    "div_exp": "/",
}
_UNARY = {"minus_exp": "neg", "not_exp": "not"}
_LEAF = {"start_exp": "start", "end_exp": "end", "next2_exp": "next2"}
_CONST = {
    "const_start": 2,
    "const_next": 3,
    "const_next2": 4,
    "const_curspace": 5,
    "const_curspace_size": 6,
    "const_flowref": 9,
    "const_flowref_size": 10,
    "const_flowdest": 11,
    "const_flowdest_size": 12,
}


class Node:
    """One element of the `.sla` tree with everything below it."""

    __slots__ = ("attrs", "children", "name")

    def __init__(self, name: str, attrs: Attrs, children: list[Node]) -> None:
        self.name = name
        self.attrs = attrs
        self.children = children


class Cursor:
    """Walks the event stream one element at a time."""

    __slots__ = ("_events", "_pending")

    def __init__(self, stream: Iterator[Event]) -> None:
        self._events = stream
        self._pending: Event | None = None

    def next(self) -> Event:
        if self._pending is not None:
            event, self._pending = self._pending, None
            return event
        return next(self._events)

    def peek(self) -> Event:
        if self._pending is None:
            self._pending = next(self._events)
        return self._pending

    def open(self, name: str) -> Attrs:
        """Step into the element `name`, which must be next, and read its attributes."""
        kind, found, _ = self.next()
        if kind != "start" or found != name:
            raise ValueError(f"expected <{name}>, found {kind} {found}")
        return self.attrs()

    def attrs(self) -> Attrs:
        found: Attrs = {}
        while self.peek()[0] == "attr":
            _, name, value = self.next()
            assert value is not None
            found[name] = value
        return found

    def at_end(self) -> bool:
        return self.peek()[0] == "end"

    def close(self) -> None:
        kind, name, _ = self.next()
        if kind != "end":
            raise ValueError(f"expected an end, found {kind} {name}")

    def node(self) -> Node:
        """The whole element that starts next."""
        _, name, _ = self.next()
        attrs = self.attrs()
        children = []
        while not self.at_end():
            children.append(self.node())
        self.close()
        return Node(name, attrs, children)

    def rest(self, name: str, attrs: Attrs) -> Node:
        """The remainder of an element whose start and attributes were already read."""
        children = []
        while not self.at_end():
            children.append(self.node())
        self.close()
        return Node(name, attrs, children)


def _expression(node: Node) -> list[Any]:
    a = node.attrs
    name = node.name
    if name == "tokenfield":
        return ["tok", a["bigendian"], a["signbit"], a["startbit"], a["endbit"],
                a["startbyte"], a["endbyte"], a["shift"]]  # fmt: skip
    if name == "contextfield":
        return ["ctx", a["signbit"], a["startbit"], a["endbit"],
                a["startbyte"], a["endbyte"], a["shift"]]  # fmt: skip
    if name == "intb":
        return ["int", a["val"]]
    if name == "operand_exp":
        return ["opnd", a["index"], a["table"], a["ct"]]
    if name in _LEAF:
        return [_LEAF[name]]
    if name in _BINARY:
        return [_BINARY[name], _expression(node.children[0]), _expression(node.children[1])]
    if name in _UNARY:
        return [_UNARY[name], _expression(node.children[0])]
    raise ValueError(f"unknown expression element {name}")


def _const(node: Node) -> list[Any]:
    a = node.attrs
    if node.name == "const_real":
        return [0, a["val"]]
    if node.name == "const_handle":
        return [1, a["val"], a["s"], a.get("plus", 0)]
    if node.name == "const_spaceid":
        return [7, a["space"]]
    if node.name == "const_relative":
        return [8, a["val"]]
    return [_CONST[node.name]]


def _varnode(node: Node) -> list[Any] | None:
    if node.name == "null":
        return None
    return [_const(child) for child in node.children]


def _template(node: Node) -> list[Any]:
    """[section, label count, result handle or null, [[opcode, output, inputs], ...]]"""
    result, *ops = node.children
    return [
        node.attrs.get("section", -1),
        node.attrs.get("labels", 0),
        None if result.name == "null" else [_const(c) for c in result.children],
        [
            [op.attrs["code"], _varnode(op.children[0]), [_varnode(v) for v in op.children[1:]]]
            for op in ops
        ],
    ]


def _constructor(node: Node) -> dict[str, Any]:
    a = node.attrs
    out: dict[str, Any] = {
        "len": a["length"],
        "first": a["first"],
        "src": [a["source"], a["line"]],
        "ops": [],
        "print": [],
        "ctx": [],
        "tpl": None,
        "named": [],
    }
    for child in node.children:
        c = child.attrs
        if child.name == "oper":
            out["ops"].append(c["id"])
        elif child.name == "print":
            out["print"].append(c["piece"])
        elif child.name == "opprint":
            out["print"].append(c["id"])
        elif child.name == "context_op":
            out["ctx"].append(["op", c["i"], c["shift"], c["mask"], _expression(child.children[0])])
        elif child.name == "commit":
            out["ctx"].append(["commit", c["id"], c["number"], c["mask"]])
        elif child.name == "construct_tpl":
            template = _template(child)
            if template[0] < 0:
                out["tpl"] = template
            else:
                out["named"].append(template)
        else:
            raise ValueError(f"unknown constructor element {child.name}")
    return out


def _block(node: Node) -> list[Any]:
    """[byte offset, nonzero size, mask, value], the words joined into one number each."""
    mask = 0
    value = 0
    for word in node.children:
        mask = (mask << 32) | int(word.attrs["mask"])
        value = (value << 32) | int(word.attrs["val"])
    return [node.attrs["off"], node.attrs["nonzero"], len(node.children), mask, value]


def _pattern(node: Node) -> list[Any]:
    """[instruction block or null, context block or null]"""
    if node.name == "instruct_pat":
        return [_block(node.children[0]), None]
    if node.name == "context_pat":
        return [None, _block(node.children[0])]
    if node.name == "combine_pat":
        context, instruction = node.children
        return [_block(instruction.children[0]), _block(context.children[0])]
    raise ValueError(f"unknown pattern element {node.name}")


def _decision(node: Node) -> list[Any]:
    """[on context, start bit, bit count, child nodes] or, for a leaf, [.., 0, pairs]."""
    a = node.attrs
    if a["size"] == 0:
        pairs = [[c.attrs["id"], *_pattern(c.children[0])] for c in node.children]
        return [a["context"], a["startbit"], 0, pairs]
    return [a["context"], a["startbit"], a["size"], [_decision(c) for c in node.children]]


def _operand(node: Node) -> dict[str, Any]:
    a = node.attrs
    return {
        "off": a["off"],
        "base": a["base"],
        "minlen": a["minlen"],
        "index": a["index"],
        "sym": a.get("subsym"),
        "code": bool(a.get("code", False)),
        "exp": _expression(node.children[1]) if len(node.children) > 1 else None,
    }


def _symbol(kind: str, node: Node) -> Any:
    a = node.attrs
    if kind == "varnode":
        return [a["space"], a["off"], a["size"]]
    if kind == "userop":
        return a["index"]
    if kind in ("start", "end", "next2", "epsilon"):
        return None
    expression = _expression(node.children[0])
    rest = node.children[1:]
    if kind == "value":
        return [expression]
    if kind == "context":
        return [expression, a["varnode"], a["low"], a["high"], bool(a.get("flow", False))]
    if kind == "valuemap":
        return [expression, [c.attrs["val"] for c in rest]]
    if kind == "name":
        return [expression, [c.attrs.get("name") for c in rest]]
    if kind == "varlist":
        return [expression, [c.attrs.get("id") if c.name == "var" else None for c in rest]]
    raise ValueError(f"unknown symbol kind {kind}")


def constructor_key(table_id: int, index: int) -> int:
    """The row key of constructor `index` of subtable `table_id`."""
    return (table_id << 20) | index


def _dump(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


def _pack(value: Any, dictionary: bytes = b"") -> bytes:
    packer = zlib.compressobj(9, zdict=dictionary) if dictionary else zlib.compressobj(9)
    return packer.compress(_dump(value).encode()) + packer.flush()


def unpack(blob: bytes, dictionary: bytes = b"") -> Any:
    """The value a packed blob holds. Constructors need the dictionary in `meta`."""
    unpacker = zlib.decompressobj(zdict=dictionary) if dictionary else zlib.decompressobj()
    return json.loads(unpacker.decompress(blob))


def _space(db: sqlite3.Connection, kind: str, a: Attrs) -> None:
    db.execute(
        "INSERT INTO spaces VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (a["index"], a["name"], kind, a["size"], a.get("wordsize", 1),
         a["bigendian"], a["delay"], a["physical"]),
    )  # fmt: skip


def _compile_sla(db: sqlite3.Connection, stream: Iterator[Event]) -> None:
    cursor = Cursor(stream)
    for key, value in cursor.open("sleigh").items():
        db.execute("INSERT INTO meta VALUES (?, ?)", (key, value))
    while not cursor.at_end():
        name = cursor.peek()[1]
        if name == "spaces":
            attrs = cursor.open("spaces")
            db.execute("INSERT INTO meta VALUES ('defaultspace', ?)", (attrs["defaultspace"],))
            while not cursor.at_end():
                space = cursor.node()
                kind = {"space": "ram", "space_other": "other", "space_unique": "unique"}
                _space(db, kind[space.name], space.attrs)
            cursor.close()
        elif name == "symbol_table":
            _compile_symbols(db, cursor)
        else:
            cursor.node()
    cursor.close()


def _compile_symbols(db: sqlite3.Connection, cursor: Cursor) -> None:
    cursor.open("symbol_table")
    heads: dict[int, tuple[str, str]] = {}
    while not cursor.at_end():
        _, name, _ = cursor.next()
        attrs = cursor.attrs()
        if name == "scope":
            cursor.close()
        elif name.endswith("_head"):
            kind = name.removesuffix("_head").removesuffix("_sym")
            heads[int(attrs["id"])] = (kind, str(attrs["name"]))
            cursor.close()
        elif name == "subtable_sym":
            _compile_subtable(db, cursor, attrs, heads)
        else:
            ident = int(attrs["id"])
            kind, symbol_name = heads[ident]
            node = cursor.rest(name, attrs)
            if kind == "operand":
                db.execute(
                    "INSERT INTO operands VALUES (?, ?)", (ident, json.dumps(_operand(node)))
                )
                continue
            data = _symbol(kind, node)
            db.execute(
                "INSERT INTO symbols VALUES (?, ?, ?, ?)",
                (ident, kind, symbol_name, json.dumps(data, separators=(",", ":"))),
            )
            if kind == "userop":
                db.execute("INSERT INTO userops VALUES (?, ?)", (data, symbol_name))
            elif kind == "varnode":
                db.execute(
                    "INSERT OR IGNORE INTO registers VALUES (?, ?, ?, ?)", (symbol_name, *data)
                )
    cursor.close()


def _compile_subtable(
    db: sqlite3.Connection, cursor: Cursor, attrs: Attrs, heads: dict[int, tuple[str, str]]
) -> None:
    ident = int(attrs["id"])
    count = int(attrs["numct"])
    for index in range(count):
        constructor = _constructor(cursor.node())
        db.execute(
            "INSERT INTO constructors VALUES (?, ?)",
            (constructor_key(ident, index), _dump(constructor)),
        )
    tree = None if cursor.at_end() else _pack(_decision(cursor.node()))
    cursor.close()
    db.execute("INSERT INTO subtables VALUES (?, ?, ?, ?)", (ident, heads[ident][1], count, tree))


def _embed_operands(db: sqlite3.Connection) -> None:
    """Replace each constructor's operand ids by the operands themselves, then pack it.

    Constructors are small and alike, so they are packed against a shared
    dictionary of sample text, which is kept in `meta`.
    """
    keys = [key for (key,) in db.execute("SELECT key FROM constructors")]
    step = max(1, len(keys) // 64)
    sample = b"".join(
        db.execute("SELECT data FROM constructors WHERE key = ?", (key,)).fetchone()[0].encode()
        for key in keys[::step]
    )
    dictionary = sample[-32768:]
    db.execute("INSERT INTO meta VALUES ('zdict', ?)", (dictionary,))
    for key in keys:
        (text,) = db.execute("SELECT data FROM constructors WHERE key = ?", (key,)).fetchone()
        constructor = json.loads(text)
        operands = []
        for ident in constructor["ops"]:
            (operand,) = db.execute("SELECT data FROM operands WHERE id = ?", (ident,)).fetchone()
            operands.append(json.loads(operand))
        # A commit names its target by symbol. When that is one of this
        # constructor's operands, name it by position, since operands lose
        # their ids here.
        for change in constructor["ctx"]:
            if change[0] == "commit" and change[1] in constructor["ops"]:
                position = constructor["ops"].index(change[1])
                change[0], change[1] = "commit_operand", operands[position]["index"]
        constructor["ops"] = operands
        db.execute(
            "UPDATE constructors SET data = ? WHERE key = ?", (_pack(constructor, dictionary), key)
        )


def xml_tree(path: Traversable) -> list[Any]:
    """An XML file as nested lists of [tag, attributes, text, children].

    The file is read as a stream and each element is released once converted.
    """
    stack: list[list[Any]] = [["", {}, "", []]]
    with path.open("rb") as stream:
        for event, element in ET.iterparse(stream, events=("start", "end")):
            if event == "start":
                node: list[Any] = [element.tag, dict(element.attrib), "", []]
                stack[-1][3].append(node)
                stack.append(node)
            else:
                stack.pop()[2] = (element.text or "").strip()
                element.clear()
    root: list[Any] = stack[0][3][0]
    return root


def languages(ldefs: Traversable) -> list[dict[str, Any]]:
    """Every language an `.ldefs` file defines, with its compilers."""
    found = []
    for tag, attrs, _, children in xml_tree(ldefs)[3]:
        if tag != "language":
            continue
        language = dict(attrs)
        language["description"] = next((c[2] for c in children if c[0] == "description"), "")
        language["compilers"] = [c[1] for c in children if c[0] == "compiler"]
        language["external_names"] = [c[1] for c in children if c[0] == "external_name"]
        found.append(language)
    return found


def compile_language(
    folder: Traversable, ldefs: str, language_id: str, output: Path, from_source: bool = False
) -> None:
    """Write the `.psla` database of one language to `output`.

    `folder` holds the bundle and `ldefs` names the file in it that defines
    `language_id`. With `from_source` the SLEIGH source is compiled here, and
    the `.sla` file that Ghidra's compiler made from it is not read.
    """
    entries = languages(folder.joinpath(ldefs))
    language = next((entry for entry in entries if entry["id"] == language_id), None)
    if language is None:
        raise KeyError(f"{ldefs} defines no language {language_id!r}")
    output.unlink(missing_ok=True)
    db = sqlite3.connect(output)
    try:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO meta VALUES ('psla_version', ?)", (PSLA_VERSION,))
        db.execute("INSERT INTO meta VALUES ('language', ?)", (language_id,))
        db.execute("INSERT INTO specs VALUES ('ldefs', ?, ?)", (language_id, _pack(language)))
        pspec = folder.joinpath(language["processorspec"])
        db.execute("INSERT INTO specs VALUES ('pspec', ?, ?)", (pspec.name, _pack(xml_tree(pspec))))
        for compiler in language["compilers"]:
            cspec = folder.joinpath(compiler["spec"])
            db.execute(
                "INSERT OR IGNORE INTO specs VALUES ('cspec', ?, ?)",
                (compiler["id"], _pack(xml_tree(cspec))),
            )
        if from_source:
            # Imported here: the SLEIGH compiler is large and rarely needed.
            from ouroboros.sleigh.slaspec import compile_events

            source = str(language["slafile"]).removesuffix(".sla") + ".slaspec"
            _compile_sla(db, compile_events(folder, source))
        else:
            with folder.joinpath(language["slafile"]).open("rb") as stream:
                _compile_sla(db, events(stream))
        _embed_operands(db)
        db.commit()
        db.execute("VACUUM")
    finally:
        db.close()
