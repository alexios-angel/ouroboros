"""The expressions of Java source, made into those of the syntax tree of C's family.

One method makes one kind of node of the compiler's tree and is named after it. What Java
does without a word is written out: a number that becomes one of another type is cast, and one
put in an object or taken out of it calls the method that does so, as in a class file.
"""

from __future__ import annotations

from collections.abc import Sequence

from xdsl.dialects.builtin import ArrayAttr, IntAttr, StringAttr
from xdsl.ir import Attribute, Region, SSAValue

from ouroboros.core import floating
from ouroboros.core.bits import as_signed, mask
from ouroboros.core.registry import PluginError
from ouroboros.dialects import clike
from ouroboros.loaders.java_source import inside
from ouroboros.loaders.javac import Node
from ouroboros.passes.bytecode.jvm_types import PRIMITIVES, WORDS
from ouroboros.passes.clike.build import TreeBuilder
from ouroboros.passes.java.convert import INT, Number, widens

KINDS = {word: PRIMITIVES[letter] for letter, word in WORDS.items()}
CHAR, LONG = KINDS["char"], KINDS["long"]
# The classes whose objects hold a number or a truth, and the type of what each holds.
BOXES = {
    "Boolean": "boolean", "Byte": "byte", "Character": "char", "Short": "short",
    "Integer": "int", "Long": "long", "Float": "float", "Double": "double",
}  # fmt: skip
BOX_OF = {KINDS[word]: name for name, word in BOXES.items()}
OPERATORS = {
    "MULTIPLY": "*", "DIVIDE": "/", "REMAINDER": "%", "PLUS": "+", "MINUS": "-",
    "LEFT_SHIFT": "<<", "RIGHT_SHIFT": ">>", "UNSIGNED_RIGHT_SHIFT": ">>>",
    "AND": "&", "XOR": "^", "OR": "|",
}  # fmt: skip
COMPARISONS = {
    "LESS_THAN": "<", "GREATER_THAN": ">", "LESS_THAN_EQUAL": "<=", "GREATER_THAN_EQUAL": ">=",
    "EQUAL_TO": "==", "NOT_EQUAL_TO": "!=",
}  # fmt: skip
LOGICAL = {"CONDITIONAL_AND": "&&", "CONDITIONAL_OR": "||"}
STEPS = {
    "PREFIX_INCREMENT": ("+", 0), "PREFIX_DECREMENT": ("-", 0),
    "POSTFIX_INCREMENT": ("+", 1), "POSTFIX_DECREMENT": ("-", 1),
}  # fmt: skip
SHIFTS = ("<<", ">>", ">>>")
# The nodes that do something besides giving a value, with every other assignment.
DOES = frozenset({"METHOD_INVOCATION", "NEW_CLASS", "NEW_ARRAY", "ASSIGNMENT", *STEPS})


def type_of(text: str) -> Attribute:
    """The type that the loader's tree names, in Java's own words."""
    if "!" in text:
        named = text.replace("!", "")
        raise PluginError(f"the compiler does not know `{named}`; is it on the CLASSPATH?")
    if text.endswith("[]"):
        return clike.PointerType(type_of(text[:-2]))
    known = KINDS.get(text)
    return known or clike.PointerType(clike.NamedType(StringAttr(text), clike.VoidType()))


STRING, OBJECT = type_of("String"), type_of("Object")


def name_of(kind: Attribute) -> str:
    """The class that a type is of, or nothing for a number or an array."""
    inner = kind.pointee if isinstance(kind, clike.PointerType) else None
    return inner.spelled.data if isinstance(inner, clike.NamedType) else ""


def unboxed(kind: Attribute) -> Attribute:
    """The type of the number an object of one of the classes for that holds."""
    return KINDS[BOXES[name_of(kind)]] if name_of(kind) in BOXES else kind


def wrapped(value: int, kind: clike.IntType) -> int:
    """A whole number cut to the bits of a type."""
    return as_signed(value & mask(kind.bits.data), kind.bits.data)


def promoted(*kinds: Attribute) -> Attribute:
    """The type Java works something out in that takes numbers of these types."""
    for wide in (KINDS["double"], KINDS["float"], LONG):
        if wide in kinds:
            return wide
    return INT


def does(node: Node) -> bool:
    """Whether a node does something besides giving a value, so that it cannot be left out
    or written twice."""
    return any(one.get("kind") in DOES for one in inside(node))


def plain(node: Node) -> Node:
    """A node without the brackets around it."""
    while node["kind"] == "PARENTHESIZED":
        node = node["expression"]
    return node


class Expressions(TreeBuilder):
    """What the expressions of one method work out."""

    def __init__(self) -> None:
        super().__init__()
        self.places: dict[int, SSAValue] = {}
        self.params: list[clike.ParamOp] = []
        self.declared: list[clike.LocalOp] = []
        self.counter = 0

    def expression(self, node: Node) -> SSAValue:
        kind = node["kind"]
        if kind in OPERATORS:
            return self.operation(node)
        if kind.endswith("_ASSIGNMENT"):
            return self.compound(node, OPERATORS[kind.removesuffix("_ASSIGNMENT")])
        if kind.endswith("_LITERAL"):
            return self.literal(node)
        made = getattr(self, f"e_{kind.lower()}", None)
        if made is None:
            words = kind.lower().replace("_", " ")
            raise PluginError(f"a `{words}` in Java source is not read yet")
        result: SSAValue = made(node)
        return result

    def e_parenthesized(self, node: Node) -> SSAValue:
        return self.expression(node["expression"])

    # Numbers, and how one becomes another

    def taken(self, node: Node, wanted: Attribute) -> SSAValue:
        """An expression where one of type `wanted` goes."""
        value = self.expression(node)
        return self.converted(value, value.type, wanted)

    def converted(self, value: SSAValue, kind: Attribute, wanted: Attribute) -> SSAValue:
        """A value of type `kind` as Java makes it one of type `wanted` by itself."""
        if kind == wanted or isinstance(wanted, clike.VoidType):
            return value
        if isinstance(wanted, Number):
            return self.numbered(self.opened(value, kind), wanted)
        if isinstance(kind, Number):
            # An object that holds a number of a narrower type than it has takes a constant.
            held = unboxed(wanted)
            return self.boxed(self.numbered(value, held) if isinstance(held, Number) else value)
        if isinstance(value.owner, clike.ConstOp):
            return self.nothing(wanted)
        return value

    def nothing(self, kind: Attribute) -> SSAValue:
        return self.add(clike.ConstOp(properties={"value": IntAttr(0)}, result_types=[kind]))

    def boxed(self, value: SSAValue) -> SSAValue:
        name = BOX_OF[value.type]
        return self.invoke(f"{name}.valueOf", [value], type_of(name))

    def opened(self, value: SSAValue, kind: Attribute) -> SSAValue:
        """The number that an object holds."""
        held = unboxed(kind)
        if isinstance(kind, Number):
            return value
        if held is kind:
            raise PluginError(f"what number a `{name_of(kind)}` holds is not known")
        return self.asks(value, f"{BOXES[name_of(kind)]}Value", [], held)

    def numbered(self, value: SSAValue, wanted: Attribute, told: bool = False) -> SSAValue:
        """A number as one of another type, `told` where the source has the cast."""
        kind, owner = value.type, value.owner
        if kind == wanted:
            return value
        if isinstance(owner, clike.ConstOp) and all(
            isinstance(each, clike.IntType) and each != CHAR for each in (kind, wanted)
        ):
            number = owner.value.data
            owner.detach()
            owner.erase()
            assert isinstance(wanted, clike.IntType)
            return self.const(wrapped(number, wanted), wanted.bits.data, True)
        made = self.cast(wanted, value)
        assert isinstance(made.owner, clike.CastOp)
        if not told and widens(kind, wanted):
            made.owner.implicit = IntAttr(1)
        return made

    def literal(self, node: Node) -> SSAValue:
        kind = type_of(node["typed"])
        value = node.get("value", 0)
        if node["kind"] == "STRING_LITERAL":
            text = {"text": StringAttr(value)}
            return self.add(clike.StringOp(properties=text, result_types=[STRING]))
        if isinstance(kind, clike.FloatType):
            value = floating.encode(value, kind.width.data // 8) or 0
        given = {"value": IntAttr(int(value))}
        return self.add(clike.ConstOp(properties=given, result_types=[kind]))

    def e_type_cast(self, node: Node) -> SSAValue:
        wanted, value = type_of(node["typed"]), self.expression(node["expression"])
        kind = value.type
        if isinstance(kind, Number):
            if isinstance(wanted, Number):
                return self.numbered(value, wanted, told=True)
            return self.converted(value, kind, wanted)
        if isinstance(wanted, Number) and unboxed(kind) is kind:
            # Of an object that is only known to be one, the class is asked first.
            box = type_of(BOX_OF[wanted])
            return self.opened(self.checked(value, box), box)
        if isinstance(wanted, Number):
            return self.converted(value, kind, wanted)
        return self.checked(value, wanted)

    def checked(self, value: SSAValue, wanted: Attribute) -> SSAValue:
        """An object as one of a class, which throws where it is none."""
        return self.thrown(self.cast(wanted, value))

    @staticmethod
    def thrown(value: SSAValue) -> SSAValue:
        """Mark what may throw where it is to give a value."""
        assert isinstance(value.owner, clike.Plain)
        value.owner.throws = IntAttr(1)
        return value

    # Variables, fields and elements

    def declare(self, name: str, kind: Attribute) -> SSAValue:
        local = clike.LocalOp(
            properties={"sym_name": StringAttr(name)},
            regions=[Region()],
            result_types=[clike.LValueType(kind)],
        )
        self.declared.append(local)
        return local.result

    def fresh(self, kind: Attribute) -> SSAValue:
        self.counter += 1
        return self.declare(f"local_{self.counter}", kind)

    def this(self, node: Node) -> SSAValue:
        """What a member that is named alone is one of."""
        outer = node.get("outer")
        return self.name(f"{outer}.this" if outer else "this", type_of(outer or node["owner"]))

    def place(self, node: Node) -> SSAValue:
        """The place a node names."""
        node = plain(node)
        if node["kind"] == "ARRAY_ACCESS":
            array = self.expression(node["expression"])
            return self.element(array, self.taken(node["index"], INT))
        if "local" in node:
            return self.places[node["local"]]
        held = clike.LValueType(type_of(node["typed"]))
        name = node["name"] if node["kind"] == "IDENTIFIER" else node["identifier"]
        if "static" in node:
            if does(node):
                raise PluginError(f"a field `{name}` of a class is asked of what does something")
            return self.name(f"{node['owner']}.{name}", held)
        whole = self.this(node) if node["kind"] == "IDENTIFIER" else self.whole(node)
        return self.member_of(whole, name, held)

    def whole(self, node: Node) -> SSAValue:
        """What a field or a method after a dot is of."""
        return self.expression(node["expression"])

    def element(self, array: SSAValue, index: SSAValue) -> SSAValue:
        assert isinstance(array.type, clike.PointerType)
        held = clike.LValueType(array.type.pointee)
        return self.add(clike.SubscriptOp(operands=[array, index], result_types=[held]))

    def e_array_access(self, node: Node) -> SSAValue:
        return self.thrown(self.read(self.place(node)))

    def length(self, array: SSAValue) -> SSAValue:
        return self.thrown(self.read(self.member_of(array, "length", clike.LValueType(INT))))

    def e_identifier(self, node: Node) -> SSAValue:
        if node["name"] in ("this", "super"):
            return self.name(node["name"], type_of(node["typed"]))
        return self.read(self.place(node))

    def e_member_select(self, node: Node) -> SSAValue:
        name = node["identifier"]
        if name in ("this", "class", "super"):
            of = node["expression"].get("class") or node["expression"]["typed"]
            return self.name(f"{of}.{name}", type_of(node["typed"]))
        made = self.read(self.place(node))
        base = plain(node["expression"])
        return made if "static" in node or base.get("name") == "this" else self.thrown(made)

    # Operators

    def operation(self, node: Node) -> SSAValue:
        kind, symbol = type_of(node["typed"]), OPERATORS[node["kind"]]
        left, right = node["leftOperand"], node["rightOperand"]
        if kind == STRING:
            return self.joined(self.expression(left), self.expression(right))
        first = self.taken(left, kind)
        return self.worked(symbol, first, self.operand(symbol, right, kind), kind)

    def operand(self, symbol: str, node: Node, kind: Attribute) -> SSAValue:
        """What stands after an operator that works in numbers of type `kind`."""
        if symbol not in SHIFTS:
            return self.taken(node, kind)
        value = self.expression(node)
        value = self.opened(value, value.type)
        return self.numbered(value, promoted(value.type))

    def worked(self, symbol: str, left: SSAValue, right: SSAValue, kind: Attribute) -> SSAValue:
        if symbol == ">>>":
            # It is `>>` on a number without a sign.
            assert isinstance(kind, clike.IntType)
            unsigned = clike.IntType.of(kind.bits.data)
            return self.cast(kind, self.binary(">>", self.cast(unsigned, left), right, unsigned))
        made = self.binary(symbol, left, right, kind)
        divides = symbol in ("/", "%") and isinstance(kind, clike.IntType)
        by = right.owner
        sure = isinstance(by, clike.ConstOp) and by.value.data != 0
        return self.thrown(made) if divides and not sure else made

    def joined(self, left: SSAValue, right: SSAValue) -> SSAValue:
        """Two texts as one. An object is asked for its own, which may do anything."""
        made = self.intrinsic("+", [left, right], STRING)
        asked = any(
            isinstance(side.type, clike.PointerType) and side.type != STRING
            for side in (left, right)
        )
        return self.thrown(made) if asked else made

    def compared(self, node: Node) -> SSAValue:
        symbol = COMPARISONS[node["kind"]]
        sides = [self.expression(node[side]) for side in ("leftOperand", "rightOperand")]
        kinds = [side.type for side in sides]
        if any(isinstance(kind, Number) for kind in kinds) or symbol not in ("==", "!="):
            held = [unboxed(kind) for kind in kinds]
            kind = clike.BOOL if clike.BOOL in held else promoted(*held)
            sides = [self.side(sides, index, kind) for index in (0, 1)]
            real = isinstance(kind, clike.FloatType)
            return self.binary(symbol, sides[0], sides[1], clike.BOOL, floating=real)
        return self.binary(symbol, sides[0], sides[1], clike.BOOL)

    def side(self, sides: Sequence[SSAValue], index: int, kind: Attribute) -> SSAValue:
        return self.converted(sides[index], sides[index].type, kind)

    e_less_than = compared
    e_less_than_equal = compared
    e_greater_than = compared
    e_greater_than_equal = compared
    e_equal_to = compared
    e_not_equal_to = compared

    def logical(self, node: Node) -> SSAValue:
        sides = [self.taken(node[side], clike.BOOL) for side in ("leftOperand", "rightOperand")]
        return self.binary(LOGICAL[node["kind"]], sides[0], sides[1], clike.BOOL)

    e_conditional_and = logical
    e_conditional_or = logical

    def e_conditional_expression(self, node: Node) -> SSAValue:
        kind = type_of(node["typed"])
        test = self.taken(node["condition"], clike.BOOL)
        sides = [self.taken(node[side], kind) for side in ("trueExpression", "falseExpression")]
        return self.add(clike.SelectOp(operands=[test, *sides], result_types=[kind]))

    def signed(self, node: Node) -> SSAValue:
        """`-x`, `+x` or `~x`."""
        kind = type_of(node["typed"])
        value = self.taken(node["expression"], kind)
        if node["kind"] == "UNARY_PLUS":
            return value
        if node["kind"] == "UNARY_MINUS" and isinstance(value.owner, clike.ConstOp):
            known = value.owner.value.data
            if isinstance(kind, clike.IntType) and kind != clike.BOOL:
                value.owner.value = IntAttr(wrapped(-known, kind))
                return value
        return self.unary("-" if node["kind"] == "UNARY_MINUS" else "~", value)

    e_unary_minus = signed
    e_unary_plus = signed
    e_bitwise_complement = signed

    def e_logical_complement(self, node: Node) -> SSAValue:
        return self.unary("!", self.taken(node["expression"], clike.BOOL))

    def e_instance_of(self, node: Node) -> SSAValue:
        found = node.get("pattern")
        if found is None:
            return self.is_one(node["expression"], node["type"]["typed"])
        if found["kind"] != "BINDING_PATTERN" or does(node["expression"]):
            raise PluginError("an `instanceof` with such a pattern is not read yet")
        # `x instanceof T v` sets `v` where it holds: `x instanceof T && (v = (T) x) != null`.
        variable = found["variable"]
        kind = type_of(variable["typed"])
        place = self.declare(variable["name"], kind)
        self.places[variable["local"]] = place
        is_one = self.is_one(node["expression"], variable["typed"])
        value = self.assignment(place, self.checked(self.expression(node["expression"]), kind))
        some = self.binary("!=", value, self.nothing(kind), clike.BOOL)
        return self.binary("&&", is_one, some, clike.BOOL)

    def is_one(self, node: Node, wanted: str) -> SSAValue:
        kind = self.name(wanted, clike.VoidType())
        return self.intrinsic("instanceof", [self.expression(node), kind], clike.BOOL)

    # Assignments

    def e_assignment(self, node: Node) -> SSAValue:
        place = self.place(node["variable"])
        return self.assignment(place, self.taken(node["expression"], clike.held(place)))

    def compound(self, node: Node, symbol: str) -> SSAValue:
        place = self.place(node["variable"])
        kind = clike.held(place)
        if not isinstance(kind, Number) or symbol == ">>>":
            return self.spelled_out(node, symbol, place, kind)
        value = self.expression(node["expression"])
        value = self.opened(value, value.type)
        return self.add(
            clike.AssignOp(
                operands=[place, value],
                properties={"op": StringAttr(symbol)},
                result_types=[kind],
            )
        )

    def spelled_out(self, node: Node, symbol: str, place: SSAValue, kind: Attribute) -> SSAValue:
        """`a op= b` as `a = a op b`, for a text or an object that holds a number."""
        if does(node["variable"]):
            raise PluginError(f"`{symbol}=` on a place that does something is not read yet")
        before = self.expression(node["variable"])
        if kind == STRING:
            return self.assignment(place, self.joined(before, self.expression(node["expression"])))
        value = self.opened(before, kind)
        own = value.type
        if own == clike.BOOL:
            wide: Attribute = own
        else:
            other = unboxed(type_of(plain(node["expression"])["typed"]))
            wide = promoted(own) if symbol in SHIFTS else promoted(own, other)
        value = self.numbered(value, wide)
        made = self.worked(symbol, value, self.operand(symbol, node["expression"], wide), wide)
        return self.assignment(place, self.converted(self.numbered(made, own, True), own, kind))

    def stepped(self, node: Node) -> SSAValue:
        place = self.place(node["expression"])
        kind = clike.held(place)
        if not isinstance(kind, Number):
            raise PluginError(f"a step of a `{name_of(kind)}` is not read yet")
        symbol, post = STEPS[node["kind"]]
        properties = {"op": StringAttr(symbol), "post": IntAttr(post)}
        return self.add(clike.StepOp(operands=[place], properties=properties, result_types=[kind]))

    e_prefix_increment = stepped
    e_prefix_decrement = stepped
    e_postfix_increment = stepped
    e_postfix_decrement = stepped

    # Calls and new objects

    def given(self, node: Node, takes: Sequence[str], more: bool) -> list[SSAValue]:
        """What a call passes, each as the type the parameter has; the last parameter takes
        several where there may be `more`."""
        made = []
        for index, one in enumerate(node["arguments"]):
            wanted = type_of(takes[min(index, len(takes) - 1)])
            value = self.expression(one)
            if more and index >= len(takes) - 1 and isinstance(value.type, Number):
                assert isinstance(wanted, clike.PointerType)
                wanted = wanted.pointee
            made.append(self.converted(value, value.type, wanted))
        return made

    def asks(
        self, value: SSAValue, name: str, given: Sequence[SSAValue], kind: Attribute
    ) -> SSAValue:
        """A call of a method of an object."""
        code = self.method_of(value, name, [one.type for one in given], kind)
        return self.invoke(None, [code, *given], kind)

    def e_method_invocation(self, node: Node) -> SSAValue:
        called, kind = plain(node["methodSelect"]), type_of(node["typed"])
        if called.get("is") not in ("METHOD", "CONSTRUCTOR") or "takes" not in called:
            raise PluginError("the compiler does not know a method that is called")
        alone = called["kind"] == "IDENTIFIER"
        name = called["name"] if alone else called["identifier"]
        of = {} if alone else plain(called["expression"])
        above = of.get("name", of.get("identifier")) == "super"
        if called["is"] == "CONSTRUCTOR" and not alone:
            raise PluginError("a constructor called on an outer object is not read yet")
        on = None
        if "static" in called:
            if does(of):
                raise PluginError(f"a method `{name}` of a class is asked of what does something")
            name = f"{called['owner']}.{name}"
        elif above:
            name = f"{'super' if 'name' in of else of['expression']['class'] + '.super'}.{name}"
        elif called["is"] == "METHOD":
            on = self.this(called) if alone else self.expression(of)
        takes = called["takes"]
        code = [] if on is None else [self.method_of(on, name, [*map(type_of, takes)], kind)]
        given = [*code, *self.given(node, takes, "varargs" in called)]
        return self.invoke(None if code else name, given, kind)

    def method_of(
        self, value: SSAValue, name: str, takes: Sequence[Attribute], kind: Attribute
    ) -> SSAValue:
        """A method of an object, as what a call is of."""
        code = clike.FunctionType(kind, ArrayAttr(takes))
        return self.read(self.member_of(value, name, clike.LValueType(clike.PointerType(code))))

    def e_new_class(self, node: Node) -> SSAValue:
        if "classBody" in node or "enclosingExpression" in node:
            raise PluginError("a class made where it is used is not read yet")
        if "takes" not in node:
            raise PluginError("the compiler does not know a class that is made")
        given = self.given(node, node["takes"], "varargs" in node)
        return self.add(clike.NewOp(operands=[given], result_types=[type_of(node["typed"])]))

    def e_new_array(self, node: Node) -> SSAValue:
        """An array of so many elements, or of those listed."""
        kind = type_of(node["typed"])
        assert isinstance(kind, clike.PointerType)
        if "initializers" in node:
            held = [self.taken(one, kind.pointee) for one in node["initializers"]]
            return self.add(clike.NewOp(operands=[held], result_types=[kind]))
        sizes = [self.taken(one, INT) for one in node["dimensions"]]
        properties = {"sized": IntAttr(1)}
        return self.add(clike.NewOp(operands=[sizes], properties=properties, result_types=[kind]))
