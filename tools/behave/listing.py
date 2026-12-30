"""The C that is looked at, as clang reads it."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ouroboros.codegen.names import tokens

Node = dict[str, Any]

# What the function that is looked at is called in the file that is compiled, and what it
# calls.
TESTED, SITE = "tested_function", "called_here_"
CLANG = (
    "clang", "-O1", "-ffreestanding", "-fwrapv", "-fno-strict-aliasing", "-w",
    "-fno-asynchronous-unwind-tables", "-mllvm", "-disable-loop-idiom-all",
    # Any address can be reached, and none is asked of a table that a linker makes.
    "-mcmodel=large", "-fno-pic", "-fno-pie", "-fno-stack-protector",
)  # fmt: skip


class NotToldError(Exception):
    """Nothing can be said of a function, for this reason."""


@dataclass(frozen=True, slots=True)
class Kind:
    """What a value is to the machine: how many bits, and what of them it goes by."""

    bits: int
    real: bool = False
    signed: bool = False
    leads: bool = False

    def cut(self, number: int) -> int:
        """The part of a register that is the value."""
        return number & (1 << max(self.bits, 8)) - 1


NOTHING = Kind(0)
WORD = Kind(64)
KINDS = {
    "void": NOTHING, "_Bool": Kind(1), "bool": Kind(1), "char": Kind(8, signed=True),
    "signed char": Kind(8, signed=True), "unsigned char": Kind(8),
    "short": Kind(16, signed=True), "unsigned short": Kind(16), "int": Kind(32, signed=True),
    "unsigned int": Kind(32), "long": Kind(64, signed=True), "unsigned long": WORD,
    "long long": Kind(64, signed=True), "unsigned long long": WORD,
    "__int128": Kind(128, signed=True), "unsigned __int128": Kind(128),
    "float": Kind(32, real=True), "double": Kind(64, real=True),
}  # fmt: skip


def kind_of(node: Node) -> Kind:
    """What kind of value an expression or a parameter has, by its type."""
    name = node["type"].get("desugaredQualType", node["type"]["qualType"])
    if name.endswith(("*", "*const", "*restrict", "*volatile")) or "(*" in name:
        return Kind(64, leads=True)
    plain = " ".join(word for word in name.split() if word not in ("const", "volatile"))
    if plain.startswith("enum "):
        return KINDS["unsigned int"]
    if plain not in KINDS:
        raise NotToldError(f"a value of type `{plain}` is passed or given back")
    return KINDS[plain]


@dataclass(frozen=True, slots=True)
class Site:
    """One call that the C writes down."""

    # Who is called. None for a call of an address.
    name: str | None
    # What is passed. None where the C says that it does not know.
    takes: tuple[Kind | None, ...]
    gives: Kind


def shared(sites: Sequence[Site]) -> tuple[Kind | None, ...]:
    """What each of several calls passes: a function may be given more at one than at
    another."""
    together = zip(*(site.takes for site in sites), strict=False)
    return tuple(kinds[0] if len({*kinds}) == 1 else None for kinds in together)


@dataclass(frozen=True, slots=True)
class Another:
    """A function that is a plain one, called in another way."""

    plain: str
    # Which of its arguments the plain one does not have.
    more: tuple[int, ...] = ()
    # What the plain one is given after its own arguments.
    fixed: tuple[int, ...] = ()

    def takes(self, own: list[Kind | None]) -> tuple[Kind | None, ...]:
        """What the plain one takes where this one is given `own`."""
        kept = [kind for at, kind in enumerate(own) if at not in self.more]
        return (*kept, *(WORD for _ in self.fixed))


# glibc's header says that `atoi(s)` is `(int)strtol(s, NULL, 10)`. Its `printf` that checks
# what it is given takes a flag before that. The C says `atoi` and `printf` for both.
ANOTHER = {"atoi": Another("strtol", fixed=(0, 10)), "__printf_chk": Another("printf", (0,))}


@dataclass(slots=True)
class Listing:
    """The C of a program."""

    # All but the functions: headers, structures, operations and objects.
    before: str = ""
    functions: dict[str, str] = field(default_factory=dict)
    # The operations that C has no sign for, which stand in `before`.
    helpers: set[str] = field(default_factory=set)

    @classmethod
    def read(cls, text: str) -> Listing:
        """Take a listing apart. A function starts after an empty line, its body is between
        two lines that are one bracket each, and what is `static` is no function of the
        program."""
        listing, held, inside = cls(), [], False
        for line in [*text.splitlines(), ""]:
            held.append(line)
            inside = (inside or line == "{") and line != "}"
            if not inside and line in ("", "}"):
                listing._add(held)
                held = []
        return listing

    def _add(self, lines: list[str]) -> None:
        heading = lines[lines.index("{") - 1] if "{" in lines else ""
        name = heading.partition("(")[0].split(" ")[-1].lstrip("*")
        if name and not heading.startswith("static"):
            self.functions[name] = "\n".join(lines)
            return
        self.helpers.add(name)
        self.before += "\n".join(lines) + "\n"

    def alone(self, name: str) -> str:
        """A file with one function in it. The others are declared, no more, so that the
        compiler knows nothing of what they do."""
        told = [_heading(text) + ";" for text in self.functions.values()]
        text = self.functions[name]
        heading = _heading(text)
        renamed = heading.replace(f"{name}(", f"{TESTED}(", 1)
        return "\n".join([self.before, *told, text.replace(heading, renamed, 1), ""])


def numbers_in(text: str) -> set[int]:
    """The whole numbers that a text of C mentions."""
    found = set()
    for kind, piece in tokens(text):
        try:
            found |= {int(piece.rstrip("uUlL"), 0)} if kind == "NUMBER" else set()
        except ValueError:
            # A real number, or one with eight as its base.
            continue
    return found


def _heading(text: str) -> str:
    lines = text.split("\n")
    return lines[lines.index("{") - 1]


def clang(*options: str) -> str:
    """What clang prints. What it does not take is not told, with its first error."""
    ran = subprocess.run([*CLANG, *options], capture_output=True, text=True, check=False)
    if ran.returncode:
        errors = [line for line in ran.stderr.splitlines() if "error: " in line]
        first = errors[0].partition("error: ")[2] if errors else ran.stderr.strip()[-200:]
        raise NotToldError(f"does not compile: {first}")
    return ran.stdout


def walk(node: Node) -> Iterator[Node]:
    """A node of clang's tree and all it holds."""
    yield node
    for held in node.get("inner", ()):
        yield from walk(held)


@dataclass(slots=True)
class Tested:
    """The function that is looked at, as clang reads it."""

    source: bytes
    tree: Node
    helpers: set[str]
    sites: list[Site] = field(default_factory=list)
    # What to write over the source: from where, to where, and what.
    edits: list[tuple[int, int, bytes]] = field(default_factory=list)

    @property
    def takes(self) -> dict[str, Kind]:
        held = [one for one in self.tree["inner"] if one["kind"] == "ParmVarDecl"]
        return {one.get("name", ""): kind_of(one) for one in held}

    @property
    def gives(self) -> Kind:
        """What it gives back, by the first `return` that has a value."""
        for node in walk(self.tree):
            if node.get("kind") == "ReturnStmt" and node.get("inner"):
                return kind_of(node["inner"][0])
        return NOTHING

    def rewritten(self) -> bytes:
        """The source with a name of its own for each call, so that it can be told from the
        others when the code runs, and so that the compiler keeps each as it is."""
        for node in walk(self.tree):
            if node.get("kind") == "CallExpr":
                self._name(node["inner"][0], node)
        out = self.source
        for start, stop, text in sorted(self.edits, reverse=True):
            out = out[:start] + text + out[stop:]
        return out

    def _name(self, called: Node, call: Node) -> None:
        if called.get("castKind") == "BuiltinFnToFnPtr":
            return
        while called["kind"] == "ImplicitCastExpr":
            called = called["inner"][0]
        named = called.get("referencedDecl", {})
        name = named.get("name") if named.get("kind") == "FunctionDecl" else None
        if name in self.helpers:
            return
        start, stop = self._range(called)
        own = f"{SITE}{len(self.sites)}"
        takes = [self._taken(one) for one in call["inner"][1:]]
        plain = ANOTHER.get(name or "", Another("")).takes(takes)
        self.sites.append(Site(name, plain, kind_of(call)))
        if name is not None:
            self.edits.append((start, stop, own.encode()))
            self._declare(f"extern __typeof__({name}) {own};\n")
            return
        # What is called is an address. It is noted, and one of our own is called instead.
        self._declare(f"extern void *{own}(void *);\n")
        whole = self.source[start:stop].decode()
        self.edits.append((start, start, f"((__typeof__({whole})){own}((void *)(".encode()))
        self.edits.append((stop, stop, b")))"))

    def _declare(self, text: str) -> None:
        start = self._range(self.tree)[0]
        self.edits.append((start, start, text.encode()))

    def _taken(self, node: Node) -> Kind | None:
        after = self.source[self._range(node)[1] :].lstrip()
        return None if after.startswith(b"/* undefined */") else kind_of(node)

    def _range(self, node: Node) -> tuple[int, int]:
        start, stop = node["range"]["begin"], node["range"]["end"]
        if "offset" not in start or "offset" not in stop:
            raise NotToldError("calls something within a macro")
        return start["offset"], stop["offset"] + stop["tokLen"]


def understood(source: str, helpers: set[str], scratch: Path) -> Tested:
    """What clang says of the one function in a file."""
    path = scratch / "alone.c"
    path.write_text(source, encoding="utf-8")
    tree = ("-fsyntax-only", "-Xclang", "-ast-dump=json", "-Xclang", f"-ast-dump-filter={TESTED}")
    printed = clang(*tree, str(path))
    node, _ = json.JSONDecoder().raw_decode(printed, printed.index("{"))
    return Tested(source.encode(), node, helpers)
