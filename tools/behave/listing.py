"""The C that is looked at, as clang reads it."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ouroboros.codegen.names import identifiers, tokens

from .bare import head_of

Node = dict[str, Any]

# What the function that is looked at is called in the file that is compiled, what it calls,
# and where it finds what a register held at the start.
TESTED, SITE, REGISTER = "tested_function", "called_here_", "held_at_first_"
# What is held where nobody has written: on the stack, in a variable that is nowhere, and in
# one of those that is an array or a structure.
STACKED, UNSET, HOLLOW = "STACK", "NOTHING", "HOLLOW"
# How many bytes an array has at most that is filled.
LARGEST = 1 << 16
# What C itself does not have. It is beside source files that include the headers they need.
OURS = "ouro.h"
# What that header takes from `math.h` for operations of a processor, which are no calls.
AT_ONCE = ["isnan"]
AT_ONCE += [
    f"{name}{size}"
    for name in ("fabs", "sqrt", "ceil", "floor", "round")
    for size in ("", "f", "l")
]
CLANG = (
    "clang", "-O1", "-ffreestanding", "-fno-strict-overflow", "-fno-strict-aliasing", "-w",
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


def type_of(node: Node) -> str:
    """The type of an expression or a variable, whatever name the C has for it."""
    return node["type"].get("desugaredQualType", node["type"]["qualType"])


def kind_of(node: Node) -> Kind:
    """What kind of value an expression or a parameter has, by its type."""
    name = type_of(node)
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


def given_back(sites: Sequence[Site], unknown: Sequence[Kind] = (WORD,)) -> list[Kind]:
    """What a call gives back, so that each of several finds what it takes of it: one may take
    64 bits where another takes 128, or a real number. `unknown` is it if none takes any."""
    kinds = sorted({site.gives for site in sites if site.gives.bits}, key=lambda one: one.bits)
    last = {kind.real: kind for kind in kinds}
    return list(last.values()) or [*unknown]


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

    def own(self, takes: Sequence[Kind | None]) -> list[Kind | None]:
        """What this one takes where the plain one takes `takes`."""
        kinds = list(takes[: len(takes) - len(self.fixed)])
        for at in self.more:
            kinds.insert(at, WORD)
        return kinds

    def takes(self, own: list[Kind | None]) -> tuple[Kind | None, ...]:
        """What the plain one takes where this one is given `own`."""
        kept = [kind for at, kind in enumerate(own) if at not in self.more]
        return (*kept, *(WORD for _ in self.fixed))


# glibc's header says that `atoi(s)` is `(int)strtol(s, NULL, 10)`. Its `printf` that checks
# what it is given takes a flag before that. The C says `atoi` and `printf` for both.
ANOTHER = {"atoi": Another("strtol", fixed=(0, 10)), "__printf_chk": Another("printf", (0,))}
# What an instruction asks the processor or tells it, and no code can work out, with what comes
# back. The C has a function for each, and to ask is as good as to call it. The last one is there
# to stop the program.
QUESTIONS = {
    "xtest": Kind(1), "xend": NOTHING, "rdtsc": WORD, "invalidInstructionException": NOTHING,
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Alone:
    """A file with one function in it."""

    text: str
    # The operations that C has no sign for, which are written out in the file.
    operations: set[str]
    # Whether nothing says what a call gives back. Then that is as wide as what is taken.
    bare: bool = False
    # Where the headers are that it includes, beside those of the system.
    folders: tuple[Path, ...] = ()

    @property
    def options(self) -> tuple[str, ...]:
        """What the compiler is told beside what it is told for every C."""
        found = [f"-I{folder}" for folder in self.folders]
        return (*LOOSE, "-fno-math-errno", *found) if self.bare or found else ()


@dataclass(slots=True)
class Listing:
    """The C of a program."""

    # All but the functions: headers, structures, operations and objects.
    before: str = ""
    functions: dict[str, str] = field(default_factory=dict)
    # The operations that C has no sign for, which stand in `before`.
    helpers: set[str] = field(default_factory=set)
    # Of C in source files with headers: the file that each function is in, by itself.
    files: dict[str, Listing] = field(default_factory=dict)
    # Where the headers are that a file includes.
    folders: tuple[Path, ...] = ()

    @classmethod
    def of(cls, place: Path) -> Listing:
        """The C in a file, or in all the files of a folder."""
        if (place / OURS).is_file():
            return cls._of_sources(place)
        files = sorted(place.glob("*.c")) if place.is_dir() else [place]
        return cls.read("\n\n".join(file.read_text(encoding="utf-8") for file in files))

    @classmethod
    def _of_sources(cls, place: Path) -> Listing:
        """The C in source files with their headers. A function is looked at with what its own
        file knows, and no more."""
        listing = cls()
        helpers = cls.read((place / OURS).read_text(encoding="utf-8")).helpers - {*QUESTIONS}
        at_once = "\n".join(f"#define {name} __builtin_{name}" for name in AT_ONCE)
        files = (path for path in place.rglob("*") if path.is_file() and path.suffix != ".h")
        for path in sorted(files):
            # All files know what is in this one, so that each function can call another.
            text = "\n" + path.read_text(encoding="utf-8")
            file = cls.read(text.replace("\nstatic ", "\n"))
            file.before += f"{at_once}\n"
            file.helpers = helpers
            file.folders = (place, path.parent)
            listing.functions |= file.functions
            listing.files |= dict.fromkeys(file.functions, file)
        return listing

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

    def alone(self, name: str) -> Alone:
        """A file with one function in it. The others are declared, no more, so that the
        compiler knows nothing of what they do."""
        if name in self.files:
            return self.files[name].alone(name)
        text = self.functions[name]
        known = [one for one in identifiers(text) if one in self.functions]
        headings = {one: _heading(self.functions[one]) for one in known}
        renamed = headings[name].replace(f"{name}(", f"{TESTED}(", 1)
        text = text.replace(headings[name], renamed, 1)
        if "#include" in self.before:
            told = [f"{heading};" for heading in headings.values()]
            text = "\n".join([self.before, *told, text, ""])
            return Alone(text, self.helpers, folders=self.folders)
        before, operations = head_of(self.functions[name], headings)
        return Alone(f"{before}\n{self.before}\n{text}\n", operations, bare=True)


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


# C that says little of its types has numbers for addresses, and the other way round.
LOOSE = ("-Wno-int-conversion", "-Wno-incompatible-pointer-types")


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


def _unwidened(node: Node) -> Node:
    """What is passed to a function that nobody says the parameters of. C makes a real number
    of 32 bits one of 64 for it, and who wrote the C did not mean that."""
    widened = node["kind"] == "ImplicitCastExpr" and node.get("castKind") == "FloatingCast"
    return node["inner"][0] if widened else node


def _takes_wide(node: Node) -> bool:
    """Whether what stands first in a node is used as 128 bits: made so, or shifted by 64."""
    if node.get("opcode") == ">>":
        return node["inner"][1].get("value") == "64"
    return node.get("castKind") == "IntegralCast" and "__int128" in type_of(node)


@dataclass(slots=True)
class Tested:
    """The function that is looked at, as clang reads it."""

    alone: Alone
    source: bytes
    tree: Node
    sites: list[Site] = field(default_factory=list)
    # The calls that something of 128 bits is taken from, and those that nothing is taken from.
    wide: set[str] = field(default_factory=set)
    statements: set[str] = field(default_factory=set)
    # The variables that others may be told the place of.
    shown: set[str] = field(default_factory=set)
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
        self._look(self.tree)
        for node in walk(self.tree):
            if node.get("kind") == "CallExpr":
                self._name(node["inner"][0], node)
            elif node.get("kind") in ("CompoundStmt", "IfStmt"):
                # What an `if` asks comes first in it, and is no statement.
                inner = node.get("inner", ())[node["kind"] == "IfStmt" :]
                self.statements |= {one["id"] for one in inner if "id" in one}
            elif _takes_wide(node):
                self.wide.add(node["inner"][0]["id"])
            elif node.get("kind") == "VarDecl" and not {"init", "storageClass"} & node.keys():
                self._begin(node)
        out = self.source
        for start, stop, text in sorted(self.edits, reverse=True):
            out = out[:start] + text + out[stop:]
        return out

    def _look(self, node: Node, through: bool = False) -> None:
        """Find the variables that others may be told the place of. Where a variable is only
        read or written through its place (`through`), nobody is told."""
        kind = node.get("kind")
        if kind == "CallExpr":
            through = False
        elif kind == "ArraySubscriptExpr" or (kind, node.get("opcode")) == ("UnaryOperator", "*"):
            through = True
        place = node.get("castKind") == "ArrayToPointerDecay" or node.get("opcode") == "&"
        if place and kind != "BinaryOperator" and not through:
            named = (one.get("referencedDecl", {}) for one in walk(node))
            self.shown |= {one["id"] for one in named if one}
        for held in node.get("inner", ()):
            self._look(held, through)

    def _begin(self, node: Node) -> None:
        """Let a variable begin with something: one that stands for a register as what that
        held at the start, one that others are told the place of as what is on the stack
        there, and any other as what no code can count on. If it had nothing, a compiler could
        leave out all that comes to where it is used."""
        name, stop, kind = node["name"], self._stop(node), type_of(node)
        # A pointer to a structure is one word, and nobody may write to where it leads.
        whole = kind.startswith(("struct ", "union ")) and not kind.endswith("*")
        several = whole or kind.endswith("]")
        nobody = STACKED if node["id"] in self.shown else HOLLOW if several else UNSET
        held = f"{REGISTER}{name.removeprefix('in_') if name.startswith('in_') else nobody}"
        self._declare(f"extern char {held}[];\n")
        begin = f" = *(__typeof__({name}) *){held}"
        if several:
            fill = f"__builtin_memset(&{name}, *{held}, sizeof {name})"
            begin = f"; if (sizeof {name} <= {LARGEST}) {fill}"
        self.edits.append((stop, stop, begin.encode()))

    def _name(self, called: Node, call: Node) -> None:
        """Note a call, and give it a name of its own."""
        if called.get("castKind") == "BuiltinFnToFnPtr":
            return
        while called["kind"] == "ImplicitCastExpr":
            called = called["inner"][0]
        named = called.get("referencedDecl", {})
        name = named.get("name") if named.get("kind") == "FunctionDecl" else None
        if name in self.alone.operations:
            return
        own = f"{SITE}{len(self.sites)}"
        takes = [self._taken(one) for one in call["inner"][1:]]
        plain = ANOTHER.get(name or "", Another("")).takes(takes)
        gives = Kind(128) if self._is_wide(call) else kind_of(call)
        # Where nobody takes a result, its type does not say that there is one.
        gives = NOTHING if call["id"] in self.statements else gives
        self.sites.append(Site(name, plain, gives))
        if name is None:
            self._ask_the_way(own, called, call)
            return
        self.edits.append((*self._range(called), own.encode()))
        like = self._shape(call).format(own) if self.alone.bare else f"__typeof__({name}) {own}"
        self._declare(f"extern {like};\n")

    def _ask_the_way(self, own: str, called: Node, call: Node) -> None:
        """Have the code say which address it is about to call, and give it another one."""
        self._declare(f"extern void *{own}(void *);\n")
        start, stop = self._range(called)
        whole = self.source[start:stop].decode()
        way = self._shape(call).format("(*)") if self.alone.bare else f"__typeof__(&*({whole}))"
        self.edits.append((start, start, f"(({way}){own}((void *)(".encode()))
        self.edits.append((stop, stop, b")))"))

    def _is_wide(self, call: Node) -> bool:
        """Whether 128 bits are taken from a call that nobody says the result of."""
        return self.alone.bare and call["id"] in self.wide

    def _shape(self, call: Node) -> str:
        """The type a function has by what a call passes and takes, with `{}` for its name."""
        gives = "unsigned __int128" if self._is_wide(call) else call["type"]["qualType"]
        passed = ", ".join(_unwidened(one)["type"]["qualType"] for one in call["inner"][1:])
        return f"{gives} {{}}({passed})"

    def _declare(self, text: str) -> None:
        start = self._range(self.tree)[0]
        self.edits.append((start, start, text.encode()))

    def _taken(self, node: Node) -> Kind | None:
        after = self.source[self._stop(node) :].lstrip()
        if after.startswith(b"/* undefined */"):
            return None
        return kind_of(_unwidened(node) if self.alone.bare else node)

    def _range(self, node: Node) -> tuple[int, int]:
        start, stop = node["range"]["begin"], node["range"]["end"]
        if "offset" not in start or "offset" not in stop:
            raise NotToldError("calls something within a macro")
        return start["offset"], self._stop(node)

    def _stop(self, node: Node) -> int:
        """Where a node ends. It may start with a macro: `bool` is one."""
        stop = node["range"]["end"]
        stop = stop.get("expansionLoc", stop)
        return stop["offset"] + stop["tokLen"]


def understood(alone: Alone, scratch: Path) -> Tested:
    """What clang says of the one function in a file."""
    path = scratch / "alone.c"
    path.write_text(alone.text, encoding="utf-8")
    tree = ("-fsyntax-only", "-Xclang", "-ast-dump=json", "-Xclang", f"-ast-dump-filter={TESTED}")
    printed = clang(*alone.options, *tree, str(path))
    node, _ = json.JSONDecoder().raw_decode(printed, printed.index("{"))
    return Tested(alone, alone.text.encode(), node)
