"""The front end for C source: a function's tree, as the loader keeps it, made into the `clike`
dialect.

The way of Trail of Bits' VAST, which makes MLIR of clang's tree at the level of C and
lowers it from there a step at a time; none of its code is here. The result says what the
source says: each conversion C makes without a word is an operation, a place is told from
what it holds, and the order of the operations is the order clang works them out in. Two
things are written as less than they are in the source. An assignment that computes, such
as `a += b`, is a read, a sum and an assignment, all three of the one place. The body of a
`switch` is written after it, with labels for the cases, since C lets a case stand
anywhere in it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache

from xdsl.dialects.builtin import ArrayAttr, IntAttr, ModuleOp, StringAttr
from xdsl.ir import Attribute, Block, Region, SSAValue

from ouroboros.abi.libraries import interfaces
from ouroboros.analysis.session import Analysis
from ouroboros.core import floating
from ouroboros.core.interfaces import MachineModel
from ouroboros.core.registry import register_frontend
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike
from ouroboros.loaders.c_source import UNREAD
from ouroboros.loaders.c_types import (
    VOID,
    Array,
    Function,
    Number,
    Pointer,
    Record,
    Type,
    Types,
)
from ouroboros.loaders.clang import Node
from ouroboros.passes.clike.build import TreeBuilder

INT = clike.IntType.of(32, True)
COMPARISONS = frozenset({"<", ">", "<=", ">=", "==", "!="})
# The most numbers one `case a ... b:` is written out as.
WIDEST_CASE = 4096


class Unsupported(ValueError):
    """Something in C source that is not read."""


@lru_cache(maxsize=1)
def _types(text: str) -> Types:
    known = json.loads(text)
    records = {name: [(a, b, c) for a, b, c in at] for name, at in known["records"].items()}
    return Types(known["names"], records)


def types_of(program: ProgramDB) -> Types:
    """The types of a program that came as C source."""
    return _types(program.meta("c.types"))


def tree_of(program: ProgramDB, entry: int) -> Node:
    """The tree of the function at `entry`."""
    ((start, stop),) = program.spans(entry)
    return dict(json.loads(program.read(start, stop - start)))


def attribute(kind: Type) -> Attribute:
    """A type of the loader's as the dialect writes it."""
    if isinstance(kind, Number):
        if kind.real:
            return clike.FloatType.of(8 * kind.size)
        if kind.truth:
            return clike.BOOL
        return clike.IntType.of(8 * kind.size, kind.signed) if kind.size else clike.VoidType()
    if isinstance(kind, Pointer):
        return clike.PointerType(attribute(kind.to))
    if isinstance(kind, Array):
        return clike.ArrayType(attribute(kind.of), IntAttr(kind.count or 0))
    if isinstance(kind, Function):
        taken = [attribute(one) for one in kind.params]
        return clike.FunctionType(attribute(kind.returns), ArrayAttr(taken))
    return clike.StructType(StringAttr(kind.name))


@lru_cache(maxsize=1024)
def described(kind: Attribute) -> Type:
    """The type of the loader's that `attribute` writes as `kind`."""
    if isinstance(kind, clike.IntType):
        truth = kind == clike.BOOL
        return Number(max(1, kind.bits.data // 8), bool(kind.signed.data), truth=truth)
    if isinstance(kind, clike.FloatType):
        return Number(kind.width.data // 8, real=True)
    if isinstance(kind, clike.PointerType):
        return Pointer(described(kind.pointee))
    if isinstance(kind, clike.ArrayType):
        return Array(described(kind.element), kind.count.data)
    if isinstance(kind, clike.FunctionType):
        return Function(described(kind.returns), tuple(described(one) for one in kind.params))
    return Record(kind.tag.data) if isinstance(kind, clike.StructType) else VOID


@dataclass(slots=True)
class Cases:
    """The cases of a `switch`, met as its body is read."""

    # The label after the `switch`, which `break` goes to.
    after: str
    numbers: list[int] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    default: str = ""


class Reader(TreeBuilder):
    """Makes the `clike` form of one function."""

    def __init__(self, types: Types) -> None:
        super().__init__()
        self.types = types
        self.kinds: dict[str, Attribute] = {}
        self.variables: dict[int, SSAValue] = {}
        self.labels = 0
        # What `break` leaves, innermost last: a `switch`, or None for a loop.
        self.around: list[Cases | None] = []
        # The value the middle of the last `a ?: b` stands for.
        self.tested: SSAValue | None = None

    def function(self, tree: Node) -> clike.FuncOp:
        if tree["kind"] == UNREAD:
            raise Unsupported(tree["why"])
        for one in tree["params"]:
            made = clike.ParamOp(
                properties={"sym_name": StringAttr(one["name"])},
                result_types=[clike.LValueType(self.kind(one))],
            )
            self.variables[one["local"]] = made.result
            self.emit(made)
        self.statement(tree["inner"][0])
        kind = self.types.read(tree["type"])
        assert isinstance(kind, Function)
        return clike.FuncOp(
            properties={
                "sym_name": StringAttr(tree["name"]),
                "returns": attribute(kind.returns),
            },
            regions=[Region(self.statements)],
        )

    def kind(self, node: Node, key: str = "type") -> Attribute:
        """The type a node says it has."""
        text = node[key]
        if text not in self.kinds:
            self.kinds[text] = attribute(self.types.read(text))
        return self.kinds[text]

    # Statements

    def statement(self, node: Node) -> None:
        if not node or node["kind"] == "NullStmt":
            return
        made = _STATEMENTS.get(node["kind"])
        parts = blocks_of(node)
        if parts is not None:
            for one in parts:
                self.statement(one)
        elif made is not None:
            made(self, node)
        else:
            self.compute(lambda: self.expression(node))

    def body(self, node: Node) -> Region:
        return Region(self.collected(lambda: self.statement(node)))

    def several(self, node: Node) -> None:
        for one in node.get("inner", ()):
            self.statement(one)

    def declared(self, node: Node) -> None:
        """A local variable, and what it starts as."""
        place = self.variable(node)
        if node.get("inner"):
            self.compute(lambda: self.start(place, node["inner"][0]))

    def variable(self, node: Node) -> SSAValue:
        made = clike.LocalOp(
            properties={"sym_name": StringAttr(node.get("name", ""))},
            regions=[Region()],
            result_types=[clike.LValueType(self.kind(node))],
        )
        self.emit(made)
        self.variables[node["local"]] = made.result
        return made.result

    def returned(self, node: Node) -> None:
        held = node.get("inner", ())
        value = self.expressed(lambda: self.expression(held[0])) if held else Region()
        self.emit(clike.ReturnOp(regions=[value]))

    def condition(self, node: Node) -> Region:
        """A test, as a truth. One left out is none."""
        return self.expressed(lambda: self.truth(self.expression(node))) if node else Region()

    def branch(self, node: Node) -> None:
        test, then, *rest = node["inner"]
        otherwise = self.body(rest[0] if rest else {})
        self.emit(clike.IfOp(regions=[self.condition(test), self.body(then), otherwise]))

    def looped(self, node: Node) -> Region:
        """The body of a loop."""
        self.around.append(None)
        made = self.body(node)
        self.around.pop()
        return made

    def while_(self, node: Node) -> None:
        test, body = node["inner"]
        self.emit(clike.WhileOp(regions=[self.condition(test), self.looped(body)]))

    def do(self, node: Node) -> None:
        body, test = node["inner"]
        self.emit(clike.DoOp(regions=[self.looped(body), self.condition(test)]))

    def for_(self, node: Node) -> None:
        # Between the first and the test clang keeps a place for C++ to declare something.
        first, _, test, step, body = node["inner"]
        self.statement(first)
        after = self.expressed(lambda: self.expression(step)) if step else Region()
        self.emit(clike.ForOp(regions=[Region(), self.condition(test), after, self.looped(body)]))

    def switch(self, node: Node) -> None:
        test, body = node["inner"]
        cases = Cases(self.fresh_label())
        value = self.expressed(lambda: self.expression(test))
        self.around.append(cases)
        inside = self.collected(lambda: self.statement(body))
        self.around.pop()
        self.emit(
            clike.SwitchOp(
                properties={"values": ArrayAttr([IntAttr(one) for one in cases.numbers])},
                regions=[
                    value,
                    self.jump_to(cases.default or cases.after),
                    [self.jump_to(label) for label in cases.labels],
                ],
            )
        )
        for op in list(inside.ops):
            op.detach()
            self.emit(op)
        self.label(cases.after)

    def case(self, node: Node) -> None:
        """A label of the `switch` around it, and the statement after it."""
        cases = next(one for one in reversed(self.around) if one is not None)
        label = self.fresh_label()
        if node["kind"] == "DefaultStmt":
            cases.default = label
        else:
            first, last = node["first"], node["last"]
            if last - first >= WIDEST_CASE:
                raise Unsupported(f"a case of {last - first + 1} numbers")
            cases.numbers += range(first, last + 1)
            cases.labels += [label] * (last - first + 1)
        self.label(label)
        self.several(node)

    def fresh_label(self) -> str:
        self.labels += 1
        return f"case_{self.labels}"

    def label(self, name: str) -> None:
        self.emit(clike.LabelOp(properties={"label": StringAttr(name)}))

    def jump_to(self, label: str) -> Region:
        return Region(Block([self.jump(label)]))

    @staticmethod
    def jump(label: str) -> clike.GotoOp:
        return clike.GotoOp(properties={"label": StringAttr(label)}, regions=[Region()])

    def labelled(self, node: Node) -> None:
        self.label(f"label_{node['label']}")
        self.several(node)

    def goto(self, node: Node) -> None:
        self.emit(self.jump(f"label_{node['label']}"))

    def break_(self, _: Node) -> None:
        cases = self.around[-1]
        self.emit(clike.BreakOp() if cases is None else self.jump(cases.after))

    def continue_(self, _: Node) -> None:
        self.emit(clike.ContinueOp())

    # Expressions

    def expression(self, node: Node) -> SSAValue:
        """What an expression is worth: a place for one that names one, else a value."""
        made = _EXPRESSIONS.get(node["kind"])
        if made is None:
            raise Unsupported(f"a {node['kind']} in C source")
        return made(self, node)

    def number(self, node: Node) -> SSAValue:
        return self.constant(node.get("value", 0), self.kind(node))

    def constant(self, value: float | str, kind: Attribute) -> SSAValue:
        if isinstance(kind, clike.FloatType):
            # One of ten bytes comes as its bits.
            size = kind.width.data // 8
            value = int(value, 16) if isinstance(value, str) else floating.encode(value, size) or 0
        given = {"value": IntAttr(int(value))}
        return self.add(clike.ConstOp(properties=given, result_types=[kind]))

    def text(self, node: Node) -> SSAValue:
        return self.global_("a string", node["at"], self.kind(node))

    def global_(self, name: str, address: int, kind: Attribute) -> SSAValue:
        """A place of the whole program: an object, a function or a string."""
        given = {"text": StringAttr(name), "address": IntAttr(address)}
        return self.add(clike.NameOp(properties=given, result_types=[clike.LValueType(kind)]))

    def named(self, node: Node) -> SSAValue:
        if "local" in node:
            return self.variables[node["local"]]
        return self.global_(node["name"], node["at"], self.kind(node))

    def member(self, node: Node) -> SSAValue:
        base = self.expression(node["inner"][0])
        return self.field(
            self.deref(base) if node["isArrow"] else base, node["name"], self.kind(node)
        )

    def field(self, base: SSAValue, name: str, kind: Attribute) -> SSAValue:
        given = {"field": StringAttr(name)}
        kinds = [clike.LValueType(kind)]
        return self.add(clike.MemberOp(operands=[base], properties=given, result_types=kinds))

    def element(self, node: Node) -> SSAValue:
        # C takes the pointer and the number in either order.
        base, index = (self.expression(one) for one in node["inner"])
        if not isinstance(base.type, clike.PointerType):
            base, index = index, base
        return self.item(base, index, self.kind(node))

    def item(self, base: SSAValue, index: SSAValue, kind: Attribute) -> SSAValue:
        return self.add(
            clike.SubscriptOp(operands=[base, index], result_types=[clike.LValueType(kind)])
        )

    def kept(self, node: Node) -> SSAValue:
        """A place for a value that has none, such as the structure a call gives back."""
        value = self.expression(node["inner"][0])
        return self.add(
            clike.CompoundOp(operands=[value], result_types=[clike.LValueType(value.type)])
        )

    def unnamed(self, node: Node) -> SSAValue:
        """`(struct p){1, 2}`."""
        place = self.variable(node)
        self.start(place, node["inner"][0])
        return place

    def block(self, node: Node) -> SSAValue:
        """`({ int n = f(); n * n; })`, gcc's way to give the value of the last statement.
        Declarations and expressions are worked out one after the other, as commas have it."""
        *before, last = node["inner"][0]["inner"]
        for one in before:
            for item in one["inner"] if one["kind"] == "DeclStmt" else [one]:
                self.step(item)
        return self.expression(last)

    def step(self, node: Node) -> None:
        """A declaration or an expression before the last of such a block."""
        if node["kind"] == "VarDecl":
            place = self.variable(node)
            if node.get("inner"):
                self.start(place, node["inner"][0])
        elif node["kind"] != "NullStmt":
            self.expression(node)

    def middle(self, _: Node) -> SSAValue:
        # The other side may hold another `?:`, but is read last.
        assert self.tested is not None
        return self.tested

    def unary_operator(self, node: Node) -> SSAValue:
        sign, inner = node["opcode"], node["inner"][0]
        if sign in ("++", "--"):
            return self.stepped(sign[0], self.expression(inner), bool(node.get("isPostfix")))
        held = self.expression(inner)
        if sign == "&":
            return self.address(held)
        if sign == "*":
            return self.deref(held)
        if sign == "!":
            return self.converted(self.unary("!", self.truth(held)), self.kind(node))
        if sign in ("-", "~"):
            return self.unary(sign, held)
        if sign in ("+", "__extension__"):
            return held
        raise Unsupported(f"`{sign}` in C source")

    def stepped(self, sign: str, place: SSAValue, post: bool) -> SSAValue:
        """`++place` and its like."""
        old, kind = self.read(place), clike.held(place)
        # A truth is counted as the number it is, and is a truth again when kept.
        done = INT if kind == clike.BOOL else kind
        one = self.constant(1, INT if isinstance(kind, clike.PointerType) else done)
        new = self.converted(self.binary(sign, self.converted(old, done), one, done), kind)
        kept = self.assignment(place, new)
        return old if post else kept

    def binary_operator(self, node: Node) -> SSAValue:
        (left, right), sign = node["inner"], node["opcode"]
        if sign == "=":
            value = self.expression(right)
            return self.assignment(self.expression(left), value)
        if sign in ("&&", "||"):
            return self.converted(self.either(sign, left, right), self.kind(node))
        first, second = self.expression(left), self.expression(right)
        return second if sign == "," else self.operated(sign, first, second, self.kind(node))

    def operated(self, sign: str, lhs: SSAValue, rhs: SSAValue, kind: Attribute) -> SSAValue:
        if sign not in COMPARISONS:
            return self.binary(sign, lhs, rhs, kind)
        floating = isinstance(lhs.type, clike.FloatType)
        return self.converted(self.binary(sign, lhs, rhs, clike.BOOL, floating), kind)

    def assigned(self, node: Node) -> SSAValue:
        """`place op= value`, worked out in the type clang says it is done in."""
        left, right = node["inner"]
        value = self.expression(right)
        place = self.expression(left)
        done = self.kind(node, "done")
        made = self.operated(
            node["opcode"][:-1], self.converted(self.read(place), done), value, done
        )
        return self.assignment(place, self.converted(made, clike.held(place)))

    def either(self, sign: str, left: Node, right: Node) -> SSAValue:
        """`&&` or `||`, whose right side is worked out only where the left leaves it open."""
        first = self.truth(self.expression(left))
        rest = self.expressed(lambda: self.truth(self.expression(right)))
        known = self.expressed(lambda: self.constant(int(sign == "||"), clike.BOOL))
        return self.chosen(first, *((rest, known) if sign == "&&" else (known, rest)), clike.BOOL)

    def chosen(self, test: SSAValue, then: Region, otherwise: Region, kind: Attribute) -> SSAValue:
        return self.add(
            clike.ChooseOp(operands=[test], regions=[then, otherwise], result_types=[kind])
        )

    def conditional(self, node: Node) -> SSAValue:
        """`test ? then : otherwise`, or `then ?: otherwise`, which tests what it gives."""
        *common, test, then, otherwise = node["inner"]
        for one in common:
            self.tested = self.expression(one)
        first = self.truth(self.expression(test))
        sides = [self.expressed(lambda one=one: self.expression(one)) for one in (then, otherwise)]
        return self.chosen(first, *sides, self.kind(node))

    def cast_expression(self, node: Node) -> SSAValue:
        how, held = node["castKind"], self.expression(node["inner"][0])
        if how in ("LValueToRValue", "ArrayToPointerDecay"):
            return self.read(held)
        if how in ("FunctionToPointerDecay", "BuiltinFnToFnPtr"):
            return self.address(held)
        if how == "ToUnion":
            raise Unsupported("a value cast to a union")
        return self.cast(self.kind(node), held)

    def converted(self, value: SSAValue, kind: Attribute) -> SSAValue:
        """A value as another type, where C makes it one by itself."""
        if value.type == kind:
            return value
        given = {"implicit": IntAttr(1)}
        return self.add(clike.CastOp(operands=[value], properties=given, result_types=[kind]))

    def truth(self, value: SSAValue) -> SSAValue:
        """Whether a value is not zero. A truth that was made a number is itself again."""
        owner = value.owner
        if isinstance(owner, clike.CastOp) and owner.operand.type == clike.BOOL:
            value = owner.operand
            # What `x ?: y` tests is still to be read as the number it is.
            if not owner.result.uses and owner.result is not self.tested:
                owner.detach()
                owner.erase()
        if value.type == clike.BOOL:
            return value
        zero = self.constant(0, value.type)
        return self.binary("!=", value, zero, clike.BOOL, isinstance(value.type, clike.FloatType))

    def call(self, node: Node) -> SSAValue:
        callee, *given = node["inner"]
        name = called_name(callee)
        if name == "__builtin_expect":
            return self.expression(given[0])
        # A call through a pointer hands the pointer first.
        taken = [callee, *given] if name is None else given
        arguments = [self.expression(one) for one in taken]
        properties = {} if name is None else {"callee": StringAttr(name)}
        kinds = [self.kind(node)]
        return self.add(
            clike.CallOp(operands=[arguments], properties=properties, result_types=kinds)
        )

    # What a variable starts as

    def start(self, place: SSAValue, node: Node) -> SSAValue:
        """Make a place hold what an initializer says. Gives what its last step gives."""
        kind, items = clike.held(place), node.get("inner", [])
        if node["kind"] == "StringLiteral":
            text = self.expression(node)
            return self.filled("memcpy", place, self.read(text), self.size(kind))
        if node["kind"] != "InitListExpr":
            return self.assignment(place, self.expression(node))
        if not isinstance(kind, clike.ArrayType | clike.StructType):
            zero = {"kind": "ImplicitValueInitExpr", "type": node["type"]}
            return self.start(place, items[0] if items else zero)
        made = None
        if leaves_out(node, kind):
            made = self.filled("memset", place, self.constant(0, INT), self.size(kind))
        for part, item in self.parts(place, node):
            made = self.start(part, item)
        assert made is not None
        return made

    def parts(self, place: SSAValue, node: Node) -> Iterator[tuple[SSAValue, Node]]:
        """Each part of a place that an initializer in braces gives a value of its own."""
        whole, items = described(clike.held(place)), enumerate(node.get("inner", ()))
        given = [(at, one) for at, one in items if one["kind"] != "ImplicitValueInitExpr"]
        if isinstance(whole, Array):
            kind = attribute(whole.of)
            for index, item in given:
                yield self.item(self.read(place), self.constant(index, INT), kind), item
            return
        assert isinstance(whole, Record)
        fields = self.types.layout(whole).fields
        names = [node["name"]] if "name" in node else [*fields]
        for index, item in given:
            yield self.field(place, names[index], attribute(fields[names[index]].type)), item

    def filled(self, how: str, place: SSAValue, given: SSAValue, size: int) -> SSAValue:
        """A call of `memcpy` or `memset` for the first `size` bytes of a place."""
        arguments = [self.address(place), given, self.constant(size, clike.IntType.of(64))]
        kinds = [clike.PointerType(clike.VoidType())]
        named = {"callee": StringAttr(how)}
        return self.add(clike.CallOp(operands=[arguments], properties=named, result_types=kinds))

    def size(self, kind: Attribute) -> int:
        return self.types.size(described(kind))


def leaves_out(node: Node, kind: Attribute) -> bool:
    """Whether an initializer in braces leaves something to start as zero."""
    items = node.get("inner", [])
    short = isinstance(kind, clike.ArrayType) and len(items) < kind.count.data
    left = short or not items or "name" in node
    return left or any(one["kind"] == "ImplicitValueInitExpr" for one in items)


def blocks_of(node: Node) -> list[Node] | None:
    """What a statement does that is an expression of gcc's with statements in it, such as an
    `assert`: `(a, __extension__ ({ if (b) ; else c(); }))` is `a;` and then the `if`."""
    if node["kind"] == "StmtExpr":
        return [node["inner"][0]]
    if node.get("opcode") == "__extension__":
        return blocks_of(node["inner"][0])
    if node["kind"] == "BinaryOperator" and node["opcode"] == ",":
        left, right = node["inner"]
        rest = blocks_of(right)
        return None if rest is None else [left, *rest]
    return None


def called_name(node: Node) -> str | None:
    """The function a call names outright, and not through a pointer."""
    while node["kind"] == "ImplicitCastExpr" and node["castKind"].startswith(
        ("Function", "Builtin")
    ):
        node = node["inner"][0]
    if node["kind"] != "DeclRefExpr":
        return None
    # The compiler's own version of a function of the library's is that function.
    name = str(node["name"])
    plain = name.removeprefix("__builtin_")
    return plain if plain in interfaces().functions else name


_STATEMENTS: dict[str, Callable[[Reader, Node], None]] = {
    "CompoundStmt": Reader.several,
    "DeclStmt": Reader.several,
    "VarDecl": Reader.declared,
    "ReturnStmt": Reader.returned,
    "IfStmt": Reader.branch,
    "WhileStmt": Reader.while_,
    "DoStmt": Reader.do,
    "ForStmt": Reader.for_,
    "SwitchStmt": Reader.switch,
    "CaseStmt": Reader.case,
    "DefaultStmt": Reader.case,
    "LabelStmt": Reader.labelled,
    "GotoStmt": Reader.goto,
    "BreakStmt": Reader.break_,
    "ContinueStmt": Reader.continue_,
}
_EXPRESSIONS: dict[str, Callable[[Reader, Node], SSAValue]] = {
    "IntegerLiteral": Reader.number,
    "FloatingLiteral": Reader.number,
    "ImplicitValueInitExpr": Reader.number,
    "StringLiteral": Reader.text,
    "DeclRefExpr": Reader.named,
    "MemberExpr": Reader.member,
    "ArraySubscriptExpr": Reader.element,
    "MaterializeTemporaryExpr": Reader.kept,
    "CompoundLiteralExpr": Reader.unnamed,
    "OpaqueValueExpr": Reader.middle,
    "StmtExpr": Reader.block,
    "UnaryOperator": Reader.unary_operator,
    "BinaryOperator": Reader.binary_operator,
    "CompoundAssignOperator": Reader.assigned,
    "ConditionalOperator": Reader.conditional,
    "BinaryConditionalOperator": Reader.conditional,
    "ImplicitCastExpr": Reader.cast_expression,
    "CStyleCastExpr": Reader.cast_expression,
    "CallExpr": Reader.call,
}


@register_frontend
class CSource:
    """C source, as the tree clang makes of it."""

    name = "c"
    model = MachineModel(
        values="typed variables, one set a call",
        memory="bytes at addresses; what lies between two objects is nobody's",
        concurrency="threads of the operating system over one memory; processes apart",
    )
    gives = "high"
    passes = ("c_lower", "mba", "types", "structuring", "merge")
    emitter = "c-high"

    def lift(self, analysis: Analysis, entry: int) -> ModuleOp:
        program = analysis.program
        return ModuleOp([Reader(types_of(program)).function(tree_of(program, entry))])
