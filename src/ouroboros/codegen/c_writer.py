"""Writes the syntax tree of C's family as C or C++: the output of `ouro decompile --high`; and
with the abstractions of the `cs` dialect in it, of `ouro decompile --abstract`.

What C's family writes alike is in `tree_writer.py`. Here is what only these two have:
declarations read from the name outwards, pointers and the address of a place, `goto`, and
the operations C has no operator for.
"""

from __future__ import annotations

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Attribute, Operation, SSAValue

from ouroboros.codegen.c_spelling import (
    HELPERS,
    bits_of_real,
    c_type,
    identifier,
    math_name,
    real_from_bits,
    real_number,
    real_type,
    structure_lines,
)
from ouroboros.codegen.helpers import ABSTRACTIONS
from ouroboros.codegen.spelling import INDENT, LOOSEST, NAMED_REALS, PRIMARY, UNARY, decimal
from ouroboros.codegen.tree_writer import TreeWriter
from ouroboros.core.interfaces import CodeEmitter
from ouroboros.core.registry import PluginError, register_emitter
from ouroboros.dialects import clike, cs
from ouroboros.dialects.clike import UNSET
from ouroboros.passes.c.convert import literal
from ouroboros.passes.clike.expressions import is_mask
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.roads import c_road


def spelled(kind: Attribute) -> str:
    """How C writes a type."""
    if isinstance(kind, clike.IntType):
        return c_type(kind.bits.data, bool(kind.signed.data))
    if isinstance(kind, clike.FloatType):
        return real_type(kind.width.data)
    if isinstance(kind, clike.PointerType):
        if isinstance(kind.pointee, clike.FunctionType):
            return declared(kind, "")
        inner = spelled(kind.pointee)
        return f"{inner}*" if inner.endswith("*") else f"{inner} *"
    if isinstance(kind, clike.StructType):
        return f"struct {kind.tag.data}"
    if isinstance(kind, clike.NamedType):
        return kind.spelled.data
    if isinstance(kind, clike.ArrayType):
        return f"{spelled(kind.element)}[{kind.count.data}]"
    return "void"


def declared(kind: Attribute, name: str) -> str:
    """`name` declared as a `kind`, from the name outwards as C reads a declaration, so
    that an array of pointers to functions is `uint32_t (*t[3])(uint32_t)`."""
    if isinstance(kind, clike.ArrayType):
        return declared(kind.element, f"{name}[{kind.count.data}]")
    if isinstance(kind, clike.FunctionType):
        taken = ", ".join(spelled(param) for param in kind.params) or "void"
        return declared(kind.returns, f"{name}({taken})")
    if isinstance(kind, clike.PointerType) and isinstance(kind.pointee, clike.FunctionType):
        return declared(kind.pointee, f"(*{name})")
    text = spelled(kind)
    return f"{text}{name}" if text.endswith("*") else f"{text} {name}"


def real_constant(value: int, bits: int) -> str:
    """The floating-point number whose bits are `value`."""
    digits = decimal(value, bits)
    if digits is None:
        return real_from_bits(hex(value), bits)
    return real_number(digits, bits)


class CWriter(TreeWriter):
    speaks = "c"
    fixed = "static const"

    def identifier(self, name: str) -> str:
        return identifier(name)

    def declared(self, kind: Attribute, name: str) -> str:
        return declared(kind, name)

    def abstraction(self, name: str) -> str:
        """The name of an abstraction the listing defines: in capitals where the program
        has something else by it."""
        return name.upper() if name in ABSTRACTIONS and self.taken(name) else name

    def through(self, value: SSAValue) -> str:
        kind = value.type
        if isinstance(kind, clike.PointerType) and isinstance(kind.pointee, clike.FunctionType):
            # A pointer to a function is called as it is.
            return self.wrap(value, PRIMARY)
        return f"(*{self.wrap(value, UNARY)})"

    def constant(self, op: clike.ConstOp) -> str:
        value, kind = op.value.data, op.result.type
        if kind == clike.BOOL:
            return "true" if value else "false"
        if isinstance(kind, clike.FloatType):
            return real_constant(value, kind.width.data)
        # A mask reads best in hexadecimal.
        return literal(value, kind, is_mask(op))

    def heading(self) -> list[str]:
        ops = self.function.body.block.ops
        parameters = [
            declared(clike.held(op.result), op.sym_name.data)
            for op in ops
            if isinstance(op, clike.ParamOp)
        ]
        name = identifier(self.function.sym_name.data)
        taken = ", ".join(parameters) or "void"
        return [f"{spelled(self.function.returns)} {name}({taken})", "{"]

    def opening(self) -> list[str]:
        """What the function reads that was in a register or on the stack when it was
        entered and is no parameter, each declared once."""
        unset = {
            op.text.data: clike.held(op.result)
            for op in self.function.walk()
            if isinstance(op, clike.NameOp)
            and op.address is None
            and op.text.data.startswith(UNSET)
        }
        return [f"{declared(kind, text)};" for text, kind in unset.items()]

    # Expressions and places

    def e_cast(self, op: clike.CastOp) -> tuple[str, int]:
        if op.implicit is not None:
            return self.expression(op.operand)
        return f"({spelled(op.result.type)}){self.wrap(op.operand, UNARY)}", UNARY

    def e_addr(self, op: clike.AddrOp) -> tuple[str, int]:
        return f"&{self.wrap_place(op.place, UNARY)}", UNARY

    def e_intrinsic(self, op: clike.IntrinsicOp) -> tuple[str, int]:
        """An operation C has no operator for: by the name `math.h` has for it, where it is
        one on floating-point numbers, or else by p-code's."""
        name, given = op.callee.data, op.arguments[0].type if op.arguments else None
        arguments = self.listed(op.arguments)
        if name == "FROM_BITS" and isinstance(op.result.type, clike.FloatType):
            return real_from_bits(arguments, op.result.type.width.data), PRIMARY
        if isinstance(given, clike.FloatType):
            if name == "TO_BITS":
                return bits_of_real(arguments, given.width.data), PRIMARY
            name = math_name(NAMED_REALS.get(name, name), given.width.data)
        elif isinstance(given, clike.IntType) and name in HELPERS:
            name = f"{HELPERS[name]}{given.bits.data}"
        return f"{name}({arguments})", PRIMARY

    def e_swap(self, op: cs.SwapOp) -> tuple[str, int]:
        places = ", ".join(self.place(value)[0] for value in (op.first, op.second))
        return f"{self.abstraction('swap')}({places})", PRIMARY

    def p_deref(self, op: clike.DerefOp) -> tuple[str, int]:
        return f"*{self.wrap(op.pointer, UNARY)}", UNARY

    def p_member(self, op: clike.MemberOp) -> tuple[str, int]:
        base = op.base.owner
        if isinstance(base, clike.DerefOp):
            return f"{self.wrap(base.pointer, PRIMARY)}->{op.field.data}", PRIMARY
        return super().p_member(op)

    def p_compound(self, op: clike.CompoundOp) -> tuple[str, int]:
        kind = spelled(clike.held(op.result))
        return f"({kind}){{{self.wrap(op.value, LOOSEST)}}}", PRIMARY

    # Statements

    def s_goto(self, op: clike.GotoOp) -> None:
        value = clike.expression_of(op.value)
        goal = op.label.data if value is None else f"*{self.wrap(value, UNARY)}"
        self.line(f"goto {goal};")

    def s_label(self, op: clike.LabelOp) -> None:
        # Before C23 a label stands before a statement, which a declaration is not.
        alone = op.next_op is None or isinstance(op.next_op, clike.LocalOp)
        self.lines.append(INDENT * (self.depth - 1) + f"{op.label.data}:{';' * alone}")


class CxxWriter(CWriter):
    """C++, where it must differ from C: memory is reached through named casts."""

    speaks = "c++"

    def e_cast(self, op: clike.CastOp) -> tuple[str, int]:
        kind = op.result.type
        if op.implicit is not None or not isinstance(kind, clike.PointerType):
            return super().e_cast(op)
        return f"reinterpret_cast<{spelled(kind)}>({self.wrap(op.operand, LOOSEST)})", PRIMARY

    def abstraction(self, name: str) -> str:
        return "std::swap" if name == "swap" else super().abstraction(name)

    def s_local(self, op: clike.LocalOp) -> None:
        """A declaration, without its value where a `goto` passes it, which C++ forbids: that
        is set after it."""
        if op.init.blocks and passed(op):
            self.line(f"{declared(clike.held(op.result), op.sym_name.data)};")
            self.line(f"{op.sym_name.data} = {self.loose(op.init)};")
        else:
            super().s_local(op)


def passed(statement: Operation) -> bool:
    """Whether a `goto` before a statement goes on to a label after it in its block."""
    block = statement.parent_block()
    ops = [] if block is None else list(block.ops)
    at = ops.index(statement)
    labels = {op.label for op in ops[at:] if isinstance(op, clike.LabelOp)}
    before = (op for earlier in ops[:at] for op in earlier.walk()) if labels else ()
    return any(isinstance(op, clike.GotoOp) and op.label in labels for op in before)


class TreePrinter(CodeEmitter):
    """Prints a function from the `clike` dialect."""

    reads = ("high",)
    writer: type[CWriter] = CWriter

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        functions = [op for op in module.ops if isinstance(op, clike.FuncOp)]
        if not functions:
            raise PluginError(
                "the high-level printer prints what the pass `to_clike` raises; "
                "`ouro decompile --high` runs it"
            )
        program = context.analysis.program

        def taken(name: str) -> bool:
            return (program.function_named(name) or program.symbol_named(name)) is not None

        why = context.notes.get("structured", "")
        # The function stands last, after those that were taken out of it.
        function, *parts = (self.writer(op, context.version, taken, why).text() for op in functions)
        structures = "\n".join([*structure_lines(context.notes), ""])
        return structures + "\n".join([*(f"static {part}" for part in parts), function])


@register_emitter
class CHighPrinter(TreePrinter):
    """C from the `clike` dialect."""

    name = "c-high"
    language = "c"
    level = "high"
    road = c_road(cplusplus=False, abstract=False)


@register_emitter
class CxxHighPrinter(TreePrinter):
    """C++ from the `clike` dialect: memory is reached through named casts."""

    name = "c++-high"
    language = "c++"
    level = "high"
    road = c_road(cplusplus=True, abstract=False)
    writer = CxxWriter


@register_emitter
class CAbstractPrinter(TreePrinter):
    """C from the `clike` dialect with the abstractions of `cs` found in it: `max(a, b)`,
    `rotl32(x, n)`, `swap(a, b)`."""

    name = "c-abstract"
    language = "c"
    level = "abstract"
    road = c_road(cplusplus=False, abstract=True)


@register_emitter
class CxxAbstractPrinter(TreePrinter):
    """C++ from the `clike` dialect with the abstractions of `cs` found in it, by the
    standard library's name where the version asked for has one: `std::max(a, b)`,
    `std::rotl(x, n)` from C++20, `std::swap(a, b)`."""

    name = "c++-abstract"
    language = "c++"
    level = "abstract"
    road = c_road(cplusplus=True, abstract=True)
    writer = CxxWriter
