#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.13.*"
# dependencies = [
#     "gitlint-core>=0.19,<0.20",
#     "spacy>=3.8,<3.9",
#     "en-core-web-sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl",
#     "pygit2>=1.21,<2",
#     "libcst>=1.8,<2",
# ]
# ///
"""Python code in the style of the Linux kernel: check what a change adds, or whole files.

    code_style.py check [<path>...]   every problem in these files (default: every Python
                                      file git tracks), as checkpatch.pl -f finds them
    code_style.py check --staged      the problems the staged change brings, as the
                                      pre-commit hook finds them
        --summary                     a count of each type of problem, not the problems
        --ignore TYPE[,TYPE...]       leave these types of problem out

The style is what carries over to Python of the kernel's Documentation/process/coding-style.rst:
short functions, with few local variables and few levels of indentation; one assignment to
a line; names in lower case, without the terms the kernel retired; and prose, in comments,
docstrings and strings, that is written out plainly and does not point into the notes git
does not track. Each problem is printed with its type, as checkpatch.pl prints them.

A change is held to the style where it adds to the code: the comments, docstrings and strings
it writes, the names it defines, the assignments it makes, and the functions it adds or makes
longer, deeper or fuller than they were. What was there before is left as it was, as the
kernel's own check of a patch leaves it.

What is data is in code_style.toml beside this file; what a pointer into the notes looks
like, and what is code in a sentence, comes from kernel_style.toml, which the checks of
commit messages read. libcst reads the code, kernel_style.py's model of English reads the
prose, and pygit2 reads the change, so no git process is started.
"""

from __future__ import annotations

import argparse
import fnmatch
import functools
import itertools
import os
import re
import sys
import tomllib
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import kernel_style as ks
import libcst as cst
import pygit2
from libcst.metadata import Assignment, MetadataWrapper, PositionProvider, Scope, ScopeProvider
from pygit2.enums import DeltaStatus
from spacy.matcher import Matcher
from spacy.tokens import Doc

STYLE = tomllib.loads(Path(__file__).with_suffix(".toml").read_text())
LIMITS = STYLE["limits"]
# A name in mixed case: a word in lower case with a capital inside it (getCurrentProgram),
# not a class's CapWords, a constant's capitals, or snake_case with a class's name in it
# (visit_FunctionDef).
MIXED_CASE = re.compile(r"_*[a-z][a-z0-9]*[A-Z]\w*")
# The type and the message of a function past each of code_style.toml's limits.
MEASURES = {
    "lines": (
        "LONG_FUNCTION",
        "{name} runs {value} lines, more than {limit}; split it into functions that each do "
        "one thing",
    ),
    "levels": (
        "DEEP_INDENTATION",
        "{name} is indented {value} levels deep, more than {limit}; take the inner levels out "
        "into functions",
    ),
    "locals": (
        "MANY_LOCALS",
        "{name} has {value} local variables, more than {limit}; split it",
    ),
}


@dataclass(frozen=True, order=True)
class Problem:
    """One place the code is out of the style, with the type of problem it is."""

    path: str
    line: int
    type: str
    message: str
    text: str = ""

    def __str__(self) -> str:
        found = f': "{self.text}"' if self.text else ""
        return f"{self.path}:{self.line}: {self.type}: {self.message}{found}"


@dataclass(frozen=True)
class Prose:
    """Prose in the code: a comment, a docstring, another string, or a name read as its
    words. `line` is the line its text begins on."""

    kind: str
    line: int
    text: str


@dataclass(frozen=True)
class Function:
    """A function's measures; its name has the classes and functions around it in front."""

    name: str
    line: int
    lines: int
    levels: int
    locals: int


@dataclass
class Module:
    """What a module holds that the style speaks of, each with the line it is on."""

    prose: list[Prose] = field(default_factory=list)
    functions: list[Function] = field(default_factory=list)
    chained: list[int] = field(default_factory=list)
    names: list[tuple[str, int]] = field(default_factory=list)


# Reading the code


def strings_in(node: cst.BaseExpression) -> Iterator[cst.SimpleString]:
    """The plain strings a string, or an implicit concatenation of strings, is made of."""
    if isinstance(node, cst.SimpleString):
        yield node
    elif isinstance(node, cst.ConcatenatedString):
        yield from strings_in(node.left)
        yield from strings_in(node.right)


def count_locals(scope: Scope | None) -> int:
    """How many names a function's scope binds, but for its parameters."""
    if scope is None:
        return 0
    bound = (each for each in scope.assignments if isinstance(each, Assignment))
    return len({each.name for each in bound if not isinstance(each.node, cst.Param)})


class Levels(cst.CSTVisitor):
    """How deep a function's code is indented: its body is the first level and each block in
    it one more. A function or class inside it is measured on its own."""

    def __init__(self) -> None:
        self.depth = 0
        self.deepest = 0

    def visit_IndentedBlock(self, node: cst.IndentedBlock) -> None:
        self.depth += 1
        self.deepest = max(self.deepest, self.depth)

    def leave_IndentedBlock(self, original_node: cst.IndentedBlock) -> None:
        self.depth -= 1

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        return False

    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        return False


class Reader(cst.CSTVisitor):
    """What a module holds that the style speaks of (`Module`), as libcst reads it."""

    METADATA_DEPENDENCIES = (PositionProvider, ScopeProvider)

    def __init__(self) -> None:
        super().__init__()
        self.found = Module()
        # The strings that are statements of their own, by their id: docstrings.
        self.docstrings: set[int] = set()
        # The names of the classes and functions the reader is in.
        self.around: list[str] = []

    def line(self, node: cst.CSTNode) -> int:
        return self.get_metadata(PositionProvider, node).start.line

    def visit_Comment(self, node: cst.Comment) -> None:
        self.found.prose.append(Prose("comment", self.line(node), node.value[1:]))

    def visit_Expr(self, node: cst.Expr) -> None:
        self.docstrings.update(id(part) for part in strings_in(node.value))

    def visit_SimpleString(self, node: cst.SimpleString) -> None:
        if "b" not in node.prefix.lower():
            kind = "docstring" if id(node) in self.docstrings else "string"
            self.found.prose.append(Prose(kind, self.line(node), node.raw_value))

    def visit_FormattedStringText(self, node: cst.FormattedStringText) -> None:
        self.found.prose.append(Prose("string", self.line(node), node.value))

    def visit_Assign(self, node: cst.Assign) -> None:
        if len(node.targets) > 1:
            self.found.chained.append(self.line(node))

    def visit_AssignTarget(self, node: cst.AssignTarget) -> None:
        self.attribute(node.target)

    def visit_AnnAssign(self, node: cst.AnnAssign) -> None:
        self.attribute(node.target)

    def attribute(self, target: cst.BaseExpression) -> None:
        """Note the name of an attribute the code defines: `self.name = ...`."""
        if isinstance(target, cst.Attribute):
            self.found.names.append((target.attr.value, self.line(target.attr)))

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        self.around.append(node.name.value)

    def leave_ClassDef(self, original_node: cst.ClassDef) -> None:
        self.around.pop()

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self.around.append(node.name.value)
        self.found.functions.append(self.measure(node))

    def leave_FunctionDef(self, original_node: cst.FunctionDef) -> None:
        self.around.pop()

    def measure(self, node: cst.FunctionDef) -> Function:
        levels = Levels()
        node.body.visit(levels)
        first = self.line(node.name)
        last = self.get_metadata(PositionProvider, node).end.line
        scope = self.get_metadata(ScopeProvider, node.body)
        name = ".".join(self.around)
        return Function(name, first, last - first + 1, levels.deepest, count_locals(scope))


def definitions(wrapper: MetadataWrapper) -> Iterator[tuple[str, cst.CSTNode]]:
    """The names a module binds, in every scope, with the node that binds each; not those it
    imports, which are written as their own module writes them."""
    scopes = {scope for scope in wrapper.resolve(ScopeProvider).values() if scope is not None}
    bound = (each for scope in scopes for each in scope.assignments)
    for each in bound:
        if isinstance(each, Assignment) and not isinstance(each.node, cst.Import | cst.ImportFrom):
            yield each.name, each.node


def read(source: bytes) -> Module:
    """What a module's source holds that the style speaks of."""
    wrapper = MetadataWrapper(cst.parse_module(source), unsafe_skip_copy=True)
    reader = Reader()
    wrapper.visit(reader)
    positions = wrapper.resolve(PositionProvider)
    for name, node in definitions(wrapper):
        # A function's or class's name, not its first decorator, is where it is defined.
        named = getattr(node, "name", None)
        at = named if isinstance(named, cst.Name) else node
        reader.found.names.append((name, positions[at].start.line))
    return reader.found


# Prose


def words(name: str) -> str:
    """A name read as its words: deny_list and denyList are "deny list"."""
    return " ".join(re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)).lower()


@functools.cache
def prose_rules() -> dict[str, dict[str, Any]]:
    """The rules for prose by their type: code_style.toml's, and the pointers into the notes
    that kernel_style.toml says code may not make either."""
    rules = {rule["type"]: rule for rule in STYLE["prose"]}
    rules["NOTES_REFERENCE"] = {
        "type": "NOTES_REFERENCE",
        "in": ["comment", "docstring", "string"],
        "reason": ks.REFERENCES["reason"],
        "patterns": ks.REFERENCES["patterns"],
    }
    return rules


@functools.cache
def matcher() -> Matcher:
    """One Matcher for every rule for prose, each match labelled with its rule's type."""
    found = Matcher(ks.english().vocab)
    for rule in prose_rules().values():
        found.add(rule["type"], rule["patterns"])
    return found


def problems_of_prose(path: str, piece: Prose, doc: Doc) -> Iterator[Problem]:
    rules = prose_rules()
    for type_id, start, end in matcher()(doc):
        rule = rules[doc.vocab.strings[type_id]]
        if piece.kind in rule["in"]:
            span = doc[start:end]
            line = piece.line + piece.text[: span.start_char].count("\n")
            yield Problem(path, line, rule["type"], rule["reason"], span.text)


def prose_problems(path: str, module: Module) -> Iterator[Problem]:
    """What the module's prose, and its names read as words, may not say. Each text is read
    once, however often it appears, and the model's parser is left out: no rule asks how the
    words of a sentence hang together."""
    names = [Prose("name", line, words(name)) for name, line in module.names]
    pieces = [piece for piece in module.prose + names if piece.text.strip()]
    texts = list(dict.fromkeys(piece.text for piece in pieces))
    nlp = ks.english()
    with nlp.select_pipes(disable=["parser"]):
        docs = dict(zip(texts, nlp.pipe(texts), strict=True))
    for piece in pieces:
        yield from problems_of_prose(path, piece, docs[piece.text])


# The code's own rules


def line_problems(path: str, module: Module) -> Iterator[Problem]:
    """Assignments chained on one line, and names in mixed case."""
    for line in module.chained:
        # "Don't put multiple assignments on a single line either."
        yield Problem(
            path, line, "MULTIPLE_ASSIGNMENTS", "Put each assignment on a line of its own"
        )
    for name, line in module.names:
        if MIXED_CASE.fullmatch(name):
            reason = "Name it in lower case, with underscores between its words"
            yield Problem(path, line, "MIXED_CASE", reason, name)


def grew(function: Function, before: Function | None, measure: str) -> bool:
    """Whether a function a change leaves is past a limit and was not as far past it before
    (None when the change adds it)."""
    value = getattr(function, measure)
    past = value > LIMITS[measure]
    return past and (before is None or value > getattr(before, measure))


def function_problems(
    path: str, functions: Iterable[Function], was: dict[str, Function] | None
) -> Iterator[Problem]:
    """Each function past one of code_style.toml's limits: every one when `was` is None; else
    one the change adds, or takes further past a limit than it was."""
    for function, measure in itertools.product(functions, MEASURES):
        if grew(function, None if was is None else was.get(function.name), measure):
            kind, message = MEASURES[measure]
            value = getattr(function, measure)
            text = message.format(name=function.name, value=value, limit=LIMITS[measure])
            yield Problem(path, function.line, kind, text)


def exempt(problem: Problem) -> bool:
    globs = STYLE["exempt"].get(problem.type, ())
    return any(fnmatch.fnmatch(problem.path, glob) for glob in globs)


def measures_of(source: bytes | None) -> dict[str, Function]:
    """The functions of a file as it was, by their names; none when it was not there or
    cannot be read."""
    try:
        functions = [] if source is None else read(source).functions
    except cst.ParserSyntaxError:
        functions = []
    return {function.name: function for function in functions}


def problems_in(
    path: str, source: bytes, before: bytes | None = None, added: set[int] | None = None
) -> set[Problem]:
    """The problems of one Python file: all of them; or, given the lines a change `added` to
    it and what it was `before` the change (None when the change adds it), those the change
    brings."""
    try:
        module = read(source)
    except cst.ParserSyntaxError as error:
        return {Problem(path, error.raw_line, "UNREADABLE", f"libcst cannot read it: {error}")}
    found = set(prose_problems(path, module)) | set(line_problems(path, module))
    if added is not None:
        found = {problem for problem in found if problem.line in added}
    was = None if added is None else measures_of(before)
    found |= set(function_problems(path, module.functions, was))
    return {problem for problem in found if not exempt(problem)}


# The repository


def skipped(path: str) -> bool:
    return any(fnmatch.fnmatch(path, glob) for glob in STYLE["paths"]["skip"])


def tracked(repo: pygit2.Repository) -> list[str]:
    """The Python files git tracks, but those code_style.toml says are not code to style."""
    return [
        entry.path for entry in repo.index if entry.path.endswith(".py") and not skipped(entry.path)
    ]


@dataclass(frozen=True)
class Change:
    """A Python file the staged change adds to: its text before the change (None when the
    change adds the file) and after it, and the lines the change adds."""

    path: str
    before: bytes | None
    after: bytes
    added: set[int]


def staged(repo: pygit2.Repository) -> Iterator[Change]:
    """Each Python file the staged change adds to, against the commit it is staged on. A file
    the change moves is compared with the file it was."""
    if repo.head_is_unborn:
        sys.exit("code_style.py: nothing is committed yet to compare the change with")
    diff = repo.index.diff_to_tree(repo.head.peel(pygit2.Tree))
    diff.find_similar()
    for patch in diff:
        delta = patch.delta
        path = delta.new_file.path
        if delta.status == DeltaStatus.DELETED or not path.endswith(".py") or skipped(path):
            continue
        added_file = delta.status == DeltaStatus.ADDED
        before = None if added_file else repo[delta.old_file.id].read_raw()
        lines = (line for hunk in patch.hunks for line in hunk.lines)
        added = {line.new_lineno for line in lines if line.origin == "+"}
        yield Change(path, before, repo[delta.new_file.id].read_raw(), added)


def found_in(repo: pygit2.Repository, staged_only: bool, paths: list[Path]) -> Iterator[Problem]:
    if staged_only:
        for change in staged(repo):
            yield from problems_in(change.path, change.after, change.before, change.added)
        return
    root = Path(repo.workdir)
    named = [os.path.relpath(path.resolve(), root) for path in paths] or tracked(repo)
    for path in named:
        yield from problems_in(path, (root / path).read_bytes())


def summary(found: list[Problem]) -> list[str]:
    counts = Counter(problem.type for problem in found)
    return [f"{count:6} {kind}" for kind, count in counts.most_common()] + [
        f"{len(found):6} in all"
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="check Python files, or what the staged change adds")
    check.add_argument("paths", nargs="*", type=Path, help="files to check (default: every one)")
    check.add_argument("--staged", action="store_true", help="check what the staged change adds")
    check.add_argument("--summary", action="store_true", help="count each type of problem")
    check.add_argument("--ignore", default="", help="types to leave out, separated by commas")
    args = parser.parse_args()
    if args.staged and args.paths:
        parser.error("--staged checks the staged change; give it no paths")
    ignored = set(args.ignore.split(","))
    repo = pygit2.Repository(Path.cwd())
    found = sorted(p for p in found_in(repo, args.staged, args.paths) if p.type not in ignored)
    if found:
        print("\n".join(summary(found) if args.summary else map(str, found)))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
