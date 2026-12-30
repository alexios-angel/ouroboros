#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.13.*"
# dependencies = [
#     "pygit2>=1.18",
#     "tree-sitter>=0.25",
#     "tree-sitter-python>=0.25",
#     "tree-sitter-rust>=0.24",
# ]
# ///
"""Score how well our code can be maintained, by a published model with a fixed pass mark.

The model is "SIG/TÜV NORD CERT Evaluation Criteria Trusted Product Maintainability: Guidance
for Producers", version 18.2 of 9 September 2026. `MODEL` holds its limits for 4 of 5 stars.
The score passes when the Rust meets all 13 of them and none of the same 13 numbers of the
Python is worse than it was at commit 60ffce80. The limits and the meanings below were fixed
before the first run on this code. When the score fails, repair the code and leave them alone.

With `--since` it tells what a change does to the score before it is committed: which of the
numbers are worse than they were, and by which functions and files.

What the words of the model mean here:

Code: `crates/*/src/**/*.rs` and `src/ouroboros/**/*.py`, each language by itself. Tests are
left out: what stands under `#[cfg(test)]` or `#[test]`, also when it is a `mod` with a file of
its own, files named `tests.rs` and folders named `tests`. So is what a program wrote
(`GENERATED`).

Line of code: a line that is not empty and not only a comment. Documentation is a comment, and
so is a Python string that is a statement by itself.

Unit: a function or method that has a name and a body, from the line of its `fn` or `def` to
its last one. All that is written inside it counts to it: closures, functions, classes. The
shares of unit size, complexity and interfacing are shares of the lines of code in units: SIG
finds its limits that way, from the weight of a unit over the weight of all units (Alves,
Ypma and Visser, "Deriving Metric Thresholds from Benchmark Data", 2010).

Complexity: 1, and 1 more for each `if`, `elif`, `while`, `for`, `except`, `let ... else`,
`&&`, `||`, `and`, `or`, for each `if` and `for` of a comprehension, for the guard of an arm,
and for each arm of a `match` but one. The words between a macro's brackets count as they do
elsewhere; what the macro makes of them does not. Nor do `loop`, `finally` and `?`.

Parameters: those of the signature without `self` and `cls`; `*args` is one.

Module: a file, with each `mod` that is written out in it. Its incoming dependencies are the
other files of code that name something of it in a `use`, an import or a path with `::`; the
line `mod name;` names nothing. A name that is passed on, by `pub use`, an import or `*`,
counts for the file that defines it. If that one is not ours, it counts for the last file of
ours that passes it on, and so does a name that only a macro spells out.

Duplication: lines of code are compared without comments and the white space around them. Of a
block of 7 or more lines that is there again, the later place is redundant, in the order of
the files' names. Both may be in one file, but no line is in both.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import ClassVar, NamedTuple

import pygit2
import tree_sitter_python
import tree_sitter_rust
from tree_sitter import Language, Node, Parser

ROOT = Path(__file__).resolve().parent.parent
GENERATED = ("src/ouroboros/sleigh/slatypes.py",)
# How many equal lines are a block.
BLOCK = 7
COMMENTS = ("line_comment", "block_comment", "comment")
# The words a path in Rust is made of.
NAMES = ("identifier", "type_identifier", "crate", "self", "super")
# Turns every letter but the end of a line into a space.
WIPE = bytes(10 if byte == 10 else 32 for byte in range(256))

# The full name of a module or of something in it: ("ouro_ir", "cfg_to_scf", "exits").
Name = tuple[str, ...]


class Limit(NamedTuple):
    """At most `share` percent of the lines may be in what has more than `over` of something."""

    of: str
    over: int
    share: float

    @property
    def title(self) -> str:
        """What the lines of the table call it."""
        return f"{self.of} over {self.over}" if self.over else self.of


COPIED = "redundant lines"
SIZE = "lines of a unit"
COMPLEXITY = "complexity of a unit"
PARAMETERS = "parameters of a unit"
USERS = "users of a module"
MODEL = (
    Limit(COPIED, 0, 5.8),
    Limit(SIZE, 15, 48.0),
    Limit(SIZE, 30, 24.2),
    Limit(SIZE, 60, 9.1),
    Limit(COMPLEXITY, 5, 20.7),
    Limit(COMPLEXITY, 10, 7.5),
    Limit(COMPLEXITY, 25, 1.1),
    Limit(PARAMETERS, 2, 15.4),
    Limit(PARAMETERS, 4, 3.4),
    Limit(PARAMETERS, 6, 0.9),
    Limit(USERS, 10, 9.7),
    Limit(USERS, 20, 5.3),
    Limit(USERS, 50, 1.8),
)


@dataclass(slots=True)
class Unit:
    """A function or method, with the numbers of its first and last line."""

    name: str
    first: int
    last: int
    parameters: int
    complexity: int = 1
    lines: int = 0


def kind(node: Node | None) -> str:
    """What the grammar calls `node`."""
    return node.type if node else ""


def said(node: Node | None) -> str:
    """The text of `node`."""
    return node.text.decode() if node and node.text else ""


def arms(word: Node) -> int:
    """How many arms the `match` has that begins with `word`."""
    after = word.next_sibling
    while after:
        count = sum(kind(part) in ("match_arm", "case_clause", "=>") for part in after.children)
        if count:
            return count
        after = after.next_sibling
    return 0


def decisions(node: Node) -> int:
    """How many more ways through its function `node` makes."""
    match node.type:
        case "if" | "elif" | "while" | "except" | "and" | "or":
            return 1
        case "for":
            # The `for` of `impl A for B` is no loop.
            loops = ("for_expression", "for_statement", "for_in_clause", "token_tree")
            return int(kind(node.parent) in loops)
        case "else":
            return int(kind(node.parent) == "let_declaration")
        case "match":
            return max(0, arms(node) - 1)
        case "&&" | "||":
            # Between the brackets of a macro `&&x` and `|| x` begin with these words too.
            before = node.prev_sibling
            return int(before is not None and before.is_named and said(before) != "move")
    return 0


@dataclass
class File:
    """What the model asks of one file. The classes below know the languages."""

    path: str
    module: Name
    text: bytearray
    lines: list[str] = field(default_factory=list)
    units: list[Unit] = field(default_factory=list)
    # What each module of the file calls its own: an import with the path it stands for, and
    # what is defined here with an empty one.
    names: dict[Name, dict[str, Name]] = field(default_factory=lambda: defaultdict(dict))
    # Who says what: the paths, the single words, and the modules all of which is imported.
    paths: set[tuple[Name, Name]] = field(default_factory=set)
    words: set[tuple[Name, str]] = field(default_factory=set)
    globs: list[tuple[Name, Name]] = field(default_factory=list)
    # The modules that are only for tests.
    tests: list[Name] = field(default_factory=list)

    # The folders that the files of the language are in, and how their names end.
    folder: ClassVar[str]
    endings: ClassVar[tuple[str, ...]]
    parser: ClassVar[Parser]
    function: ClassVar[str]

    @classmethod
    def owns(cls, path: Path) -> bool:
        """Whether `path` is a file of the language."""
        folder = Path(*path.parts[: len(Path(cls.folder).parts)])
        return path.suffix in cls.endings and folder.match(cls.folder)

    def read(self) -> None:
        """Go through the file once and note all of the above."""
        tree = self.parser.parse(bytes(self.text)).root_node
        if tree.has_error:
            raise SystemExit(f"{self.path}: the grammar does not know all of this file")
        end = 0
        for node in self.code(tree):
            if node.start_byte < end:
                self.units[-1].complexity += decisions(node)
            elif node.type == self.function:
                end = node.end_byte
                self.units.append(self.unit(node))
            self.note(node)
        self.lines = [line.strip() for line in self.text.decode().split("\n")]
        for unit in self.units:
            unit.lines = sum(map(bool, self.lines[unit.first - 1 : unit.last]))

    def code(self, tree: Node) -> Iterator[Node]:
        """Each node that is code, before what is in it; the rest is wiped out of the text."""
        waiting = [tree]
        while waiting:
            node = waiting.pop()
            yield node
            kept, others = self.split(node.children)
            for other in others:
                wiped = (other.text or b"").translate(WIPE)
                self.text[other.start_byte : other.end_byte] = wiped
            waiting.extend(reversed(kept))

    def unit(self, node: Node) -> Unit:
        """The function that `node` is."""
        name = said(node.child_by_field_name("name"))
        parameters = node.child_by_field_name("parameters")
        count = self.parameters(parameters.named_children if parameters else [])
        return Unit(name, node.start_point.row + 1, node.end_point.row + 1, count)

    def bring(self, here: Name, path: Name, name: str) -> None:
        """Note that the module `here` imports `path` and calls it `name`."""
        if name == "*":
            path = path[:-1]
            self.globs.append((here, path))
        else:
            self.names[here][name] = path
        self.paths.add((here, path))

    def split(self, children: list[Node]) -> tuple[list[Node], list[Node]]:
        """Those of `children` that are code, and the others."""
        raise NotImplementedError

    def parameters(self, children: list[Node]) -> int:
        """How many of the parts of a signature are parameters."""
        raise NotImplementedError

    def note(self, node: Node) -> None:
        """Note what `node` defines, imports or names."""
        raise NotImplementedError


def for_tests(attribute: Node) -> bool:
    """Whether what stands under `attribute` is only there for tests."""
    text = "".join(said(attribute).split())
    return text in ("#[test]", "#[cfg(test)]") or text.startswith("#[cfg(all(test,")


def used(tree: Node | None, before: Name = ()) -> Iterator[tuple[Name, str]]:
    """Each path of a `use`, with the name it gives to it: `a::{b as c, d::*}` has two."""
    if tree is None or tree.type in COMMENTS:
        return
    inner = tree.child_by_field_name("path")
    if tree.type in ("use_list", "scoped_use_list"):
        parts = tree.named_children if tree.type == "use_list" else tree.named_children[-1:]
        for part in parts:
            yield from used(part, (*before, *said(inner).split("::")) if inner else before)
        return
    path = (*before, *said(inner if tree.type == "use_as_clause" else tree).split("::"))
    if path[-1] == "self" and len(path) > 1:
        path = path[:-1]
    yield path, said(tree.child_by_field_name("alias")) or path[-1]


@dataclass
class Rust(File):
    """A file of Rust."""

    # Each `mod` written out around the place we are at, with its end; the innermost is last.
    around: list[tuple[int, Name]] = field(default_factory=list)
    # Where the last `use` ends.
    imported: int = 0
    # The path that is being read, and whether `::` was its last word.
    begun: Name = ()
    joined: bool = False

    folder = "crates/*/src"
    endings = (".rs",)
    parser = Parser(Language(tree_sitter_rust.language()))
    function = "function_item"

    @property
    def here(self) -> Name:
        """The module we are in."""
        return self.around[-1][1] if self.around else self.module

    def split(self, children: list[Node]) -> tuple[list[Node], list[Node]]:
        kept: list[Node] = []
        others: list[Node] = []
        above: list[Node] = []
        for child in children:
            if child.type in COMMENTS:
                others.append(child)
            elif child.type == "attribute_item":
                above.append(child)
            elif any(map(for_tests, above)):
                others.extend((*above, child))
                above = []
                self.test(child)
            else:
                kept.extend((*above, child))
                above = []
        return kept + above, others

    def test(self, node: Node) -> None:
        """Note the module `node` when it is one: it is only there for tests."""
        if node.type == "mod_item":
            self.tests.append((*self.here, said(node.child_by_field_name("name"))))

    def parameters(self, children: list[Node]) -> int:
        named = [child for child in children if child.type == "parameter"]
        return sum(kind(child.child_by_field_name("pattern")) != "self" for child in named)

    def note(self, node: Node) -> None:
        while self.around and node.start_byte >= self.around[-1][0]:
            self.around.pop()
        if node.start_byte < self.imported:
            return
        if node.type == "use_declaration":
            self.imported = node.end_byte
            for path, name in used(node.child_by_field_name("argument")):
                self.bring(self.here, path, name)
        elif node.type == "mod_item" and node.child_by_field_name("body"):
            self.around.append(
                (node.end_byte, (*self.here, said(node.child_by_field_name("name"))))
            )
            self.names.setdefault(self.here, {})
        elif node.type.endswith("_item") or node.type == "macro_definition":
            self.names[self.here].setdefault(said(node.child_by_field_name("name")), ())
        elif not node.children:
            self.word(node)

    def word(self, node: Node) -> None:
        """Note a name, or put it to the path before it when `::` stands between them."""
        if node.type == "::":
            self.joined = bool(self.begun)
            return
        name = (said(node),) if node.type in NAMES else ()
        if self.joined and name:
            self.begun += name
        else:
            if len(self.begun) > 1:
                self.paths.add((self.here, self.begun))
            self.begun = name
            self.words.update((self.here, word) for word in name)
        self.joined = False


def is_text(node: Node) -> bool:
    """Whether `node` is a string that is a statement by itself."""
    texts = ("string", "concatenated_string")
    return node.type == "expression_statement" and all(
        part.type in texts for part in node.named_children
    )


class Python(File):
    """A file of Python."""

    folder = "src/ouroboros"
    # The second kind only says what a compiled module defines.
    endings = (".py", ".pyi")
    parser = Parser(Language(tree_sitter_python.language()))
    function = "function_definition"

    def split(self, children: list[Node]) -> tuple[list[Node], list[Node]]:
        kept: list[Node] = []
        others: list[Node] = []
        for child in children:
            (others if child.type in COMMENTS or is_text(child) else kept).append(child)
        return kept, others

    def parameters(self, children: list[Node]) -> int:
        marks = (*COMMENTS, "positional_separator", "keyword_separator")
        names = [said(child).split(":")[0].strip() for child in children if child.type not in marks]
        return len(names) - (names[:1] in (["self"], ["cls"]))

    def note(self, node: Node) -> None:
        if node.type in ("class_definition", "function_definition", "assignment"):
            name = node.child_by_field_name("name") or node.child_by_field_name("left")
            self.names[self.module].setdefault(said(name), ())
        elif node.type in ("import_statement", "import_from_statement"):
            for path, name in self.imports(node):
                self.bring(self.module, path, name)

    def imports(self, node: Node) -> Iterator[tuple[Name, str]]:
        """Each path of ours that an import brings, with the name it gives to it."""
        source = node.child_by_field_name("module_name")
        base = self.base(said(source))
        parts = [part for part in node.named_children if part.type not in COMMENTS]
        for part in parts[1:] if source else parts:
            path = (*base, *said(part.child_by_field_name("name") or part).split("."))
            name = said(part.child_by_field_name("alias"))
            if path[0] == self.module[0]:
                yield ("crate", *path[1:]), name or (path[-1] if source else path[0])

    def base(self, text: str) -> Name:
        """The full name of the module that a `from` calls `text`."""
        name = text.lstrip(".")
        up = len(text) - len(name)
        package = self.module if Path(self.path).stem == "__init__" else self.module[:-1]
        above = package[: len(package) + 1 - up] if up else ()
        return (*above, *filter(None, name.split(".")))


class Modules:
    """Every module of a language, to find the one that defines a name."""

    def __init__(self, files: list[File]) -> None:
        self.homes: dict[Name, str] = {}
        self.names: dict[Name, dict[str, Name]] = {}
        self.globs: dict[Name, list[Name]] = defaultdict(list)
        for file in files:
            for module in (file.module, *file.names):
                self.homes.setdefault(module, file.path)
                self.names.setdefault(module, {}).update(file.names.get(module, {}))
        # They are looked up before the first is noted: two could lead to each other.
        found = [(here, self.find(here, path)) for file in files for here, path in file.globs]
        for here, module in found:
            if module:
                self.globs[here].append(module)

    def find(self, here: Name, path: Name) -> Name | None:
        """The module that defines what `here` calls `path`; none when that is not ours."""
        rest = path
        while rest[:1] in (("crate",), ("self",), ("super",)):
            here = {"crate": here[:1], "self": here, "super": here[:-1]}[rest[0]]
            rest = rest[1:]
        if len(rest) < len(path):
            return self.walk(here, rest)
        meant = self.names[here].get(path[0])
        # After `use same::same` the first word of a path is still the crate.
        if (*here, path[0]) in self.names or (meant is not None and meant[:1] != path[:1]):
            return self.walk(here, path)
        for module in self.globs[here]:
            if path[0] in self.names[module] or (*module, path[0]) in self.names:
                return self.walk(module, path)
        return self.walk(path[:1], path[1:]) if path[:1] in self.names else None

    def walk(self, at: Name, rest: Name) -> Name:
        """Go down `rest` from the module `at`, to the module that defines what is at its end."""
        for number, name in enumerate(rest):
            left = rest[number + 1 :]
            meant = self.names[at].get(name)
            if (*at, name) in self.names and (left or not meant):
                at = (*at, name)
                continue
            if meant:
                return self.find(at, (*meant, *left)) or at
            passed = [module for module in self.globs[at] if name in self.names[module]]
            return self.walk(passed[0], rest[number:]) if passed and meant is None else at
        return at

    def users(self, files: list[File]) -> dict[str, set[str]]:
        """For each file the others among `files` that use something of it."""
        users: dict[str, set[str]] = defaultdict(set)
        for file in files:
            found = {self.find(here, path) for here, path in file.paths}
            for here, word in file.words:
                known = [module for module in self.globs[here] if word in self.names[module]]
                found.update(self.walk(module, (word,)) for module in known)
            for path in {self.homes[module] for module in found if module} - {file.path}:
                users[path].add(file.path)
        return users


class Block(NamedTuple):
    """Lines of code that follow each other: how many come before them, and their numbers."""

    path: str
    at: int
    rows: list[int]


@dataclass(slots=True)
class Copy:
    """Lines that are there again: their numbers, and where the same lines are first."""

    path: str
    rows: list[int]
    first: str
    # The file they are first in, and how many lines of code further on they are here.
    shift: tuple[str, int]


def blocks(files: list[File]) -> Iterator[tuple[Block, tuple[str, ...]]]:
    """Every place where a block could be, with its text."""
    for file in files:
        rows = [number for number, line in enumerate(file.lines, 1) if line]
        for at in range(len(rows) - BLOCK + 1):
            block = Block(file.path, at, rows[at : at + BLOCK])
            yield block, tuple(file.lines[row - 1] for row in block.rows)


def copies(files: list[File]) -> list[Copy]:
    """All blocks that were there before, each as long as it goes on."""
    seen: dict[tuple[str, ...], Block] = {}
    found: list[Copy] = []
    for block, text in blocks(files):
        first = seen.setdefault(text, block)
        if first.path == block.path and block.at < first.at + BLOCK:
            continue
        shift = (first.path, block.at - first.at)
        last = found[-1] if found else None
        if last and (last.path, last.shift, last.rows[-1]) == (block.path, shift, block.rows[-2]):
            last.rows.append(block.rows[-1])
        else:
            found.append(Copy(block.path, block.rows, f"{first.path}:{first.rows[0]}", shift))
    return found


class Weight(NamedTuple):
    """Some lines of code, the number the model looks at for them, and where they are."""

    lines: int
    number: int
    path: str
    unit: Unit | None = None

    @property
    def name(self) -> str:
        """Where the lines are, wherever that is in its file now."""
        return f"{self.path} {self.unit.name}" if self.unit else self.path

    @property
    def place(self) -> str:
        """Where the lines are, as an editor finds it."""
        return f"{self.path}:{self.unit.first} {self.unit.name}" if self.unit else self.path


@dataclass
class Measured:
    """What the model asks of one language."""

    files: list[File]
    copies: list[Copy]
    # For each property of the model all lines it is a share of.
    weights: dict[str, list[Weight]]
    # For each file the others that use something of it.
    users: dict[str, set[str]] = field(default_factory=dict)

    def over(self, limit: Limit) -> list[Weight]:
        """Those that have too much of what the limit is for."""
        return [weight for weight in self.weights[limit.of] if weight.number > limit.over]

    def share(self, limit: Limit) -> tuple[int, int]:
        """How many lines are in those, and of how many."""
        over = sum(weight.lines for weight in self.over(limit))
        return over, sum(weight.lines for weight in self.weights[limit.of])

    def missed(self, limit: Limit) -> bool:
        """Whether more lines are over the limit than the model allows."""
        return percent(self.share(limit)) > limit.share


def percent(share: tuple[int, int]) -> float:
    """A share of lines in percent."""
    return 100 * share[0] / share[1] if share[1] else 0.0


def weigh(file: File, users: int, twice: int) -> Iterator[tuple[str, Weight]]:
    """The lines of `file` for each property of the model, with their number for it."""
    size = sum(map(bool, file.lines))
    yield COPIED, Weight(twice, twice, file.path)
    yield COPIED, Weight(size - twice, 0, file.path)
    yield USERS, Weight(size, users, file.path)
    for unit in file.units:
        yield SIZE, Weight(unit.lines, unit.lines, file.path, unit)
        yield COMPLEXITY, Weight(unit.lines, unit.complexity, file.path, unit)
        yield PARAMETERS, Weight(unit.lines, unit.parameters, file.path, unit)


def is_code(file: File, tests: set[Name]) -> bool:
    """Whether `file` is neither there for tests nor written by a program."""
    path = Path(file.path)
    if path.suffix == ".rs" and "tests" in path.with_suffix("").parts:
        return False
    above = {file.module[:length] for length in range(1, len(file.module) + 1)}
    return path.suffix != ".pyi" and file.path not in GENERATED and not above & tests


def measure(files: list[File]) -> Measured:
    """Take all numbers of the model from the files of one language."""
    tests = {module for file in files for module in file.tests}
    code = [file for file in files if is_code(file, tests)]
    users = Modules(files).users(code)
    found = copies(code)
    again: dict[str, set[int]] = defaultdict(set)
    for copy in found:
        again[copy.path].update(copy.rows)
    weights: dict[str, list[Weight]] = defaultdict(list)
    for file in code:
        for of, weight in weigh(file, len(users[file.path]), len(again[file.path])):
            weights[of].append(weight)
    return Measured(code, found, weights, users)


def module_of(path: Path, others: list[Path]) -> Name:
    """The full name of the module that the file `path` holds, which is one of `others`."""
    parts = path.with_suffix("").parts
    parts = (parts[1].replace("-", "_"), *parts[3:]) if parts[0] == "crates" else parts[1:]
    if parts[-1] == "main" and path.with_name("lib.rs") in others:
        # A program next to a library is a crate of its own.
        return (" ".join(parts),)
    return parts[:-1] if parts[-1] in ("lib", "main", "mod", "__init__") else parts


def on_disk(root: Path, language: type[File]) -> dict[Path, bytes]:
    """The files of one language in the tree `root`."""
    found = [path for folder in root.glob(language.folder) for path in folder.rglob("*")]
    texts = {path.relative_to(root): path for path in found}
    return {path: texts[path].read_bytes() for path in texts if language.owns(path)}


def committed(root: Path, commit: str, language: type[File]) -> dict[Path, bytes]:
    """The same files as they were in `commit`."""
    repository = pygit2.Repository(str(root))
    index = pygit2.Index()
    index.read_tree(repository.revparse_single(commit).peel(pygit2.Tree))
    entries = {Path(entry.path): entry.id for entry in index}
    blobs = {path: repository[entries[path]] for path in entries if language.owns(path)}
    return {path: blob.peel(pygit2.Blob).data for path, blob in blobs.items()}


@cache
def file_of(language: type[File], path: Path, module: Name, text: bytes) -> File:
    """A file that has been read. One that is the same in two trees is read once."""
    file = language(path.as_posix(), module, bytearray(text))
    file.read()
    return file


def files_of(texts: dict[Path, bytes], language: type[File]) -> list[File]:
    """The files of one language, in the order of their names."""
    paths = sorted(texts)
    return [file_of(language, path, module_of(path, paths), texts[path]) for path in paths]


def costs(measured: Measured, properties: tuple[str, ...]) -> list[str]:
    """What is over a missed limit, with the part it takes of all that the limits allow."""
    parts: dict[str, float] = defaultdict(float)
    numbers: dict[str, dict[str, int]] = defaultdict(dict)
    for limit in filter(measured.missed, MODEL):
        allowed = limit.share * measured.share(limit)[1] / 100
        for weight in measured.over(limit) if limit.of in properties else ():
            parts[weight.place] += weight.lines / allowed
            numbers[weight.place][limit.of] = weight.number
    return [
        f"{100 * part:7.1f} %  {place}: "
        + ", ".join(f"{of} {number}" for of, number in numbers[place].items())
        for place, part in sorted(parts.items(), key=lambda item: -item[1])
    ]


def worst(name: str, measured: Measured, count: int) -> Iterator[str]:
    """The functions, files and copies to repair first, `count` of each."""
    yield f"\n{name}: functions, with the part they take of what the missed limits allow"
    yield from costs(measured, (SIZE, COMPLEXITY, PARAMETERS))[:count]
    yield f"\n{name}: files, with the part they take of what the missed limits allow"
    yield from costs(measured, (COPIED, USERS))[:count]
    yield f"\n{name}: the longest blocks that are there again"
    for copy in sorted(measured.copies, key=lambda copy: -len(copy.rows))[:count]:
        place = f"{copy.path}:{copy.rows[0]}-{copy.rows[-1]}"
        yield f"{len(copy.rows):5} lines  {place} as from {copy.first}"


@dataclass
class Change:
    """One language as it was and as it is."""

    language: type[File]
    before: Measured
    after: Measured

    def matters(self, limit: Limit) -> bool:
        """Whether the score asks that a number gets no worse."""
        return self.language is Python or self.after.missed(limit)

    def shares(self, limit: Limit) -> tuple[float, float]:
        """What a number was and what it is, in percent and as it is printed."""
        was, now = (percent(one.share(limit)) for one in (self.before, self.after))
        return round(was, 2), round(now, 2)

    def is_worse(self, limit: Limit) -> bool:
        """Whether a number that matters is worse. It is not where only the rest got less."""
        was, now = self.shares(limit)
        more = self.after.share(limit)[0] > self.before.share(limit)[0]
        return self.matters(limit) and more and now > was

    def told(self) -> Iterator[str]:
        """Every number that matters and is another one now, with what makes it worse."""
        for limit in filter(self.matters, MODEL):
            was, now = self.shares(limit)
            if was != now:
                yield (
                    f"{self.language.__name__}: {limit.title}: {was:.2f} % -> {now:.2f} %, "
                    f"at most {limit.share} %{', WORSE' if self.is_worse(limit) else ''}"
                )
            if self.is_worse(limit):
                yield from self.grown(limit)

    def grown(self, limit: Limit) -> Iterator[str]:
        """What has more lines over a limit than it had, and which files use it now."""
        lines = Counter[str]()
        numbers = {weight.name: weight.number for weight in self.after.over(limit)}
        for sign, measured in ((1, self.after), (-1, self.before)):
            for weight in measured.over(limit):
                lines[weight.name] += sign * weight.lines
        for name in [name for name, more in lines.most_common() if more > 0]:
            users = self.after.users.get(name, set()) - self.before.users.get(name, set())
            by = f", now also by {', '.join(sorted(users))}" if limit.of == USERS and users else ""
            yield f"{lines[name]:+8,}  {name}: {numbers[name]}{by}"


def changes(root: Path, commit: str) -> Iterator[Change]:
    """Each language that is another one in the tree `root` than in `commit`."""
    for language in (Rust, Python):
        before, after = committed(root, commit, language), on_disk(root, language)
        if before != after:
            yield Change(language, *(measure(files_of(one, language)) for one in (before, after)))


def table(rust: Measured, python: Measured) -> Iterator[str]:
    """What was measured, beside the limits of the model."""
    for name, measured in (("Rust", rust), ("Python", python)):
        lines, inside = (
            sum(weight.lines for weight in measured.weights[of]) for of in (USERS, SIZE)
        )
        units = len(measured.weights[SIZE])
        yield (
            f"{name}: {len(measured.files)} files with {lines:,} lines of code, "
            f"{inside:,} of them in {units:,} units"
        )
    yield f"\n{'':<28}{'at most':>9}{'Rust':>10}{'too many':>10}{'Python':>10}"
    for limit in MODEL:
        over, total = rust.share(limit)
        extra = max(0, over - int(limit.share * total / 100))
        yield (
            f"{limit.title:<28}{limit.share:>7.1f} %"
            f"{percent((over, total)):>8.2f} %{f'{extra:,}' if extra else '-':>10}"
            f"{percent(python.share(limit)):>8.2f} %"
        )


def main(given: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--worst",
        metavar="N",
        type=int,
        default=0,
        help="also list the N functions, files and repeated blocks that cost most",
    )
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="the tree to measure, when it is not this one"
    )
    parser.add_argument(
        "--since",
        metavar="COMMIT",
        nargs="?",
        const="HEAD",
        help="only tell which numbers are worse than in this commit, the last one if none is named",
    )
    args = parser.parse_args(given)
    if args.since:
        found = list(changes(args.root, args.since))
        is_worse = any(change.is_worse(limit) for change in found for limit in MODEL)
        said = f"{'WORSE' if is_worse else 'NOT WORSE'} than at {args.since}"
        print("\n".join([*(line for change in found for line in change.told()), said]))
        return int(is_worse)
    rust, python = (
        measure(files_of(on_disk(args.root, language), language)) for language in (Rust, Python)
    )
    print("\n".join(table(rust, python)))
    if args.worst:
        for name, measured in (("Rust", rust), ("Python", python)):
            print("\n".join(worst(name, measured, args.worst)))
    missed = sum(map(rust.missed, MODEL))
    print(f"\nMAINTAINABILITY: {f'FAIL ({missed} of {len(MODEL)})' if missed else 'PASS'}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
