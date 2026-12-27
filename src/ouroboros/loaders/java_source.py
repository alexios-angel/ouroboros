"""Loads Java source: each method is a unit of code, and its bytes are its syntax tree.

`loaders/javac.py` has the tree of the file. The parts of it that run are found here: the
methods, and what the fields of a class start as, which a class file has in methods as well.
Those of the class itself are set in `<clinit>`, and those of an object in each constructor
that does not call another of its class first.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.bytecode import READERS, Instruction, Unit, load_units
from ouroboros.loaders.common import LoaderError
from ouroboros.loaders.javac import TREE, Node, tree_of
from ouroboros.loaders.javaclass import SYNCHRONIZED

CLASSES = frozenset({"CLASS", "INTERFACE", "ENUM", "RECORD", "ANNOTATION_TYPE"})


def inside(tree: Any) -> Iterator[Node]:
    """Every node of a tree, in order."""
    left = [tree]
    while left:
        held = left.pop()
        if isinstance(held, dict):
            yield held
            held = [*held.values()]
        if isinstance(held, list):
            left += reversed(held)


def classes(tree: Node) -> Iterator[Node]:
    """Every class of a file, those within another among them, but none within a method."""
    for held in tree.get("typeDecls", tree.get("members", ())):
        if held["kind"] in CLASSES:
            yield held
            yield from classes(held)


def started(fields: list[Node]) -> list[Node]:
    """The statements that give fields what they start as, and the blocks between them."""
    made = []
    for one in fields:
        if one["kind"] == "BLOCK":
            made.append(one)
            continue
        place = {key: one[key] for key in ("typed", "is", "static", "owner", "name") if key in one}
        given = {
            "kind": "ASSIGNMENT",
            "typed": one["typed"],
            "variable": {"kind": "IDENTIFIER"} | place,
            "expression": one["initializer"],
        }
        made.append({"kind": "EXPRESSION_STATEMENT", "expression": given})
    return made


def calls_first(method: Node) -> str:
    """Which constructor another begins with a call of: `this`, `super`, or none by name."""
    statements = method["body"]["statements"]
    call = statements[0].get("expression", {}) if statements else {}
    name = call.get("methodSelect", {}).get("name", "")
    return name if name in ("this", "super") else ""


def completed(method: Node, held: Node, fields: list[Node]) -> Node:
    """A constructor with all that it does: what the `fields` of its class start as, after the
    one it calls first, and in a record whose source leaves that out, a field for each
    parameter."""
    first, statements = calls_first(method), list(method["body"]["statements"])
    if first == "this":
        return method
    if first and held["kind"] in ("ENUM", "RECORD"):
        del statements[0]  # The compiler calls it, and does not let source do so.
        first = ""
    after = 1 if first else 0
    statements[after:after] = started(fields)
    sets = any(node["kind"] == "ASSIGNMENT" for node in inside(method["body"]))
    if held["kind"] == "RECORD" and not sets:
        parts = {one["name"]: one for one in held["members"] if one["kind"] == "VARIABLE"}
        given = [one | {"kind": "IDENTIFIER"} for one in method["parameters"]]
        statements += started([parts[one["name"]] | {"initializer": one} for one in given])
    return method | {"body": method["body"] | {"statements": statements}}


def methods(held: Node) -> Iterator[Node]:
    """What runs of one class: its methods, with what its fields start as in them."""
    fields: dict[bool, list[Node]] = {True: [], False: []}
    for one in held["members"]:
        own = "static" in one or "isStatic" in one
        # A constant of the class is known without anything running.
        if one["kind"] == "BLOCK" or ("initializer" in one and not (own and "constant" in one)):
            fields[own].append(one)
    for one in held["members"]:
        if one["kind"] == "METHOD" and "body" in one:
            yield completed(one, held, fields[False]) if one["name"] == "<init>" else one
    if fields[True]:
        body = {"kind": "BLOCK", "statements": started(fields[True])}
        named = {"name": "<clinit>", "key": f"{held['binary']}.<clinit>:()V", "generic": ""}
        yield (
            {"kind": "METHOD", "static": "yes", "gives": "void", "parameters": []}
            | named
            | {"body": body}
        )


def told(tree: Node, size: int) -> Iterator[Instruction]:
    """What the listing has for a method: a line for each call and each text, in order, and
    one for the rest. The tree is longer than there are such lines."""
    at = 0
    for node in inside(tree):
        if node["kind"] in ("METHOD_INVOCATION", "NEW_CLASS") and "key" in node:
            yield Instruction(at, 1, f"call {node['key']}", "c", calls=node["key"])
            at += 1
        elif node["kind"] == "STRING_LITERAL":
            text = node.get("value", "")
            yield Instruction(at, 1, f"text {json.dumps(text)}", string=text)
            at += 1
    yield Instruction(at, size - at, "return", "r", fallthrough=False)


def unit(tree: Node) -> Unit:
    """A method as a unit of code."""
    code = json.dumps(tree, separators=(",", ":")).encode()
    owner, _, rest = tree["key"].rpartition(".")
    shown = f"{owner.rpartition('/')[2]}.{rest.partition(':')[0]}"
    held = (SYNCHRONIZED,) if "synchronized" in tree.get("modifiers", {}).get("flags", ()) else ()
    words = [word for word in ("static", "varargs") if word in tree]
    signature = " ".join(filter(None, [*words, tree["generic"], tree["key"]]))
    return Unit(tree["key"], shown, code, tuple(told(tree, len(code))), held, signature)


def units(buf: BinaryBuffer) -> Iterator[Unit]:
    """Every method with code of each class in the file, in the order they stand in."""
    if buf.path.suffix == ".java":
        tree = tree_of(buf.path)
    else:
        tree = json.loads(bytes(buf.read(0, len(buf))))
    for held in classes(tree):
        yield from map(unit, methods(held))


READERS["java"] = units


@register_loader
class JavaSource:
    """Java source, or the tree of it that `loaders/javac.py` printed. Nothing in it is run."""

    name = "java"

    def sniff(self, buf: BinaryBuffer) -> int:
        if bytes(buf.read(0, min(len(buf), len(TREE)))) == TREE:
            return 90
        return 80 if buf.path.suffix == ".java" else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        try:
            load_units(program, "java", "java", buf)
        except (KeyError, RecursionError, json.JSONDecodeError) as error:
            raise LoaderError(f"not a tree of Java source that can be read: {error!r}") from error
