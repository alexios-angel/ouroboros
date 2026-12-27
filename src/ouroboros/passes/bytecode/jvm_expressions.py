"""Writes what Java's instructions work out as expressions of the syntax tree.

One method writes one instruction and is named after it, without the letter for the type it
works on: `e_aload` is `iaload`, `baload` and the others that read an element of an array. An
instruction without a method is refused by name.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

from xdsl.dialects.builtin import ArrayAttr, IntAttr, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue

from ouroboros.core.registry import PluginError
from ouroboros.dialects import clike
from ouroboros.dialects.bytecode import JvmAskOp, StackInstruction
from ouroboros.passes.bytecode.in_place import WORLD, Touch
from ouroboros.passes.bytecode.jvm_effects import OBJECT, of_class, parameters, returned
from ouroboros.passes.bytecode.jvm_kinds import Kinds, array_of, small
from ouroboros.passes.bytecode.jvm_locals import Locals, plain
from ouroboros.passes.bytecode.jvm_types import Method, class_name, member, typed
from ouroboros.passes.bytecode.stack_values import CAUGHT
from ouroboros.passes.clike.operators import keeps_every
from ouroboros.passes.clike.raiser import Raiser

SYMBOLS = {
    "add": "+", "sub": "-", "mul": "*", "div": "/", "rem": "%",
    "shl": "<<", "shr": ">>", "and": "&", "or": "|", "xor": "^",
}  # fmt: skip
# The instructions there is one of for each type, but for those that work out a number.
TYPED = {"load", "store", "aload", "astore", "const", "ipush", "neg", "ushr", "return"}
TESTS = {
    "eq": "==", "ne": "!=", "lt": "<", "ge": ">=", "gt": ">", "le": "<=",
    "null": "==", "nonnull": "!=",
}  # fmt: skip
# Which class compares the numbers that an instruction compares, and on which tests of what it
# gives a number that is none counts as the lesser or the greater of the two.
COMPARES: dict[str, tuple[str, tuple[str, ...]]] = {
    "lcmp": ("Long", ()),
    "fcmpl": ("Float", ("<", "<=")),
    "fcmpg": ("Float", (">", ">=")),
    "dcmpl": ("Double", ("<", "<=")),
    "dcmpg": ("Double", (">", ">=")),
}
INVOKES = ("invokestatic", "invokespecial", "invokevirtual", "invokeinterface", "invokedynamic")
CONSTANT = {"const", "ipush", "ldc", "aconst_null", CAUGHT}
# What throws where there is no object, or one of another class, or where a number is 0.
THROWS = {"aload", "getfield", "arraylength", "checkcast", "div", "rem"}
# What does something besides what it gives.
DOES = {
    *INVOKES, "new", "newarray", "anewarray", "multianewarray", "astore", "putfield",
    "putstatic", "monitorenter", "monitorexit", "athrow", "return",
}  # fmt: skip
INT = typed("I")


def family(op: StackInstruction) -> str:
    """The name of an instruction without the letter for its type, and one name for those that
    push a constant from the class's table."""
    name = plain(op)[0]
    if name[1:] in SYMBOLS or name[1:] in TYPED:
        return name[1:]
    return "ldc" if name.startswith("ldc") else name


class JvmExpressions(Raiser):
    """What the instructions of one method work out, as expressions."""

    def __init__(self, method: Method, variables: Locals, kinds: Kinds) -> None:
        super().__init__()
        self.method = method
        self.locals = variables
        self.kinds = kinds
        # The variables of the method, and those that a handler finds what it caught in.
        self.slots: dict[object, SSAValue] = {}
        self.caught: dict[str, SSAValue] = {}
        # What the method is called on, where it is no more than that: another object may be
        # put in its place.
        self.receiver = None
        if not method.static:
            of_it = {op for op in variables.everywhere[0] if variables.key(op) == variables.key(0)}
            self.receiver = variables.key(0) if len(of_it) == 1 else None

    # Variables

    def kind_of(self, value: SSAValue) -> Attribute:
        return typed(self.kinds.described(value))

    def nothing(self, kind: Attribute) -> SSAValue:
        """What a variable of a type holds before anything is put in it."""
        return self.add(clike.ConstOp(properties={"value": IntAttr(0)}, result_types=[kind]))

    def started(self, place: SSAValue, value: Callable[[], SSAValue]) -> SSAValue:
        """Declare a variable with a value, but for one that is given its own."""
        local = place.owner
        if isinstance(local, clike.LocalOp) and not local.init.blocks:
            self.expressed(value).move_blocks(local.init)
        return place

    def watched(self, place: SSAValue) -> SSAValue:
        """Mark a variable that a handler reads wherever the exception came from."""
        assert isinstance(place.owner, clike.Variable)
        place.owner.exposed = IntAttr(1)
        return self.started(place, partial(self.nothing, clike.held(place)))

    def slot(self, op: StackInstruction) -> SSAValue:
        """The variable an instruction loads, stores or steps."""
        key = self.locals.key(op)
        if key not in self.slots:
            place = self.fresh(typed(self.kinds.types.get(self.kinds.joined.find(key), OBJECT)))
            self.slots[key] = self.watched(place) if key in self.locals.exposed else place
        return self.slots[key]

    def make_parameters(self) -> None:
        for slot, kind in self.method.given.items():
            key = self.locals.key(slot)
            if slot or self.method.static:
                name = {"sym_name": StringAttr(f"param_{len(self.params) + 1}")}
                made = clike.ParamOp(properties=name, result_types=[clike.LValueType(typed(kind))])
                self.params.append(made)
                place = made.result
            elif self.receiver is None:
                place = self.started(self.fresh(typed(kind)), self.this)
            else:
                continue  # `this` is not declared
            self.slots[key] = self.watched(place) if key in self.locals.exposed else place

    def this(self) -> SSAValue:
        return self.name("this", typed(f"L{self.method.owner};"))

    def is_receiver(self, value: SSAValue) -> bool:
        """Whether a value is what the method is called on, read from where that is kept."""
        op = value.owner
        if self.receiver is None or not isinstance(op, StackInstruction) or family(op) != "load":
            return False
        return self.locals.key(op) == self.receiver

    # What is asked of an instruction before it is written

    def free(self, op: Operation) -> bool:
        """Whether an instruction gives the same wherever it stands, and is short to write."""
        if not isinstance(op, StackInstruction) or not op.outs:
            return False
        return family(op) in CONSTANT or self.is_receiver(op.outs[0])

    def touch(self, op: Operation) -> Touch:
        if not isinstance(op, StackInstruction):
            return Touch()
        name, world = family(op), frozenset((WORLD,))
        if name in ("load", "store", "iinc"):
            key = self.locals.key(op)
            own = frozenset((key,)) | (world if key in self.locals.exposed else frozenset())
            return Touch(own) if name == "load" else Touch(writes=own)
        if name in DOES:
            return Touch(world, world)
        reads = name in ("getfield", "getstatic") or self.may_throw(op)
        return Touch(world) if reads else Touch()

    def may_throw(self, op: StackInstruction) -> bool:
        """Whether an instruction that works something out may throw instead."""
        name = family(op)
        if name in ("div", "rem"):
            return plain(op)[0][0] not in "fd" and not small(op.args[1])
        return name in THROWS and not self.is_receiver(op.args[0])

    # Expressions

    def method_for(self, letter: str, op: StackInstruction) -> Callable[[StackInstruction], Any]:
        """The method that writes an instruction: as an expression or as a statement."""
        found = getattr(self, f"{letter}_{family(op)}", None)
        if found is None:
            raise PluginError(f"`{op.text}` has no Java spelling here yet")
        return found

    def written(self, op: Operation) -> SSAValue:
        if isinstance(op, JvmAskOp):
            return self.value(op.args[0])  # what a `switch` goes by
        assert isinstance(op, StackInstruction)
        made = self.spelled(op)
        if self.may_throw(op):
            assert isinstance(made.owner, clike.Plain)
            made.owner.throws = IntAttr(1)
        return made

    def spelled(self, op: StackInstruction) -> SSAValue:
        """What Java writes for an instruction."""
        if family(op) in SYMBOLS:
            return self.arithmetic(op)
        name = plain(op)[0]
        if name in COMPARES:
            # ponytail: written so, a number that is none is greater than any other, and 0.0
            # than -0.0.
            sides = [self.value(side) for side in op.args]
            return self.intrinsic(f"{COMPARES[name][0]}.compare", sides, INT)
        if len(name) == 3 and name[1] == "2":
            return self.cast(typed(self.kinds.described(op.outs[0])), self.value(op.args[0]))
        result: SSAValue = self.method_for("e", op)(op)
        return result

    def taken_as(self, value: SSAValue, wanted: Attribute) -> SSAValue:
        """The expression of a value where one of type `wanted` goes: a number is one of that
        type, and a whole number of another is cast. The cast Java makes by itself is not
        written."""
        known = small(value)
        if known is not None and isinstance(wanted, clike.IntType):
            return self.const(known, wanted.bits.data, bool(wanted.signed.data))
        made = self.value(value)
        kind = made.type
        if kind == wanted or not isinstance(kind, clike.IntType | clike.VoidType):
            return made
        cast = self.cast(wanted, made)
        assert isinstance(cast.owner, clike.CastOp)
        if clike.BOOL not in (kind, wanted) and keeps_every(wanted, kind):
            cast.owner.implicit = IntAttr(1)
        return cast

    def copied(self, target: SSAValue, source: SSAValue) -> SSAValue:
        return self.taken_as(source, clike.held(self.variable(target)))

    def arithmetic(self, op: StackInstruction) -> SSAValue:
        kind = self.kind_of(op.outs[0])
        left, right = op.args
        if kind == clike.BOOL:
            sides = [self.taken_as(side, kind) for side in (left, right)]
        else:
            sides = [self.value(left), self.value(right)]
        return self.binary(SYMBOLS[family(op)], sides[0], sides[1], kind)

    def e_ushr(self, op: StackInstruction) -> SSAValue:
        """`x >>> n`, which is `>>` on a number without a sign."""
        kind = self.kind_of(op.outs[0])
        assert isinstance(kind, clike.IntType)
        unsigned = clike.IntType.of(kind.bits.data)
        left = self.cast(unsigned, self.value(op.args[0]))
        return self.cast(kind, self.binary(">>", left, self.value(op.args[1]), unsigned))

    def e_neg(self, op: StackInstruction) -> SSAValue:
        return self.unary("-", self.value(op.args[0]))

    def number(self, text: str, kind: Attribute) -> SSAValue:
        """A constant, from its digits."""
        if isinstance(kind, clike.FloatType):
            size = kind.width.data // 8
            raw = struct.pack({4: ">f", 8: ">d"}[size], float(text))
            known = int.from_bytes(raw)
        else:
            known = int(text)
        return self.add(clike.ConstOp(properties={"value": IntAttr(known)}, result_types=[kind]))

    def e_const(self, op: StackInstruction) -> SSAValue:
        return self.number(plain(op)[1].replace("m", "-"), self.kind_of(op.outs[0]))

    e_ipush = e_const

    def e_aconst_null(self, op: StackInstruction) -> SSAValue:
        return self.nothing(typed(OBJECT))

    def e_ldc(self, op: StackInstruction) -> SSAValue:
        text, kind = op.argument.data, self.kind_of(op.outs[0])
        if text.startswith('"'):
            string = {"text": StringAttr(json.loads(text))}
            return self.add(clike.StringOp(properties=string, result_types=[kind]))
        if not isinstance(kind, clike.PointerType):
            return self.number(text, kind)
        if text.startswith(("(", "handle ", "dynamic ")):
            raise PluginError(f"`{op.text}` has no Java spelling here yet")
        return self.name(f"{class_name(text)}.class", kind)

    def e_load(self, op: StackInstruction) -> SSAValue:
        return self.this() if self.is_receiver(op.outs[0]) else self.read(self.slot(op))

    def e_caught(self, op: StackInstruction) -> SSAValue:
        number = op.argument.data
        if number not in self.caught:
            kind = typed("Ljava/lang/Throwable;")
            self.caught[number] = self.watched(self.declare(f"caught_{number}", kind))
        return self.read(self.caught[number])

    # Objects

    def field(self, op: StackInstruction) -> SSAValue:
        """The place an instruction reads or sets: a field of an object or of a class."""
        owner, name, kind = member(op.argument.data)
        held = clike.LValueType(typed(kind))
        if op.mnemonic.data.endswith("static"):
            return self.name(f"{class_name(owner)}.{name}", held)
        return self.part(self.known_as(op.args[0], of_class(owner)), name, held)

    def known_as(self, value: SSAValue, wanted: str) -> SSAValue:
        """An object that something of the type `wanted` is asked of, cast to that where no
        more is known of it than that it is one."""
        made = self.value(value)
        told = wanted == OBJECT or self.kinds.described(value) != OBJECT
        return made if told else self.cast(typed(wanted), made)

    def part(self, whole: SSAValue, name: str, kind: Attribute) -> SSAValue:
        return self.add(
            clike.MemberOp(
                operands=[self.deref(whole)],
                properties={"field": StringAttr(name)},
                result_types=[kind],
            )
        )

    def e_getfield(self, op: StackInstruction) -> SSAValue:
        return self.read(self.field(op))

    e_getstatic = e_getfield

    def e_arraylength(self, op: StackInstruction) -> SSAValue:
        array = self.value(op.args[0])
        if self.kinds.described(op.args[0]) == OBJECT:
            return self.intrinsic("java.lang.reflect.Array.getLength", [array], INT)
        return self.read(self.part(array, "length", clike.LValueType(INT)))

    def e_newarray(self, op: StackInstruction) -> SSAValue:
        """An array with as many elements as each value taken says."""
        sizes = [self.value(size) for size in op.args]
        return self.made(self.kind_of(op.outs[0]), sizes, sized=True)

    e_anewarray = e_newarray
    e_multianewarray = e_newarray

    def made(self, kind: Attribute, given: Sequence[SSAValue], sized: bool = False) -> SSAValue:
        properties = {"sized": IntAttr(1)} if sized else {}
        return self.add(
            clike.NewOp(operands=[list(given)], properties=properties, result_types=[kind])
        )

    def e_new(self, op: StackInstruction) -> SSAValue:
        if ":" not in op.argument.data:
            raise PluginError(f"`{op.text}` is not followed by a call of a constructor")
        return self.made(self.kind_of(op.outs[0]), self.given(op, op.args))

    def e_checkcast(self, op: StackInstruction) -> SSAValue:
        return self.cast(self.kind_of(op.outs[0]), self.value(op.args[0]))

    def e_instanceof(self, op: StackInstruction) -> SSAValue:
        kind = self.name(class_name(op.argument.data), clike.VoidType())
        return self.intrinsic("instanceof", [self.value(op.args[0]), kind], clike.BOOL)

    def element(self, op: StackInstruction) -> SSAValue:
        """The place in an array an instruction reads or sets."""
        array = self.known_as(op.args[0], array_of(plain(op)[0]))
        assert isinstance(array.type, clike.PointerType)
        held = clike.LValueType(array.type.pointee)
        index = self.value(op.args[1])
        return self.add(clike.SubscriptOp(operands=[array, index], result_types=[held]))

    def e_aload(self, op: StackInstruction) -> SSAValue:
        return self.read(self.element(op))

    # Calls

    def given(self, op: StackInstruction, values: Sequence[SSAValue]) -> list[SSAValue]:
        """What a call passes, each as the type the parameter has."""
        kinds = parameters(member(op.argument.data)[2])
        return [
            self.taken_as(value, typed(kind)) for value, kind in zip(values, kinds, strict=True)
        ]

    def called(self, callee: str | None, given: Sequence[SSAValue], kind: Attribute) -> SSAValue:
        properties = {} if callee is None else {"callee": StringAttr(callee)}
        return self.add(
            clike.CallOp(operands=[list(given)], properties=properties, result_types=[kind])
        )

    def e_invokestatic(self, op: StackInstruction) -> SSAValue:
        owner, name, descriptor = member(op.argument.data)
        kind = typed(returned(descriptor) or "V")
        return self.called(f"{class_name(owner)}.{name}", self.given(op, op.args), kind)

    def e_invokedynamic(self, op: StackInstruction) -> SSAValue:
        _, name, descriptor = member(op.argument.data)
        kind = typed(returned(descriptor) or "V")
        return self.called(f"/* invokedynamic */ {name}", self.given(op, op.args), kind)

    def e_invokevirtual(self, op: StackInstruction) -> SSAValue:
        owner, name, descriptor = member(op.argument.data)
        kind = typed(returned(descriptor) or "V")
        kinds = [typed(each) for each in parameters(descriptor)]
        code = clike.PointerType(clike.FunctionType(kind, ArrayAttr(kinds)))
        on = self.known_as(op.args[0], of_class(owner))
        of = self.read(self.part(on, name, clike.LValueType(code)))
        return self.called(None, [of, *self.given(op, op.args[1:])], kind)

    e_invokeinterface = e_invokevirtual

    def e_invokespecial(self, op: StackInstruction) -> SSAValue:
        """A call of a constructor on the object being made, of what a method of its own is in
        the class above, or of a private method."""
        owner, name, descriptor = member(op.argument.data)
        ours = owner == self.method.owner
        if name != "<init>" and ours:
            return self.e_invokevirtual(op)
        if not self.is_receiver(op.args[0]):
            raise PluginError(f"what `{op.text}` is called on is not followed")
        callee = "this" if ours else "super" if name == "<init>" else f"super.{name}"
        kind = typed(returned(descriptor) or "V")
        return self.called(callee, self.given(op, op.args[1:]), kind)
