"""Loads C source: the program laid out in memory, with a function's tree for its code.

`loaders/clang.py` reads what clang says of the file. Here each function's tree is cut down
to what it says: a name becomes the address or the number of what it names, and what only
the text needed (places in the source, brackets, `sizeof`) is gone. The bytes at a
function's address are that tree, so they stay the same while it says the same.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from ouroboros.core import floating
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import LIBRARY, ProgramDB
from ouroboros.loaders.c_types import VOID, CTypeError, Function, Number, Types
from ouroboros.loaders.clang import (
    CODE,
    TREE,
    WRAPPERS,
    Node,
    Unit,
    Value,
    children,
    fill_places,
    place_of,
    text_of,
    tree_of,
)
from ouroboros.loaders.common import LoaderError

LANGUAGE = "x86:LE:64:default"
# What a trimmed node keeps of the one clang wrote.
KEPT = ("opcode", "castKind", "isPostfix")
# The kind of node a function has for its code that cannot be read.
UNREAD = "Unread"


@dataclass(slots=True)
class Trimmer:
    """Cuts down the tree of the function `name`."""

    unit: Unit
    name: str
    # The variables and the labels of the function, numbered as they are met.
    variables: dict[str, int] = field(default_factory=dict)
    labels: dict[str, int] = field(default_factory=dict)

    def function(self, node: Node) -> Node:
        """The whole function; what clang says of its parameters comes first."""
        taken = [one for one in children(node) if one["kind"] == "ParmVarDecl"]
        body = next(one for one in children(node) if one["kind"] == "CompoundStmt")
        return {
            "kind": node["kind"],
            "name": self.name,
            "type": text_of(node),
            "params": [self.variable(one) for one in taken],
            "inner": [self.trimmed(body)],
        }

    def variable(self, node: Node) -> Node:
        """A parameter or a local variable, with what it starts as."""
        made: Node = {
            "kind": node["kind"],
            "local": self.variables.setdefault(node["id"], len(self.variables)),
            "name": node.get("name", ""),
            "type": text_of(node),
        }
        if "init" in node:
            made["inner"] = [self.trimmed(children(node)[0])]
        return made

    def trimmed(self, node: Node) -> Node:
        """A statement or an expression. The parts of a `for` that are left out are empty."""
        kind = node.get("kind")
        if kind is None:
            return {}
        if kind in WRAPPERS or node.get("castKind") == "NoOp":
            return self.trimmed(children(node)[-1])
        special = _SPECIAL.get(kind)
        if special is not None:
            return special(self, node)
        made = {"kind": kind} | {key: node[key] for key in KEPT if key in node}
        if "type" in node:
            made["type"] = text_of(node)
        if held := children(node):
            made["inner"] = [self.trimmed(one) for one in held]
        return made

    def number(self, node: Node, value: Value) -> Node:
        kind = "FloatingLiteral" if isinstance(value, float | Fraction) else "IntegerLiteral"
        # JSON has no fractions, so one is written as the ten bytes it is kept in.
        said = hex(floating.encode(value, 10) or 0) if isinstance(value, Fraction) else value
        return {"kind": kind, "type": text_of(node), "value": said}

    def literal(self, node: Node) -> Node:
        return self.number(node, self.unit.constant(node))

    def string(self, node: Node) -> Node:
        return {"kind": node["kind"], "type": text_of(node), "at": self.unit.text(node)}

    def reference(self, node: Node) -> Node:
        """A name: a local variable's number, or the address of what the whole file knows."""
        meant = node["referencedDecl"]
        if meant["kind"] == "EnumConstantDecl":
            return self.literal(node)
        made = {"kind": node["kind"], "type": text_of(node)}
        if meant["id"] in self.variables:
            return made | {"local": self.variables[meant["id"]]}
        if meant["id"] not in self.unit.called:
            # Before C99 a call was enough to declare a function, and clang lists none for it.
            self.unit.function(meant)
        name = self.unit.called[meant["id"]]
        return made | {"at": self.unit.address_named(name), "name": name}

    def member(self, node: Node) -> Node:
        name = self.unit.called[node["referencedMemberDecl"]]
        return {
            "kind": node["kind"],
            "type": text_of(node),
            "isArrow": node["isArrow"],
            "name": name,
            "inner": [self.trimmed(children(node)[0])],
        }

    def compound_assignment(self, node: Node) -> Node:
        """`a op= b`, with the type the operation is done in."""
        return {
            "kind": node["kind"],
            "type": text_of(node),
            "opcode": node["opcode"],
            "done": text_of(node, "computeLHSType"),
            "inner": [self.trimmed(one) for one in children(node)],
        }

    def braces(self, node: Node) -> Node:
        """An initializer in braces; `name` is the member of a union it is for."""
        made = {"kind": node["kind"], "type": text_of(node)}
        if "field" in node:
            made["name"] = self.unit.called[node["field"]["id"]]
        inner = [self.trimmed(one) for one in children(node)]
        # Around one value of their own type, such as a text for an array, they say nothing.
        alone = inner and inner[0]["type"] == made["type"]
        return inner[0] if alone else made | {"inner": inner}

    def unnamed(self, node: Node) -> Node:
        """`(struct p){1, 2}`: a variable with no name, set each time it is come to."""
        number = self.variables.setdefault(node["id"], len(self.variables))
        held = self.trimmed(children(node)[0])
        return {"kind": node["kind"], "type": text_of(node), "local": number, "inner": [held]}

    def common(self, node: Node) -> Node:
        """`a ?: b`: the value of `a`, which is tested and then given."""
        return {"kind": node["kind"], "type": text_of(node)}

    def declarations(self, node: Node) -> Node:
        """The variables a statement declares. What belongs to the file goes there."""
        made = []
        for one in children(node):
            if one["kind"] != "VarDecl" or one.get("storageClass") in ("static", "extern"):
                self.unit.declare(one, self.name)
            else:
                made.append(self.variable(one))
        return {"kind": node["kind"], "inner": made}

    def case(self, node: Node) -> Node:
        """`case a:`, or `case a ... b:`, with the statement it stands before."""
        *values, body = children(node)
        first, *rest = (int(self.unit.constant(one)) for one in values)
        last = rest[0] if rest else first
        return {
            "kind": node["kind"],
            "first": first,
            "last": last,
            "inner": [self.trimmed(body)],
        }

    def label(self, node: Node) -> Node:
        """A label, or a jump to one."""
        known = node.get("declId") or node["targetLabelDeclId"]
        made: Node = {
            "kind": node["kind"],
            "label": self.labels.setdefault(known, len(self.labels)),
        }
        return made | {"inner": [self.trimmed(one) for one in children(node)]}


_SPECIAL = {
    "IntegerLiteral": Trimmer.literal,
    "CharacterLiteral": Trimmer.literal,
    "FloatingLiteral": Trimmer.literal,
    "UnaryExprOrTypeTraitExpr": Trimmer.literal,
    "StringLiteral": Trimmer.string,
    "DeclRefExpr": Trimmer.reference,
    "MemberExpr": Trimmer.member,
    "CompoundAssignOperator": Trimmer.compound_assignment,
    "InitListExpr": Trimmer.braces,
    "CompoundLiteralExpr": Trimmer.unnamed,
    "OpaqueValueExpr": Trimmer.common,
    "DeclStmt": Trimmer.declarations,
    "CaseStmt": Trimmer.case,
    "LabelStmt": Trimmer.label,
    "GotoStmt": Trimmer.label,
}


def walk(tree: Node) -> Iterator[tuple[Node, bool]]:
    """Every node of a trimmed tree, in order, and whether it names what a call calls."""
    left = [(tree, False)]
    while left:
        node, called = left.pop()
        yield node, called
        through = called and node.get("kind") == "ImplicitCastExpr"
        first = through or node.get("kind") == "CallExpr"
        inner = node.get("inner", ())
        left += reversed([(one, first and index == 0) for index, one in enumerate(inner)])


def signature_of(kind: Function, types: Types) -> dict[str, Any]:
    """What a function takes and gives as machine code calls it, as the project file keeps
    that."""
    kind = types.passed(kind)
    given = kind.returns
    said: dict[str, Any] = {
        "params": len(kind.params),
        "returns": given != VOID,
        "param_sizes": {str(i): types.width(one) for i, one in enumerate(kind.params)},
    }
    if reals := [i for i, one in enumerate(kind.params) if isinstance(one, Number) and one.real]:
        said["reals"] = reals
    if given != VOID:
        signed = isinstance(given, Number) and given.signed
        said |= {"return_size": types.width(given), "return_signed": signed}
        said |= {"returns_real": True} if isinstance(given, Number) and given.real else {}
    return said


def read_function(unit: Unit, name: str) -> Node:
    """The trimmed tree of a function. One that cannot be read says why in its place."""
    try:
        return Trimmer(unit, name).function(unit.functions[name])
    except CTypeError as error:
        why = str(error)
    except RecursionError:
        why = "it is nested too deeply to follow"
    return {"kind": UNREAD, "name": name, "why": why}


def read_functions(unit: Unit) -> dict[str, Node]:
    """The trees of the functions the file has code for, and of those of its headers' that it
    uses, in code or in what an object holds when the program starts."""
    # What clang found in a folder of the system's it writes with its whole path, and it does
    # so of the file itself where it was given that.
    work = [
        name
        for name, node in unit.functions.items()
        if not str(place_of(node).get("file", "")).startswith("/")
    ] or [*unit.functions]
    code: dict[str, Node] = {}
    while work:
        code |= {name: read_function(unit, name) for name in work}
        unit.fill_in()
        work = [name for name in unit.functions if name in unit.used and name not in code]
    return code


def fill(program: ProgramDB, unit: Unit, code: dict[str, Node]) -> None:
    """Write the program into its project file."""
    for held in unit.objects.values():
        if held.address:
            place = (held.name, held.address, held.size, 0, 0)
            # Zeros follow what is given.
            data = (held.data or b"").rstrip(b"\0") or None
            program.add_segment(*place, writable=held.writable, data=data)
            source = LIBRARY if held.outside else "loader"
            program.add_symbol(held.address, held.name, "object", held.size, source)
    for number, (data, address) in enumerate(unit.texts.items()):
        name = f"text_{number}"
        program.add_segment(name, address, len(data), 0, 0, data=data)
        program.add_symbol(address, name, "object", len(data))
        if data.find(b"\0") == len(data) - 1:
            program.add_string(address, len(data), data[:-1].decode("latin-1"))
    for name, tree in code.items():
        put_function(program, unit, name, tree)
    for name in sorted(unit.used & unit.outside.keys()):
        put_outside(program, unit, name)


def put_outside(program: ProgramDB, unit: Unit, name: str) -> None:
    """A function another file has: its name, and what it takes and gives."""
    address = unit.places[name]
    program.add_segment(name, address, 1, 0, 0, executable=True)
    program.add_symbol(address, name, "function", 1)
    program.add_function(address, name)
    kind = unit.types.read(unit.outside[name])
    assert isinstance(kind, Function)
    said = json.dumps(signature_of(kind, unit.types))
    program.set_function(address, thunk=name, signature=said)


def put_function(program: ProgramDB, unit: Unit, name: str, tree: Node) -> None:
    entry = unit.places[name]
    data = json.dumps(tree, separators=(",", ":")).encode()
    program.add_segment(name, entry, len(data), 0, 0, executable=True, data=data)
    program.add_entry(entry, name)
    program.add_symbol(entry, name, "function", len(data))
    program.add_function(entry, name)
    program.execute("INSERT INTO blocks VALUES (?, ?, ?)", (entry, entry + len(data), entry))
    named = [(node["at"], called) for node, called in walk(tree) if "at" in node]
    for step, (target, called) in enumerate(named):
        program.add_xref(entry + step, target, "call" if called else "data")
    if tree["kind"] != UNREAD:
        # That of a function defined in the way of before 1989 has what its callers pass, each
        # widened as C does where no prototype names it.
        kind = unit.types.read(tree["type"])
        assert isinstance(kind, Function)
        gives = any(node.get("kind") == "ReturnStmt" for node, _ in walk(tree))
        if name != "main" and not gives:
            # Before C had `void`, a function that gives nothing was an `int` one.
            kind = Function(VOID, kind.params, kind.more)
        program.set_function(entry, signature=json.dumps(signature_of(kind, unit.types)))


def read(buf: BinaryBuffer, flags: str) -> tuple[Unit, dict[str, Node]]:
    """A program, laid out, and the tree of each of its functions."""
    if buf.path.suffix in (".c", ".i"):
        tree = tree_of(buf.path, flags)
    else:
        tree = json.loads(bytes(buf.read(0, len(buf))))
    fill_places(tree)
    unit = Unit()
    for node in children(tree):
        unit.declare(node)
    unit.lay_out()
    return unit, read_functions(unit)


@register_loader
class CSource:
    """C source, or the tree clang printed of it. Nothing in it is run."""

    name = "c"

    def sniff(self, buf: BinaryBuffer) -> int:
        if TREE in bytes(buf.read(0, min(len(buf), 256))):
            return 90
        return 80 if buf.path.suffix in (".c", ".i") else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        try:
            unit, code = read(buf, str(program.meta("option.cflags", "")))
        except CTypeError as error:
            raise LoaderError(str(error)) from error
        except RecursionError as error:
            raise LoaderError("it is nested too deeply to follow") from error
        if not code:
            raise LoaderError("no function in it has a body")
        fill(program, unit, code)
        for key, value in {
            "format": "c",
            "frontend": "c",
            "language": LANGUAGE,
            "os": "linux",
            "compiler": "gcc",
            "pointer_size": 8,
            "base": CODE,
            "entry": unit.places["main" if "main" in code else next(iter(code))],
            "c.types": json.dumps({"names": unit.types.names, "records": unit.types.records}),
        }.items():
            program.set_meta(key, value)
