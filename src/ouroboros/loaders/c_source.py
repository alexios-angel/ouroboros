"""Loads C source: the program laid out in memory, with a function's tree for its code.

`loaders/clang.py` reads what clang says of the file. Here each function's tree is cut down
to what it says: a name becomes the address or the number of what it names, and what only
the text needed (places in the source, brackets, `sizeof`) is gone. The bytes at a
function's address are that tree, so they stay the same while it says the same.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from lark import Token, Transformer
from lark.exceptions import LarkError, VisitError

from ouroboros.core import floating
from ouroboros.core.grammar import Grammar
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import LIBRARY, ProgramDB
from ouroboros.loaders.c_types import VOID, CTypeError, Function, Number, Record, Types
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
# `char[n + 1]`, the type of an array whose length is worked out where it is declared. Clang's
# tree has that length in the type alone, as text.
_SIZED = Grammar(
    """
    start: ELEMENT "[" sum "]"
    ?sum: product | sum SIGN product -> two
    ?product: atom | product TIMES atom -> two
    ?atom: INT -> number | NAME -> name | "(" sum ")"
    ELEMENT: /[^\\[(]+/
    SIGN: "+" | "-"
    TIMES: "*" | "/" | "%"

    %import ouro (NAME, INT, BLANK)
    %ignore BLANK
    """
)


def is_sized(kind: str) -> bool:
    """Whether a type is that of an array whose length is no plain number."""
    _, bracket, rest = kind.partition("[")
    length = rest.partition("]")[0]
    return bool(bracket and length) and not length.isdigit()


class _Length(Transformer[Token, Any]):
    """Makes the tree of such an array's length, each step in `long`. `named` gives that of
    a variable."""

    def __init__(self, named: Callable[[str], Node]) -> None:
        super().__init__()
        self.named = named

    def number(self, parts: list[Token]) -> Node:
        return {"kind": "IntegerLiteral", "type": "long", "value": int(parts[0])}

    def name(self, parts: list[Token]) -> Node:
        return cast("long", self.named(str(parts[0])), "IntegralCast")

    def two(self, parts: list[Any]) -> Node:
        left, sign, right = parts
        return binary("long", left, str(sign), right)

    def start(self, parts: list[Any]) -> tuple[str, Node]:
        return str(parts[0]).strip(), parts[1]


def cast(kind: str, node: Node, how: str = "BitCast") -> Node:
    return {"kind": "ImplicitCastExpr", "castKind": how, "type": kind, "inner": [node]}


def binary(kind: str, left: Node, sign: str, right: Node) -> Node:
    return {"kind": "BinaryOperator", "opcode": sign, "type": kind, "inner": [left, right]}


# How the type of a function ends that takes arguments no declaration names, and of what it is
# made into: one that takes the address where the caller put those, a word each.
VARYING, GATHERED = ", ...)", ", void *)"
# What the System V ABI has a `va_list` be. The first two say how far the registers that held
# arguments are used up; past these ends every argument is read from memory.
LIST = "struct __va_list_tag"
USED_UP = {"gp_offset": 48, "fp_offset": 176}
LIST_MEMBERS: list[tuple[str, str, int | None]] = [
    *((name, "unsigned int", None) for name in USED_UP),
    ("overflow_arg_area", "char *", None),
    ("reg_save_area", "void *", None),
]


def gathered(kind: str) -> str:
    return kind.removesuffix(VARYING) + GATHERED if kind.endswith(VARYING) else kind


def named_by(node: Node) -> Node:
    """What a call calls, where it names that; else nothing."""
    while node["kind"] in ("ImplicitCastExpr", "ParenExpr"):
        node = children(node)[0]
    return dict(node.get("referencedDecl", {}))


@dataclass(slots=True)
class Trimmer:
    """Cuts down the tree of the function `name`."""

    unit: Unit
    name: str
    # The variables and the labels of the function, numbered as they are met.
    variables: dict[str, int] = field(default_factory=dict)
    labels: dict[str, int] = field(default_factory=dict)
    # The last variable of each name, as a tree that reads it.
    # ponytail: one of a block that has ended still hides an outer one of its name.
    seen: dict[str, Node] = field(default_factory=dict)
    # Each array whose length is worked out: its elements' type and its size, as a tree.
    sized: dict[str, tuple[str, Node]] = field(default_factory=dict)

    def function(self, node: Node) -> Node:
        """The whole function; what clang says of its parameters comes first."""
        taken = [one for one in children(node) if one["kind"] == "ParmVarDecl"]
        body = next(one for one in children(node) if one["kind"] == "CompoundStmt")
        params, kind = [self.variable(one) for one in taken], gathered(text_of(node))
        if kind != text_of(node):
            number = self.variables.setdefault("varying", len(self.variables))
            params.append({"kind": "ParmVarDecl", "local": number, "name": "", "type": "void *"})
        return {
            "kind": node["kind"],
            "name": self.name,
            "type": kind,
            "params": params,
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
        self.seen[made["name"]] = self.value(made)
        if "init" in node:
            made["inner"] = [self.trimmed(children(node)[0])]
        return made

    def value(self, variable: Node) -> Node:
        """What a local variable holds."""
        kind = variable["type"]
        place = {"kind": "DeclRefExpr", "type": kind, "local": variable["local"]}
        return cast(kind, place, "LValueToRValue")

    def named(self, name: str) -> Node:
        """What a variable holds that the length of an array names."""
        if name in self.seen:
            return self.seen[name]
        held = self.unit.objects.get(name)
        if held is None:
            raise CTypeError(f"the length of an array names `{name}`, which is no variable")
        at = self.unit.address_named(name)
        place = {"kind": "DeclRefExpr", "type": held.spelled, "at": at, "name": name}
        return cast(held.spelled, place, "LValueToRValue")

    def array(self, node: Node) -> list[Node]:
        """An array whose length is worked out where it is declared, as two variables: its
        size, which stays when what that was worked out from changes, and a pointer to as
        much of the stack."""
        # ponytail: one in a loop is given back when the function ends and not when its block
        # does. Bring the stack back at the end of the block if a program runs out of it.
        spelled = text_of(node)
        try:
            kind, length = _Length(self.named).transform(_SIZED.parse(spelled))
        except VisitError as error:
            raise CTypeError(str(error.orig_exc)) from error
        except LarkError as error:
            raise CTypeError(f"the type `{spelled}` is not read") from error
        one = {"kind": "IntegerLiteral", "type": "long"}
        one["value"] = self.unit.types.size(self.unit.types.read(kind))
        size = {"kind": "VarDecl", "name": "", "type": "long"}
        size["local"] = self.variables.setdefault(f"{node['id']} size", len(self.variables))
        size["inner"] = [binary("long", length, "*", one)]
        room = cast("unsigned long", self.value(size), "IntegralCast")
        self.sized[node["id"]] = kind, room
        stack = {"kind": "DeclRefExpr", "type": "void *(unsigned long)", "name": "alloca"}
        call = {"kind": "CallExpr", "type": "void *", "inner": [stack, room]}
        made = {"kind": "VarDecl", "name": node.get("name", ""), "type": f"{kind} *"}
        made["local"] = self.variables.setdefault(node["id"], len(self.variables))
        return [size, made | {"inner": [cast(made["type"], call)]}]

    def measured(self, node: Node) -> Node:
        """`sizeof`, which is a number but for an array whose length is worked out."""
        held = children(node)
        while held and held[0]["kind"] == "ParenExpr":
            held = children(held[0])
        meant = held[0].get("referencedDecl", {}).get("id") if held else None
        return self.sized[meant][1] if meant in self.sized else self.literal(node)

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
        if meant["id"] in self.sized:
            kind, number = self.sized[meant["id"]][0], self.variables[meant["id"]]
            held = self.value({"type": f"{kind} *", "local": number})
            whole = cast(f"{kind} (*)[]", held)
            return {"kind": "UnaryOperator", "opcode": "*", "type": f"{kind}[]", "inner": [whole]}
        if meant["id"] in self.variables:
            return made | {"local": self.variables[meant["id"]]}
        if meant["id"] not in self.unit.called:
            # Before C99 a call was enough to declare a function, and clang lists none for it.
            self.unit.function(meant)
        name = self.unit.called[meant["id"]]
        if self.is_varying(name):
            raise CTypeError(f"`{name}`, which takes varying arguments, is not only called")
        return made | {"at": self.unit.address_named(name), "name": name}

    # Arguments that vary

    def is_varying(self, name: str) -> bool:
        """Whether a function of the program's own takes arguments nothing names."""
        own = self.unit.functions.get(name)
        return own is not None and text_of(own).endswith(VARYING)

    def call(self, node: Node) -> Node:
        callee, *given = children(node)
        name = named_by(callee).get("name", "")
        made = {"kind": node["kind"], "type": text_of(node)}
        if name in ("__builtin_va_start", "__builtin_va_copy", "__builtin_va_end"):
            return _LISTS[name](self, [self.trimmed(one) for one in given])
        if not self.is_varying(name):
            return made | {"inner": [self.trimmed(one) for one in (callee, *given)]}
        kind = gathered(text_of(self.unit.functions[name]))
        called = {"kind": "DeclRefExpr", "type": kind, "name": name}
        called["at"] = self.unit.address_named(name)
        fixed = len(self.function_type(kind).params) - 1
        taken = [self.trimmed(one) for one in given[:fixed]]
        return made | {"inner": [called, *taken, self.gather(node["id"], given[fixed:])]}

    def function_type(self, kind: str) -> Function:
        known = self.unit.types.read(kind)
        assert isinstance(known, Function)
        return known

    def gather(self, key: str, given: list[Node]) -> Node:
        """The address of the arguments nothing names: a structure of a word for each."""
        if not given:
            return cast("void *", {"kind": "IntegerLiteral", "type": "long"}, "NullToPointer")
        held = [self.word(self.trimmed(one)) for one in given]
        kinds = [one["type"] for one in held]
        number = self.variables.setdefault(f"{key} varying", len(self.variables))
        name = f"struct varying_{self.name}_{number}"
        self.unit.types.records[name] = [
            (f"word_{at}", kind, None) for at, kind in enumerate(kinds)
        ]
        braces = {"kind": "InitListExpr", "type": name, "inner": held}
        place = {"kind": "CompoundLiteralExpr", "type": name, "local": number, "inner": [braces]}
        address = {"kind": "UnaryOperator", "opcode": "&", "type": f"{name} *", "inner": [place]}
        return cast("void *", address)

    def word(self, node: Node) -> Node:
        """An argument as the word it is passed in."""
        kind = self.unit.types.read(node["type"])
        if isinstance(kind, Record) or self.unit.types.size(kind) > 8:
            raise CTypeError(f"a `{node['type']}` among varying arguments")
        if isinstance(kind, Number) and kind.real:
            return cast("double", node, "FloatingCast")
        return cast(
            "long", node, "IntegralCast" if isinstance(kind, Number) else "PointerToIntegral"
        )

    def list_member(self, held: Node, name: str) -> Node:
        """A member of the `va_list` at an address."""
        self.unit.types.records[LIST] = LIST_MEMBERS
        kind = next(spelled for member, spelled, _ in LIST_MEMBERS if member == name)
        return {
            "kind": "MemberExpr", "type": kind, "isArrow": True, "name": name, "inner": [held],
        }  # fmt: skip

    def list_start(self, given: list[Node]) -> Node:
        """`va_start`: the arguments are read from where the caller put them."""
        place = {"kind": "DeclRefExpr", "type": "void *", "local": self.variables["varying"]}
        rest = cast("char *", cast("void *", place, "LValueToRValue"))
        made = binary("char *", self.list_member(given[0], "overflow_arg_area"), "=", rest)
        for name, end in USED_UP.items():
            number = {"kind": "IntegerLiteral", "type": "unsigned int", "value": end}
            step = binary("unsigned int", self.list_member(given[0], name), "=", number)
            made = binary("unsigned int", made, ",", step)
        return made

    def list_copy(self, given: list[Node]) -> Node:
        self.unit.types.records[LIST] = LIST_MEMBERS
        to, source = (
            {"kind": "UnaryOperator", "opcode": "*", "type": LIST, "inner": [one]} for one in given
        )
        return binary(LIST, to, "=", cast(LIST, source, "LValueToRValue"))

    def list_end(self, _: list[Node]) -> Node:
        return {"kind": "IntegerLiteral", "type": "int", "value": 0}

    def list_next(self, node: Node) -> Node:
        """`va_arg`: the next word, as the type that is asked for."""
        kind = text_of(node)
        known = self.unit.types.read(kind)
        if isinstance(known, Record) or self.unit.types.size(known) > 8:
            raise CTypeError(f"a `{kind}` among varying arguments")
        word = {"kind": "IntegerLiteral", "type": "long", "value": 8}
        area = self.list_member(self.trimmed(children(node)[0]), "overflow_arg_area")
        after = {
            "kind": "CompoundAssignOperator", "type": "char *", "opcode": "+=", "done": "char *",
            "inner": [area, word],
        }  # fmt: skip
        # The type of a pointer to a function is not one a `*` can be written after.
        read = "long" if "(" in kind else kind
        at = cast(f"{read} *", binary("char *", after, "-", word))
        place = {"kind": "UnaryOperator", "opcode": "*", "type": read, "inner": [at]}
        held = cast(read, place, "LValueToRValue")
        return held if read == kind else cast(kind, held, "IntegralToPointer")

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
            elif is_sized(text_of(one)):
                made += self.array(one)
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


_LISTS = {
    "__builtin_va_start": Trimmer.list_start,
    "__builtin_va_copy": Trimmer.list_copy,
    "__builtin_va_end": Trimmer.list_end,
}
_SPECIAL = {
    "CallExpr": Trimmer.call,
    "VAArgExpr": Trimmer.list_next,
    "IntegerLiteral": Trimmer.literal,
    "CharacterLiteral": Trimmer.literal,
    "FloatingLiteral": Trimmer.literal,
    "UnaryExprOrTypeTraitExpr": Trimmer.measured,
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
