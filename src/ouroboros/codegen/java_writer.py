"""Writes the syntax tree of C's family as Java.

A reference is a pointer in the tree, which Java follows without a sign for it: `(*p).f` is
`p.f`. A number has no type without a sign there, so what is worked out on one is written by
the operators Java has for that, such as `>>>`.
"""

from __future__ import annotations

import json

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Attribute

from ouroboros.codegen.spelling import LEVEL_OF, LOOSEST, PRIMARY, RELATION, UNARY, decimal
from ouroboros.codegen.tree_writer import TreeWriter
from ouroboros.core import floating
from ouroboros.core.interfaces import CodeEmitter, Road
from ouroboros.core.registry import PluginError, register_emitter
from ouroboros.dialects import clike
from ouroboros.passes.bytecode.jvm_types import WORDS, Method, class_name, typed
from ouroboros.passes.clike.expressions import expression, is_mask
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.java.convert import is_unsigned, with_sign
from ouroboros.passes.roads import JAVA_PASSES

SUM = LEVEL_OF["+"]
SPELLED = {typed(letter): word for letter, word in WORDS.items()}
CHAR = typed("C")
# What is written for a call of the instructions of the same name.
MONITORS = {"monitorenter": "taken", "monitorexit": "given back"}
ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t", "'": "\\'", "\\": "\\\\"}


def spelled(kind: Attribute) -> str:
    """How Java writes a type: a pointer is a reference, to an object by the name of its class
    or to the elements of an array."""
    if isinstance(kind, clike.PointerType):
        inner = kind.pointee
        return inner.spelled.data if isinstance(inner, clike.NamedType) else f"{spelled(inner)}[]"
    word = SPELLED.get(with_sign(kind))
    if word is None:
        raise PluginError(f"Java has no type like {kind}")
    return word


def real(value: int, bits: int) -> str:
    """The floating-point number whose bits are `value`."""
    digits = decimal(value, bits)
    if digits is not None:
        return f"{digits}f" if bits == 32 else digits
    known = floating.exact(value, bits // 8)
    assert known is not None
    name = "NaN" if known != known else f"{'NEGATIVE' if known < 0 else 'POSITIVE'}_INFINITY"
    return f"{'Float' if bits == 32 else 'Double'}.{name}"


def character(value: int) -> str:
    char = chr(value)
    shown = char if " " <= char <= "~" else f"\\u{value:04x}"
    return f"'{ESCAPES.get(char, shown)}'"


class JavaWriter(TreeWriter):
    speaks = "java"
    fixed = "final"

    def __init__(self, function: clike.FuncOp, method: Method, version: str = "") -> None:
        super().__init__(function, version)
        self.method_of = method

    def heading(self) -> list[str]:
        method, name = self.method_of, self.function.sym_name.data
        ops = [op for op in self.function.body.block.ops if isinstance(op, clike.ParamOp)]
        taken = ", ".join(self.declared(clike.held(op.result), op.sym_name.data) for op in ops)
        if method.several:
            taken = "...".join(taken.rsplit("[]", 1))
        if name == "<clinit>":
            return ["static {"]
        if name == "<init>":
            return [f"{class_name(method.owner).rpartition('.')[2]}({taken}) {{"]
        words = "static " * method.static + "synchronized " * method.synchronized
        words += f"{method.generic} " if method.generic else ""
        return [f"{words}{spelled(self.function.returns)} {name}({taken}) {{"]

    def declared(self, kind: Attribute, name: str) -> str:
        return f"{spelled(kind)} {name}"

    def identifier(self, name: str) -> str:
        """Names come as Java has them, joined by dots and with its own words, such as `this`."""
        return name

    def constant(self, op: clike.ConstOp) -> str:
        value, kind = op.value.data, op.result.type
        if isinstance(kind, clike.PointerType):
            return "null"
        if kind == clike.BOOL:
            return "true" if value else "false"
        if isinstance(kind, clike.FloatType):
            return real(value, kind.width.data)
        if kind == CHAR:
            return character(value)
        bits = kind.bits.data if isinstance(kind, clike.IntType) else 32
        # The digits of a mask say what its highest bit is.
        text = hex(value & ((1 << bits) - 1)) if is_mask(op) else str(value)
        return f"{text}L" if bits == 64 else text

    def symbol(self, op: clike.BinaryOp) -> str:
        symbol = op.op.data
        if not is_unsigned(op.lhs.type):
            return symbol
        if symbol in ("/", "%", "<", "<=", ">", ">="):
            raise PluginError(f"Java has no `{symbol}` for numbers without a sign")
        return ">>>" if symbol == ">>" else symbol

    # Expressions and places

    def e_string(self, op: clike.StringOp) -> tuple[str, int]:
        return json.dumps(op.text.data, ensure_ascii=False), PRIMARY

    def e_cast(self, op: clike.CastOp) -> tuple[str, int]:
        kind = spelled(op.result.type)
        if op.implicit is not None or spelled(op.operand.type) == kind:
            return self.expression(op.operand)
        return f"({kind}) {self.wrap(op.operand, UNARY)}", UNARY

    def e_new(self, op: clike.NewOp) -> tuple[str, int]:
        kind = spelled(op.result.type)
        if op.sized is None and kind.endswith("[]"):
            return f"new {kind} {{{self.listed(op.arguments)}}}", UNARY
        if op.sized is None:
            return f"new {kind}({self.listed(op.arguments)})", PRIMARY
        sizes = "".join(f"[{self.wrap(size, LOOSEST)}]" for size in op.arguments)
        more = "[]" * (kind.count("[]") - len(op.arguments))
        # An index right after it would be read as one more size.
        return f"new {kind.replace('[]', '')}{sizes}{more}", UNARY

    def e_intrinsic(self, op: clike.IntrinsicOp) -> tuple[str, int]:
        name = op.callee.data
        if name == "instanceof":
            value, kind = (self.wrap(side, UNARY) for side in op.arguments)
            return f"{value} instanceof {kind}", RELATION
        if name == "+":
            left, right = op.arguments
            return f"{self.wrap(left, SUM)} + {self.wrap(right, SUM - 1)}", SUM
        return f"{name}({self.listed(op.arguments)})", PRIMARY

    def p_member(self, op: clike.MemberOp) -> tuple[str, int]:
        base = op.base.owner
        if isinstance(base, clike.DerefOp):
            return f"{self.wrap(base.pointer, PRIMARY)}.{op.field.data}", PRIMARY
        return super().p_member(op)

    # Statements

    def s_expr(self, op: clike.ExprOp) -> None:
        call = expression(op.value)
        named = isinstance(call, clike.CallOp) and call.callee is not None
        if named and call.callee.data in MONITORS:
            held, done = self.wrap(call.operands[0], PRIMARY), MONITORS[call.callee.data]
            self.line(f"// the monitor of {held} is {done} here (a synchronized block)")
        else:
            super().s_expr(op)

    def s_throw(self, op: clike.ThrowOp) -> None:
        self.line(f"throw {self.loose(op.value)};")

    def s_labelled(self, op: clike.LabelledOp) -> None:
        self.line(f"{op.label.data}: {{")
        self.block(op.body.block)
        self.line("}")

    def s_break(self, op: clike.BreakOp) -> None:
        self.line("break;" if op.label is None else f"break {op.label.data};")


@register_emitter
class JavaPrinter(CodeEmitter):
    """Prints a method of Java bytecode as Java."""

    name = "java"
    reads = ("jvm", "java")
    language = "java"
    road = Road(after=JAVA_PASSES)

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        functions = [op for op in module.ops if isinstance(op, clike.FuncOp)]
        if not functions:
            raise PluginError("Java is written from what the pass `jvm_to_clike` raises")
        method = Method.of(context)
        return "\n".join(JavaWriter(op, method, context.version).text() for op in functions)
