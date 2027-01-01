"""C source, read as the syntax tree clang makes of it. Nothing in it is run.

Clang does what the text of a C program needs done: it expands the macros, finds the headers,
settles every type and writes out the conversions C makes without saying so. It prints the
tree as JSON (`-Xclang -ast-dump=json`); a file that already holds such a tree is read as it is.

The program is then laid out in memory as a compiler would lay it out: each global object at
an address of its own, with what it holds at the start, and each string. A function's code is
its tree, trimmed to what it says and with addresses for names, kept as the bytes at its
address. So the project file, the references between functions and the queue of work are what
they are for machine code, and `passes/c/source.py` makes the first IR of a function from it.
"""

from __future__ import annotations

import json
import math
import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from lark import Token, Transformer

from ouroboros.core import floating
from ouroboros.core.bits import as_signed, mask
from ouroboros.core.grammar import Grammar
from ouroboros.core.programs import on_path
from ouroboros.loaders.c_types import (
    Array,
    CTypeError,
    Number,
    Pointer,
    Record,
    Type,
    Types,
)
from ouroboros.loaders.common import LoaderError

Node = dict[str, Any]

# The editions of C to read a file by, the first that takes it: before C99 a function needed
# no declaration and `int` could be left out.
EDITIONS = ("gnu17", "gnu89")
# `__NO_CTYPE` keeps `isalpha(c)` a call, where glibc's header reads a table of its own.
CLANG = ("-fsyntax-only", "-w", "-Xclang", "-ast-dump=json", "-D__NO_CTYPE")
# What has clang write down which files it read. Its own `-MD` does not do so for a file that
# was preprocessed, and that can include others as well.
FILES = ("-sys-header-deps", "-MP", "-MT", "program", "-dependency-file")
TREE = b'"kind": "TranslationUnitDecl"'

# Where things are put: far from any number a program is likely to count with, so that a
# number that is an address says so. What lies before an object or past its end is nobody
# else's: C programs of old point there.
CODE, OUTSIDE, TEXTS, DATA = (0x5C5C_5C5C_0000 + region * 0x100_1000_0000 for region in range(4))
FUNCTION_ROOM = 1 << 24
GAP = 1 << 16

# What nodes stand for the last one inside them.
WRAPPERS = frozenset(
    {
        "ParenExpr", "PredefinedExpr", "AttributedStmt", "ConstantExpr", "ExprWithCleanups",
        "GenericSelectionExpr",
    }
)  # fmt: skip
# What says that the members of a structure lie elsewhere than the rules of the system put
# them. Clang does not write where, so such a structure is not laid out.
MOVES = frozenset({"PackedAttr", "AlignedAttr", "MaxFieldAlignmentAttr"})


class NotConstant(CTypeError):
    """An initializer whose value is not known before the program runs."""


def children(node: Node) -> list[Node]:
    """What a node holds, in order. Clang names the list after its first item where that one
    has a name, as the value the elements left out of an initializer start as."""
    if "array_filler" in node:
        return list(node["array_filler"][1:])
    held = list(node.get("inner", ()))
    if node.get("kind") == "GenericSelectionExpr":
        # Only the side for the type it was given is worked out, not even what has that type.
        return [one["inner"][-1] for one in held if one.get("selected")]
    return held


def text_of(node: Node, key: str = "type") -> str:
    """The type a node says it has, with the names of its outermost type looked through."""
    held = node[key]
    return str(held.get("desugaredQualType") or held["qualType"])


def tree_of(path: Path, flags: str) -> Node:
    """The syntax tree clang makes of a C file."""
    clang = on_path("clang")
    if clang is None:
        raise LoaderError("reading C source needs clang on the PATH, or the tree it prints")
    folder, said = path.parent.absolute(), b""
    for edition in EDITIONS:
        # Named so that no name is taken for an option.
        named = [f"-std={edition}", *shlex.split(flags), f"./{path.name}"]
        ran, rule = parsed([clang, *CLANG, *named], folder)
        if ran.returncode == 0:
            check_files(rule, folder, header_folders(clang, flags, folder))
            return dict(json.loads(ran.stdout))
        # The oldest edition refuses the least, so what it says is the program's own fault.
        said = ran.stderr
    errors = [line for line in said.decode("utf-8", "replace").splitlines() if " error: " in line]
    raise LoaderError(f"clang does not take it: {(errors or ['it says nothing'])[0]}")


def parsed(command: list[str], folder: Path) -> tuple[subprocess.CompletedProcess[bytes], str]:
    """How clang got on with a file, and if it took it, a rule for `make` that names each file
    it read for that."""
    with tempfile.TemporaryDirectory() as scratch:
        rule = Path(scratch) / "rule"
        asked = [word for one in (*FILES, str(rule)) for word in ("-Xclang", one)]
        ran = subprocess.run([*command, *asked], cwd=folder, capture_output=True, check=False)
        return ran, "" if ran.returncode else rule.read_text("utf-8", "surrogateescape")


def header_folders(clang: str, flags: str, folder: Path) -> list[Path]:
    """Where clang looks for headers outside the folder of a program: in the folders of the
    system, and in those that the flags name. A run of its own says so, which the program has
    no part in."""
    command = [clang, *shlex.split(flags), "-E", "-v", "-x", "c", "-"]
    ran = subprocess.run(
        command, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, check=False,
        encoding="utf-8", errors="surrogateescape",
    )  # fmt: skip
    listed = ran.stderr.partition(" search starts here:\n")[2].partition("End of search list")[0]
    names = [line[1:] for line in listed.split("\n") if line.startswith(" ")]
    found = [folder / name.removesuffix(" (framework directory)") for name in names]
    return [one for one in found if not one.resolve().is_relative_to(folder.resolve())]


def is_header(place: Path, folders: list[Path]) -> bool:
    """Whether a file lies where clang looks for headers. It can be a link from there to where
    a package keeps it."""
    named = ".." not in place.parts and any(place.is_relative_to(one) for one in folders)
    return named or any(place.resolve().is_relative_to(one.resolve()) for one in folders)


def is_own(place: Path, folder: Path) -> bool:
    """Whether a file lies below the folder of a program, and not hidden. It may be the folder
    where the user lives, and hidden files there hold keys and passwords."""
    real, top = place.resolve(), folder.resolve()
    if not (place.is_relative_to(folder) and real.is_relative_to(top) and real.is_file()):
        return False
    if any(part.startswith(".") for part in real.relative_to(top).parts):
        return False
    # Clang writes a `\` in a name as a `/`, and a name can go over two lines. With one of
    # those on the way, the file that it read may be another one.
    above = [one for one in place.parents if one.is_relative_to(folder)]
    return not any(re.search(r"[\\\r\n]", near.name) for one in above for near in one.iterdir())


def check_files(rule: str, folder: Path, headers: list[Path]) -> None:
    """Refuse a program that includes any other file of the user. What that says would be in
    the project, and in all that is written from it.

    Below the rule that names all files, each has an empty one of its own, where its name
    stands alone on a line."""
    lines = iter(rule.split("\n"))
    while next(lines).endswith("\\"):
        pass
    for line in filter(None, lines):
        # A space and a `#` have a backslash before them, and a `$` is there twice.
        name = re.sub(r"(\\*)\\\1( )|\\(#)|\$(\$)", r"\1\2\3\4", line.removesuffix(":"))
        place = folder / name
        known = is_own(place, folder) or is_header(place, headers)
        if not known or not line.endswith(":"):
            raise LoaderError(f"it includes {name}, which is hidden or outside its folder")


def fill_places(tree: Node) -> None:
    """Give every place in the source its file and line, which clang leaves out where they are
    those of the place it wrote before."""
    file, line = "", 0
    left: list[Any] = [tree]
    while left:
        held = left.pop()
        if isinstance(held, dict) and "offset" in held and "col" in held:
            file, line = held.setdefault("file", file), held.setdefault("line", line)
        inside = held.values() if isinstance(held, dict) else held
        left += reversed([one for one in inside if isinstance(one, dict | list)])


def moves(node: Node) -> bool:
    """Whether a declaration says something of where members lie."""
    return any(one.get("kind") in MOVES for one in children(node))


def is_fixed(kind: str) -> bool:
    """Whether an object of a type, as clang writes that, keeps what it starts as. A pointer
    to what cannot be written can be written itself."""
    return kind.startswith("const ") and "*" not in kind and "volatile" not in kind


def place_of(node: Node) -> Node:
    """Where a declaration is, where it is used from for one a macro made."""
    place: Node = node.get("loc", {})
    return place.get("expansionLoc", place)


@dataclass(slots=True)
class Object:
    """A global object: where it is and what it holds when the program starts."""

    name: str
    kind: Type
    address: int
    size: int
    # The initializer; None for one that starts as zeros.
    initial: Node | None = None
    # What it holds when the program starts, once that is worked out: nothing for zeros.
    data: bytes | None = None
    writable: bool = True
    # Whether another file has it: only its name is known.
    outside: bool = False
    # Its type as clang writes that.
    spelled: str = ""


@dataclass(slots=True)
class Unit:
    """One file of C, being read."""

    types: Types = field(default_factory=Types)
    # For each structure's declaration: whether it is a `struct` or a `union`, and its name.
    tags: dict[str, tuple[str, str]] = field(default_factory=dict)
    # The declarations of names for types that lie elsewhere than the type they name would.
    moved: set[str] = field(default_factory=set)
    # What each declaration is called: a global object or a function by its name, a member of
    # a structure by its own, one with no name by a made-up one.
    called: dict[str, str] = field(default_factory=dict)
    enumerators: dict[str, int] = field(default_factory=dict)
    objects: dict[str, Object] = field(default_factory=dict)
    # The functions with a body, and where each function is.
    functions: dict[str, Node] = field(default_factory=dict)
    places: dict[str, int] = field(default_factory=dict)
    # The functions another file has, each with its type.
    outside: dict[str, str] = field(default_factory=dict)
    texts: dict[bytes, int] = field(default_factory=dict)
    # The functions the program names the address of, or calls.
    used: set[str] = field(default_factory=set)
    # Where the next string and the next object go.
    text_end: int = TEXTS
    data_end: int = DATA

    # Declarations

    def declare(self, node: Node, holder: str = "") -> None:
        """Take in a declaration, one inside the function `holder` or of the whole file."""
        kind = node.get("kind")
        if kind == "TypedefDecl":
            self.moved |= {node["id"]} if moves(node) else set()
            self.name_type(node["name"], text_of(node))
            for inside in children(node):
                self.owned(node["name"], inside.get("decl", {}))
        elif kind == "EnumDecl":
            self.enumeration(node)
        elif kind == "RecordDecl" and node.get("completeDefinition"):
            self.record(node)
        elif kind == "FunctionDecl":
            self.function(node)
        elif kind == "VarDecl":
            self.variable(node, holder)

    def enumeration(self, node: Node) -> None:
        value, least, spelled = -1, 0, "int"
        for item in children(node):
            if item.get("kind") != "EnumConstantDecl":
                continue
            # An attribute and a comment are kept with what they are said of.
            given = [one for one in children(item) if not one["kind"].endswith(("Attr", "Comment"))]
            value = int(self.constant(given[0])) if given else value + 1
            self.enumerators[item["id"]] = value
            least, spelled = min(least, value), text_of(item)
        if spelled == "int" and not least:
            spelled = "unsigned int"
        self.name_type(f"enum {node.get('name') or unnamed(node)}", spelled)

    def name_type(self, name: str, spelled: str) -> None:
        """Take in what a name stands for. One name for two types, each in a function of its
        own, is not told apart in the types clang writes."""
        if self.types.names.setdefault(name, spelled) != spelled:
            raise CTypeError(f"two types are called `{name}`")

    def owned(self, name: str, decl: Node) -> None:
        """Give a structure that has no name the one a `typedef` gives it, as clang does."""
        known = self.tags.get(decl.get("id", ""))
        if known is not None and not decl.get("name"):
            tag, key = known
            self.name_record(f"{tag} {name}", self.types.records[key])

    def name_record(self, name: str, members: list[tuple[str, str, int | None]]) -> None:
        if self.types.records.setdefault(name, members) != members:
            raise CTypeError(f"two structures are called `{name}`")

    def record(self, node: Node) -> None:
        """A structure or a union, and those declared inside it."""
        members: list[tuple[str, str, int | None]] = []
        moved = moves(node)
        for item in children(node):
            self.declare(item)
            if item.get("kind") != "FieldDecl":
                continue
            moved |= moves(item) or item["type"].get("typeAliasDeclId") in self.moved
            width = None
            if item.get("isBitfield"):
                width = int(self.constant(children(item)[0]))
            name = item.get("name") or ("" if width is not None else f"unnamed_{len(members)}")
            self.called[item["id"]] = name
            members.append((name, text_of(item), width))
        if moved:
            return
        tag = node["tagUsed"]
        key = f"{tag} {node.get('name') or unnamed(node)}"
        self.tags[node["id"]] = tag, key
        self.name_record(key, members)

    def function(self, node: Node) -> None:
        name = node["name"]
        self.called[node["id"]] = name
        if any(item.get("kind") == "CompoundStmt" for item in children(node)):
            self.functions[name] = node
            self.places[name] = CODE + FUNCTION_ROOM * len(self.functions)
            self.outside.pop(name, None)
        elif name not in self.functions:
            self.outside[name] = text_of(node)
            self.places.setdefault(name, OUTSIDE + 16 * len(self.places))

    def variable(self, node: Node, holder: str) -> None:
        """A global object, declared for the first time or once more."""
        name = node["name"]
        inside = holder and node.get("storageClass") != "extern"
        while inside and (name in self.objects or name in self.places):
            name = f"{holder}_{name}"
        self.called[node["id"]] = name
        given = children(node) if "init" in node else []
        kind = self.types.read(text_of(node))
        outside = node.get("storageClass") == "extern" and not given
        made = Object(name, kind, 0, 0, outside=outside, spelled=text_of(node))
        known = self.objects.setdefault(name, made)
        if self.types.size(kind) > self.types.size(known.kind):
            known.kind = kind
        known.outside &= outside
        # What an object of another file starts as is not known.
        known.writable = known.outside or not is_fixed(text_of(node))
        known.initial = given[0] if given else known.initial

    def lay_out(self) -> None:
        """Give each global object of this file its address."""
        for held in self.objects.values():
            if not held.outside:
                self.put(held)

    def put(self, held: Object) -> None:
        held.size = max(1, self.types.size(held.kind))
        align = max(16, self.types.align(held.kind))
        held.address = -(-self.data_end // align) * align
        self.data_end = held.address + held.size + max(GAP, held.size)

    def fill_in(self) -> None:
        """Work out what each object with an address starts as. That may name one that had no
        address, and gives it one."""
        while left := [one for one in self.objects.values() if one.address and one.data is None]:
            for held in left:
                held.data = self.started(held)

    def started(self, held: Object) -> bytes:
        """What an object holds when the program starts; nothing for zeros."""
        try:
            return self.contents(held.initial, held.kind) if held.initial else b""
        except CTypeError as error:
            raise CTypeError(f"what `{held.name}` starts as: {error}") from error

    def letters(self, node: Node) -> bytes:
        """What a string literal holds, with the zero that ends it."""
        kind = self.types.read(text_of(node))
        assert isinstance(kind, Array)
        width, size = self.types.size(kind.of), self.types.size(kind)
        data = b"".join(
            # A character past the reach of `char16_t` is two of them.
            unit.to_bytes(width, "little")
            if unit < 1 << 8 * width
            else chr(unit).encode("utf-16-le")
            for unit in characters(node["value"])
        )
        return data[:size].ljust(size, b"\0")

    def text(self, node: Node) -> int:
        """The address of a string literal."""
        data = self.letters(node)
        if data not in self.texts:
            self.texts[data] = self.text_end
            self.text_end += (len(data) + max(GAP, len(data)) + 15) // 16 * 16
        return self.texts[data]

    # What is known before the program runs

    def constant(self, node: Node) -> Value:
        """The value of a constant expression."""
        kind = node["kind"]
        if kind in LITERALS:
            # Clang writes `'\377'`, which is less than zero, as a number of 32 bits.
            return converted(LITERALS[kind](node["value"]), self.types.read(text_of(node)))
        if kind in WRAPPERS:
            return self.constant(children(node)[-1])
        if kind == "UnaryExprOrTypeTraitExpr":
            return self.measured(node)
        if kind == "DeclRefExpr" and node["referencedDecl"]["id"] in self.enumerators:
            return self.enumerators[node["referencedDecl"]["id"]]
        worked = CONSTANTS.get(kind)
        if worked is None:
            raise NotConstant(f"the value of a {kind} is not known before the program runs")
        return converted(worked(self, node), self.types.read(text_of(node)))

    def measured(self, node: Node) -> int:
        """What `sizeof` or `_Alignof` gives."""
        spelled = text_of(node, "argType") if "argType" in node else text_of(children(node)[0])
        kind = self.types.read(spelled)
        if node["name"] != "sizeof":
            return self.types.align(kind)
        # An empty structure has no size; `void` and a function are said to have one.
        return self.types.size(kind) if isinstance(kind, Array | Record) else self.types.step(kind)

    def cast(self, node: Node) -> Value:
        held = children(node)[-1]
        if node["castKind"] in ("ArrayToPointerDecay", "FunctionToPointerDecay"):
            return self.address(held)
        return self.constant(held)

    def unary(self, node: Node) -> Value:
        (held,), sign = children(node), node["opcode"]
        if sign == "&":
            return self.address(held)
        value = self.constant(held)
        if sign == "~":
            return ~int(value)
        return int(not value) if sign == "!" else -value if sign == "-" else value

    def binary(self, node: Node) -> Value:
        left, right = children(node)
        sign = node["opcode"]
        first, second = self.constant(left), self.constant(right)
        step, other = self.step(left), self.step(right)
        if sign == "-" and step and other:
            return (int(first) - int(second)) // step
        if sign in ("+", "-"):
            first, second = first * (other or 1), second * (step or 1)
            first, second = floating.met(first, second, True), floating.met(second, first, True)
        elif sign in ("*", "/"):
            first, second = floating.met(first, second), floating.met(second, first)
        if sign not in OPERATORS:
            raise NotConstant(f"`{sign}` in an initializer")
        if sign in ("<<", ">>") and not 0 <= second < 128:
            raise NotConstant(f"a shift by {second} bits")
        return OPERATORS[sign](first, second)

    def step(self, node: Node) -> int:
        """How far apart the elements lie that an expression points to; 0 for a number."""
        kind = self.types.read(text_of(node))
        return self.types.step(kind.to) if isinstance(kind, Pointer) else 0

    def conditional(self, node: Node) -> Value:
        test, then, otherwise = children(node)
        return self.constant(then if self.constant(test) else otherwise)

    def address(self, node: Node) -> int:
        """The address of the place an expression names."""
        kind, held = node["kind"], children(node)
        if kind in WRAPPERS:
            return self.address(held[-1])
        if kind == "StringLiteral":
            return self.text(node)
        if kind == "DeclRefExpr":
            return self.address_named(self.called[node["referencedDecl"]["id"]])
        if kind == "ArraySubscriptExpr":
            base, index = sorted(held, key=self.is_number)
            step = self.types.step(self.types.read(text_of(node)))
            return int(self.constant(base)) + step * int(self.constant(index))
        if kind == "MemberExpr":
            base = int(self.constant(held[0]) if node["isArrow"] else self.address(held[0]))
            return base + self.member(node).offset
        if kind == "UnaryOperator" and node["opcode"] == "*":
            return int(self.constant(held[0]))
        if kind == "CompoundLiteralExpr":
            made = Object(f"unnamed_{self.data_end:x}", self.types.read(text_of(node)), 0, 0)
            made.initial = held[0]
            self.put(made)
            self.objects[made.name] = made
            return made.address
        raise NotConstant(f"the address of a {kind}")

    def is_number(self, node: Node) -> bool:
        return isinstance(self.types.read(text_of(node)), Number)

    def address_named(self, name: str) -> int:
        held = self.objects.get(name)
        if held is None:
            self.used.add(name)
            return self.places[name]
        if not held.address:
            self.put(held)
        return held.address

    def member(self, node: Node) -> Any:
        """The member of a structure that a `MemberExpr` names."""
        whole = self.types.read(text_of(children(node)[0]))
        record = whole.to if isinstance(whole, Pointer) else whole
        assert isinstance(record, Record)
        return self.types.layout(record).fields[self.called[node["referencedMemberDecl"]]]

    def contents(self, node: Node, kind: Type) -> bytes:
        """What an object of a type holds that starts as the initializer `node` says."""
        size = self.types.size(kind)
        # Of what is read, only a structure written out on the spot is known.
        while node["kind"] in WRAPPERS or node.get("castKind") == "LValueToRValue":
            node = children(node)[-1]
        empty = node["kind"] == "InitListExpr" and not children(node)
        if empty or node["kind"] == "ImplicitValueInitExpr":
            return bytes(size)
        if node["kind"] == "CompoundLiteralExpr":
            return self.contents(children(node)[0], kind)
        if isinstance(kind, Array) and kind.count is None:
            raise NotConstant("values for an array whose length its type does not say")
        if node["kind"] == "StringLiteral":
            # One in braces, `char s[] = {"ab"}`, is not for the first letter alone.
            return self.letters(node)
        if node["kind"] != "InitListExpr":
            return packed(self.constant(node), kind, size)
        if isinstance(kind, Number | Pointer):
            return self.contents(children(node)[0], kind)
        if isinstance(kind, Array):
            held = b"".join(self.contents(item, kind.of) for item in children(node))
            return held.ljust(size, b"\0")
        assert isinstance(kind, Record)
        return self.members(node, kind).to_bytes(size, "little")

    def members(self, node: Node, kind: Record) -> int:
        """What an initializer in braces puts into a structure, as one number: members that
        are bits may lie in one byte."""
        fields = self.types.layout(kind).fields
        named = [self.called[node["field"]["id"]]] if "field" in node else fields
        whole = 0
        for name, item in zip(named, children(node), strict=False):
            place = fields[name]
            held = int.from_bytes(self.contents(item, place.type), "little")
            held &= (1 << place.width) - 1 if place.width else -1
            whole |= held << (8 * place.offset + place.start)
        return whole


def unnamed(node: Node) -> str:
    """The name of a type that has none: where it is declared, as `Types` reads it out of the
    type clang writes."""
    place = place_of(node)
    return f"at {place.get('file')}:{place.get('line')}:{place.get('col')}"


_LITERAL = Grammar(
    r"""
    start: _PREFIX? "\"" (PLAIN | OCTAL | HEX | LETTER | _SPLIT)* "\""

    _PREFIX: "L" | "u8" | "u" | "U"
    PLAIN: /[^"\\]+/
    OCTAL: "\\" /[0-7]{3}/
    HEX: "\\x" /[0-9A-F]+/ | "\\u" /[0-9A-F]{4}/ | "\\U" /[0-9A-F]{8}/
    LETTER: "\\" /[^0-7xuU]/
    // What keeps a letter after a number of base sixteen from being a digit of it.
    _SPLIT: "\"\""
    """
)
ESCAPES = {"n": 10, "t": 9, "r": 13, "v": 11, "f": 12, "b": 8, "a": 7}


class _Units(Transformer[Token, Any]):
    """Makes of the text of a string literal the numbers of its characters."""

    def start(self, pieces: list[list[int]]) -> list[int]:
        return [unit for piece in pieces for unit in piece]

    def PLAIN(self, text: Token) -> list[int]:
        return [ord(one) for one in text]

    def OCTAL(self, text: Token) -> list[int]:
        return [int(text[1:], 8)]

    def HEX(self, text: Token) -> list[int]:
        return [int(text[2:], 16)]

    def LETTER(self, text: Token) -> list[int]:
        return [ESCAPES.get(text[1], ord(text[1]))]


def characters(quoted: str) -> list[int]:
    """The characters of a string literal as clang writes it, in quotes and with escapes. In
    one of bytes, each byte is one."""
    return _Units().transform(_LITERAL.parse(quoted))


# What a constant is worth: a floating-point one of ten bytes is a fraction.
Value = int | float | Fraction


def converted(value: Value, kind: Type) -> Value:
    """A value as one of type `kind` holds it."""
    if isinstance(kind, Number) and kind.real:
        held = floating.exact(floating.encode(value, kind.size) or 0, kind.size)
        assert held is not None
        return held
    if isinstance(kind, Number) and kind.truth:
        return int(value != 0)
    if isinstance(value, float) and not math.isfinite(value):
        raise NotConstant(f"{value} as a whole number")
    bits = 8 * kind.size if isinstance(kind, Number) else 64
    whole = int(value) & mask(bits)
    return as_signed(whole, bits) if isinstance(kind, Number) and kind.signed else whole


def packed(value: Value, kind: Type, size: int) -> bytes:
    """The bytes of a number of type `kind`."""
    if isinstance(kind, Number) and kind.real:
        # That of the x87 has room for sixteen bytes and fills ten.
        return (floating.encode(value, kind.size) or 0).to_bytes(size, "little")
    if not isinstance(kind, Number | Pointer):
        raise NotConstant("a structure that is not written out in braces")
    return (int(value) & ((1 << (8 * size)) - 1)).to_bytes(size, "little")


def quotient(left: Value, right: Value) -> Value:
    """`left / right` as C has it: a whole one is cut towards zero."""
    if isinstance(left, float | Fraction) or isinstance(right, float | Fraction):
        return floating.divide(left, right)
    if not right:
        raise NotConstant("a division by zero")
    found = abs(left) // abs(right)
    return found if (left < 0) == (right < 0) else -found


LITERALS: dict[str, Callable[[Any], Value]] = {
    "IntegerLiteral": int,
    "CharacterLiteral": int,
    "FloatingLiteral": floating.read,
}
CONSTANTS: dict[str, Callable[[Unit, Node], Value]] = {
    "ImplicitCastExpr": Unit.cast,
    "CStyleCastExpr": Unit.cast,
    "UnaryOperator": Unit.unary,
    "BinaryOperator": Unit.binary,
    "ConditionalOperator": Unit.conditional,
}
OPERATORS: dict[str, Callable[[Any, Any], Value]] = {
    "+": lambda a, b: a + b,
    "-": lambda a, b: a - b,
    "*": lambda a, b: a * b,
    "/": quotient,
    "%": lambda a, b: a - b * quotient(a, b),
    "<<": lambda a, b: a << b,
    ">>": lambda a, b: a >> b,
    "&": lambda a, b: a & b,
    "|": lambda a, b: a | b,
    "^": lambda a, b: a ^ b,
    "<": lambda a, b: int(a < b),
    ">": lambda a, b: int(a > b),
    "<=": lambda a, b: int(a <= b),
    ">=": lambda a, b: int(a >= b),
    "==": lambda a, b: int(a == b),
    "!=": lambda a, b: int(a != b),
    "&&": lambda a, b: int(bool(a and b)),
    "||": lambda a, b: int(bool(a or b)),
    ",": lambda _, b: b,
}
