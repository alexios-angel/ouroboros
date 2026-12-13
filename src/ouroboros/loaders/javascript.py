"""JavaScript source: read into a syntax tree, never run.

The tree is the ESTree shape. A program is stored as its text; the front end
parses it again when it is asked for, so nothing but the text is kept. The
edition a file needs is worked out from the constructs it uses and recorded
as what made it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.languages import LANGUAGES
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders import js_acorn
from ouroboros.loaders.bytecode import BASE, CONCURRENCY, PATCH
from ouroboros.loaders.common import LoaderError, made_by

Tree = dict[str, Any]

# Oldest first.
EDITIONS = LANGUAGES["javascript"].versions

# Kinds of node that an edition brought in whatever they hold.
KINDS = {
    "ArrowFunctionExpression": ("es2015", "an arrow function"),
    "ClassDeclaration": ("es2015", "a class"),
    "ClassExpression": ("es2015", "a class"),
    "TemplateLiteral": ("es2015", "a template literal"),
    "TaggedTemplateExpression": ("es2015", "a tagged template"),
    "ForOfStatement": ("es2015", "for-of"),
    "SpreadElement": ("es2015", "spread"),
    "RestElement": ("es2015", "a rest parameter"),
    "AssignmentPattern": ("es2015", "a default value"),
    "ObjectPattern": ("es2015", "destructuring"),
    "ArrayPattern": ("es2015", "destructuring"),
    "YieldExpression": ("es2015", "a generator"),
    "ImportDeclaration": ("es2015", "a module import"),
    "ExportNamedDeclaration": ("es2015", "a module export"),
    "ExportDefaultDeclaration": ("es2015", "a module export"),
    "ExportAllDeclaration": ("es2015", "a module export"),
    "MetaProperty": ("es2015", "new.target"),
    "Super": ("es2015", "super"),
    "AwaitExpression": ("es2017", "await"),
    "ChainExpression": ("es2020", "optional chaining"),
    "ImportExpression": ("es2020", "a dynamic import"),
    "Import": ("es2020", "a dynamic import"),
    "PropertyDefinition": ("es2022", "a class field"),
    "PrivateIdentifier": ("es2022", "a private name"),
    "StaticBlock": ("es2022", "a class static block"),
}
LOGICAL_ASSIGNMENT = ("&&=", "||=", "??=")


def nodes(tree: object, parent: Tree | None = None) -> Iterator[tuple[Tree, Tree | None]]:
    """Every node of a tree with the node that holds it, outermost first."""
    if isinstance(tree, list):
        for item in tree:
            yield from nodes(item, parent)
    elif isinstance(tree, dict):
        if "type" in tree:
            yield tree, parent
            parent = tree
        for child in tree.values():
            yield from nodes(child, parent)


def constructs(tree: Tree) -> Iterator[tuple[str, str]]:
    """For each construct in `tree` newer than ES5: the edition that brought it in, and its name."""
    for node, parent in nodes(tree):
        kind = node["type"]
        holder = parent["type"] if parent else ""
        operator = node.get("operator")
        if kind in ("SpreadElement", "RestElement") and holder in (
            "ObjectExpression",
            "ObjectPattern",
        ):
            yield "es2018", "object spread"
        elif kind in KINDS:
            yield KINDS[kind]
        elif kind == "VariableDeclaration" and node["kind"] != "var":
            yield "es2015", f"a {node['kind']} declaration"
        elif kind == "Property" and (node.get("shorthand") or node.get("method")):
            yield "es2015", "a shorthand property"
        elif kind == "Property" and node.get("computed"):
            yield "es2015", "a computed property name"
        elif operator in ("**", "**="):
            yield "es2016", "the ** operator"
        elif operator == "??":
            yield "es2020", "the ?? operator"
        elif operator in LOGICAL_ASSIGNMENT:
            yield "es2021", "a logical assignment"
        elif kind == "CatchClause" and node.get("param") is None:
            yield "es2019", "a catch without a name"
        elif kind == "Literal" and node.get("bigint") is not None:
            yield "es2020", "a big integer"
        if kind.startswith("Function") and node.get("generator"):
            yield "es2015", "a generator"
        if node.get("async") and kind != "ForOfStatement":
            yield "es2017", "an async function"
        if kind == "ForOfStatement" and node.get("await"):
            yield "es2018", "for-await"


def edition(tree: Tree) -> str:
    """The oldest edition that has every construct `tree` uses."""
    return max((found for found, _ in constructs(tree)), key=EDITIONS.index, default="es5")


def _plain(node: Any) -> Any:
    """A parser's tree as plain data: no positions, and no host objects as values."""
    if isinstance(node, list):
        return [_plain(item) for item in node]
    if not isinstance(node, dict):
        return node
    return {
        # A regular expression's value is an object of the parser's host; its text is in `regex`.
        field: None if field == "value" and "regex" in node else _plain(child)
        for field, child in node.items()
        if field not in ("start", "end", "range", "loc")
    }


def parse(text: str) -> Tree:
    """The tree of a program, read as a script or, failing that, as a module.

    The built-in parser reads up to ES2017 and is tried first, so that a file
    it reads gives the same tree whether or not the other parser is installed.
    """
    # Imported when first needed: its character tables take about 100 MiB,
    # which a run on machine code should not pay for.
    import esprima

    first = None
    for read in (esprima.parseScript, esprima.parseModule):
        try:
            return _plain(read(text).toDict())
        except esprima.Error as error:
            first = first or error
    if not js_acorn.available():
        raise LoaderError(
            f"not JavaScript the built-in parser reads (it reads up to ES2017): {first}; "
            "the `js` extra (pip install 'ouroboros[js]') reads newer syntax"
        )
    for kind in ("script", "module"):
        try:
            return _plain(js_acorn.parse(text, kind))
        except ValueError as error:
            last = error
    raise LoaderError(f"not JavaScript: {last}")


# What a program says about running side by side: the names it calls or constructs.
TIMERS = ("setTimeout", "setInterval", "setImmediate", "requestAnimationFrame", "queueMicrotask")
MADE = {
    "Worker": "starts a worker, which shares nothing but messages",
    "SharedWorker": "starts a worker, which shares nothing but messages",
    "Promise": "makes a promise, settled in a later turn of the event loop",
}
MODULES = {
    "child_process": "can start other programs (child_process)",
    "worker_threads": "can start worker threads (worker_threads)",
    "cluster": "can start copies of itself as processes (cluster)",
}


def concurrency(tree: Tree) -> list[str]:
    """What `tree` does with turns of the event loop, workers and other programs."""
    told = set()
    for node, _ in nodes(tree):
        kind = node["type"]
        callee = node.get("callee") or {}
        name = callee.get("name") if callee.get("type") == "Identifier" else None
        if kind == "CallExpression" and name in TIMERS:
            told.add(f"schedules work for a later turn of the event loop ({name})")
        elif kind == "NewExpression" and name in MADE:
            told.add(MADE[name])
        elif kind == "AwaitExpression" or (node.get("async") and kind != "ForOfStatement"):
            told.add("has async functions, which give control back at each await")
        elif kind == "Literal" and node.get("value") in MODULES:
            told.add(MODULES[node["value"]])
    return sorted(told)


@register_loader
class JavaScriptLoader:
    """JavaScript source. Nothing in it is run."""

    name = "js"

    def sniff(self, buf: BinaryBuffer) -> int:
        return 80 if buf.path.suffix in (".js", ".mjs", ".cjs") else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        source = bytes(buf.read(0, len(buf)))
        try:
            tree = parse(source.decode("utf-8"))
        except UnicodeDecodeError as error:
            raise LoaderError(f"not UTF-8 text: {error}") from None
        for at in range(0, len(source), PATCH):
            program.add_patch(BASE + at, source[at : at + PATCH])
        size = max(len(source), 1)
        program.add_segment("source", BASE, size, 0, 0)
        # ponytail: the whole program is one unit; a unit a function when a
        # file is big enough for incremental work to matter.
        name = "program"
        program.add_entry(BASE, name)
        program.add_symbol(BASE, name, "function", size)
        program.add_function(BASE, name)
        program.execute("INSERT OR IGNORE INTO blocks VALUES (?, ?, ?)", (BASE, BASE + size, BASE))
        for what in concurrency(tree):
            program.add_finding(BASE, CONCURRENCY, what, BASE)
        program.set_meta("format", "js")
        program.set_meta("frontend", "javascript")
        program.set_meta("language", "javascript")
        program.set_meta("os", "none")
        program.set_meta("pointer_size", 8)
        program.set_meta("base", BASE)
        program.set_meta("entry", BASE)
        kind = "module" if tree.get("sourceType") == "module" else "script"
        made_by(program, f"JavaScript source ({kind}), {edition(tree).replace('es', 'ES')} syntax")
