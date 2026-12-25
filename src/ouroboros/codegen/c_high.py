"""Prints the `c` dialect as C or C++: the output of `ouro decompile --high`; and with
the abstractions of the `cs` dialect in it, of `ouro decompile --abstract`.

The function was raised to C's syntax tree by the pass `c` and made to read better by
the passes over it, so what is left here is spelling: types, brackets where precedence
needs them, indentation, and an abstraction's name in the language and version asked for.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.codegen.c_printer import (
    HELPERS,
    REAL_ENDS,
    UNSET,
    bits_of_real,
    c_type,
    identifier,
    math_name,
    real_from_bits,
    real_type,
    structure_lines,
)
from ouroboros.codegen.helpers import ABSTRACTIONS
from ouroboros.codegen.printer import (
    AND,
    EQUALITY,
    INDENT,
    LEVEL_OF,
    LOGIC_OR,
    LOOSEST,
    NAMED_REALS,
    OR,
    PRIMARY,
    RELATION,
    SHIFT,
    UNARY,
    UNDEFINED,
    XOR,
    decimal,
    quote,
)
from ouroboros.core.languages import Target
from ouroboros.core.registry import PluginError, register_emitter
from ouroboros.dialects import c, cs
from ouroboros.passes.c_convert import is_mask, literal
from ouroboros.passes.context import FunctionContext

SELECT = LOGIC_OR + 1
ASSIGN = SELECT + 1
BITWISE = (SHIFT, AND, XOR, OR)


def spelled(kind: Attribute) -> str:
    """How C writes a type."""
    if isinstance(kind, c.IntType):
        return c_type(kind.bits.data, bool(kind.signed.data))
    if isinstance(kind, c.FloatType):
        return real_type(kind.width.data)
    if isinstance(kind, c.PointerType):
        if isinstance(kind.pointee, c.FunctionType):
            return declared(kind, "")
        inner = spelled(kind.pointee)
        return f"{inner}*" if inner.endswith("*") else f"{inner} *"
    if isinstance(kind, c.StructType):
        return f"struct {kind.tag.data}"
    if isinstance(kind, c.NamedType):
        return kind.spelled.data
    if isinstance(kind, c.ArrayType):
        return f"{spelled(kind.element)}[{kind.count.data}]"
    return "void"


def named(op: c.NameOp) -> str:
    """A name, as C can write it where the program gave it."""
    return op.text.data if op.address is None else identifier(op.text.data)


def real_constant(value: int, bits: int) -> str:
    """The floating-point number whose bits are `value`."""
    digits = decimal(value, bits)
    if digits is None:
        return real_from_bits(hex(value), bits)
    return f"{digits}{REAL_ENDS.get(bits, '')}"


def intrinsic(op: c.IntrinsicOp, arguments: list[str]) -> str:
    """An operation C has no operator for: by the name `math.h` has for it, where it is
    one on floating-point numbers, or else by p-code's."""
    name, given = op.callee.data, op.arguments[0].type if op.arguments else None
    if name == "FROM_BITS" and isinstance(op.result.type, c.FloatType):
        return real_from_bits(arguments[0], op.result.type.width.data)
    if isinstance(given, c.FloatType):
        if name == "TO_BITS":
            return bits_of_real(arguments[0], given.width.data)
        name = math_name(NAMED_REALS.get(name, name), given.width.data)
    elif isinstance(given, c.IntType) and name in HELPERS:
        name = f"{HELPERS[name]}{given.bits.data}"
    return f"{name}({', '.join(arguments)})"


def declared(kind: Attribute, name: str) -> str:
    """`name` declared as a `kind`, from the name outwards as C reads a declaration, so
    that an array of pointers to functions is `uint32_t (*t[3])(uint32_t)`."""
    if isinstance(kind, c.ArrayType):
        return declared(kind.element, f"{name}[{kind.count.data}]")
    if isinstance(kind, c.FunctionType):
        taken = ", ".join(spelled(param) for param in kind.params) or "void"
        return declared(kind.returns, f"{name}({taken})")
    if isinstance(kind, c.PointerType) and isinstance(kind.pointee, c.FunctionType):
        return declared(kind.pointee, f"(*{name})")
    text = spelled(kind)
    return f"{text}{name}" if text.endswith("*") else f"{text} {name}"


def declares(op: Operation) -> bool:
    """Whether a statement only declares: a parameter, a variable with no first value, or an
    array, which starts as a constant where it starts as anything."""
    if not isinstance(op, c.LocalOp):
        return isinstance(op, c.ParamOp)
    return not op.init.blocks or isinstance(c.held(op.result), c.ArrayType)


def passed(statement: Operation) -> bool:
    """Whether a `goto` before a statement goes on to a label after it in its block."""
    block = statement.parent_block()
    ops = [] if block is None else list(block.ops)
    at = ops.index(statement)
    labels = {op.label for op in ops[at:] if isinstance(op, c.LabelOp)}
    before = (op for earlier in ops[:at] for op in earlier.walk()) if labels else ()
    return any(isinstance(op, c.GotoOp) and op.label in labels for op in before)


class Writer:
    """Writes one raised function as text."""

    def __init__(
        self,
        function: c.FuncOp,
        cplusplus: bool,
        version: str = "",
        taken: Callable[[str], bool] = lambda name: False,
        unstructured: str = "",
    ) -> None:
        self.function = function
        self.cplusplus = cplusplus
        # Why the function has a `goto`, where it has one.
        self.unstructured = unstructured or "a jump leaves several loops or passes what comes next"
        # Whether the program has something of its own by a name.
        self.taken = taken
        self.target = Target.of("c++" if cplusplus else "c", version)
        self.lines: list[str] = []
        self.depth = 1

    # Expressions

    def wrap(self, value: SSAValue, level: int) -> str:
        text, own = self.expression(value)
        return f"({text})" if own > level else text

    def loose(self, region: Region) -> str:
        """The expression of a region, or nothing for an empty one."""
        value = c.expression_of(region)
        return "" if value is None else self.wrap(value, LOOSEST)

    def expression(self, value: SSAValue) -> tuple[str, int]:
        """The text of a value and the precedence level of its outermost operator."""
        op = value.owner
        if isinstance(op, c.ReadOp):
            return self.place(op.place)
        if isinstance(op, c.BinaryOp):
            return self.binary(op)
        if isinstance(op, c.CastOp):
            return self.cast(op)
        if isinstance(op, c.ConstOp):
            text = self.constant(op)
            negative = text[0] == "-" and isinstance(op.result.type, c.FloatType)
            return text, UNARY if negative else PRIMARY
        if isinstance(op, c.CallOp | c.IntrinsicOp):
            return self.call(op), PRIMARY
        if isinstance(op, c.UnaryOp):
            text = self.wrap(op.operand, UNARY)
            symbol = op.op.data
            # Two minus signs together would be read as a decrement.
            return f"{symbol}({text})" if symbol == text[:1] == "-" else symbol + text, UNARY
        if isinstance(op, c.AddrOp):
            text, level = self.place(op.place)
            return f"&{f'({text})' if level > UNARY else text}", UNARY
        if isinstance(op, c.AssignOp):
            place = self.place(op.place)[0]
            return f"{place} {op.op.data}= {self.wrap(op.value, ASSIGN)}", ASSIGN
        if isinstance(op, c.StepOp):
            place, level = self.place(op.place)
            twice = op.op.data * 2
            if op.post.data:
                # `*p++` would step the pointer.
                return f"({place}){twice}" if level > PRIMARY else place + twice, PRIMARY
            return twice + (f"({place})" if level > UNARY else place), UNARY
        return self.leaf(op)

    def leaf(self, op: Operation | Block) -> tuple[str, int]:
        if isinstance(op, c.SelectOp):
            then = self.wrap(op.then, SELECT)
            otherwise = self.wrap(op.otherwise, SELECT)
            return f"{self.wrap(op.cond, SELECT - 1)} ? {then} : {otherwise}", SELECT
        if isinstance(op, c.NameOp):
            # A named constant may be several joined with `|`.
            text = named(op)
            return text, OR if " | " in text else PRIMARY
        if isinstance(op, c.StringOp):
            return quote(op.text.data), PRIMARY
        if isinstance(op, c.ListOp):
            return f"{{{', '.join(self.wrap(value, LOOSEST) for value in op.elements)}}}", PRIMARY
        if isinstance(op, c.UndefinedOp):
            return UNDEFINED, PRIMARY
        if isinstance(op, cs.ApplyOp):
            first = op.arguments[0].type
            bits = first.bits.data if isinstance(first, c.IntType) else 0
            name = op.row.spelled(self.target, bits, cs.kind_of(op.result.type))
            arguments = ", ".join(self.wrap(value, LOOSEST) for value in op.arguments)
            return f"{self.abstraction(name)}({arguments})", PRIMARY
        if isinstance(op, cs.SwapOp):
            places = ", ".join(self.place(value)[0] for value in (op.first, op.second))
            name = "std::swap" if self.cplusplus else self.abstraction("swap")
            return f"{name}({places})", PRIMARY
        raise PluginError(f"the high-level printer cannot write {getattr(op, 'name', op)}")

    def abstraction(self, name: str) -> str:
        """The name of an abstraction the listing defines: in capitals where the program
        has something else by it."""
        return name.upper() if name in ABSTRACTIONS and self.taken(name) else name

    @staticmethod
    def constant(op: c.ConstOp) -> str:
        value = op.value.data
        kind = op.result.type
        if kind == c.BOOL:
            return "true" if value else "false"
        if isinstance(kind, c.FloatType):
            return real_constant(value, kind.width.data)
        # A mask reads best in hexadecimal.
        return literal(value, kind, is_mask(op))

    def binary(self, op: c.BinaryOp) -> tuple[str, int]:
        symbol = op.op.data
        level = LEVEL_OF[symbol]
        if symbol in ("&&", "||"):
            return f"{self.wrap(op.lhs, level)} {symbol} {self.wrap(op.rhs, level - 1)}", level
        if level in (RELATION, EQUALITY):
            # A comparison of comparisons reads like a chain, which in C it is not.
            return f"{self.wrap(op.lhs, SHIFT)} {symbol} {self.wrap(op.rhs, SHIFT)}", level
        # Bitwise operators and shifts bind in ways people misread, so their
        # operands are bracketed unless they are simple.
        inner = UNARY if level in BITWISE else level
        return f"{self.wrap(op.lhs, inner)} {symbol} {self.wrap(op.rhs, inner - 1)}", level

    def cast(self, op: c.CastOp) -> tuple[str, int]:
        if op.implicit is not None:
            return self.expression(op.operand)
        kind = op.result.type
        if self.cplusplus and isinstance(kind, c.PointerType):
            return f"reinterpret_cast<{spelled(kind)}>({self.wrap(op.operand, LOOSEST)})", PRIMARY
        return f"({spelled(kind)}){self.wrap(op.operand, UNARY)}", UNARY

    def call(self, op: c.CallOp | c.IntrinsicOp) -> str:
        arguments = list(op.arguments)
        if isinstance(op, c.IntrinsicOp):
            return intrinsic(op, [self.wrap(value, LOOSEST) for value in arguments])
        if op.callee is not None:
            name = identifier(op.callee.data)
        elif isinstance(kind := arguments[0].type, c.PointerType) and isinstance(
            kind.pointee, c.FunctionType
        ):
            # A pointer to a function is called as it is.
            name = self.wrap(arguments.pop(0), PRIMARY)
        else:
            name = f"(*{self.wrap(arguments.pop(0), UNARY)})"
        return f"{name}({', '.join(self.wrap(value, LOOSEST) for value in arguments)})"

    def place(self, value: SSAValue) -> tuple[str, int]:
        """The text of a place."""
        op = value.owner
        if isinstance(op, c.ParamOp | c.LocalOp):
            return op.sym_name.data, PRIMARY
        if isinstance(op, c.NameOp):
            return named(op), PRIMARY
        if isinstance(op, c.DerefOp):
            return f"*{self.wrap(op.pointer, UNARY)}", UNARY
        if isinstance(op, c.MemberOp):
            base = op.base.owner
            if isinstance(base, c.DerefOp):
                return f"{self.wrap(base.pointer, PRIMARY)}->{op.field.data}", PRIMARY
            text, level = self.place(op.base)
            return f"{f'({text})' if level > PRIMARY else text}.{op.field.data}", PRIMARY
        if isinstance(op, c.SubscriptOp):
            return f"{self.wrap(op.base, PRIMARY)}[{self.wrap(op.index, LOOSEST)}]", PRIMARY
        if isinstance(op, c.CompoundOp):
            return f"({spelled(c.held(value))}){{{self.wrap(op.value, LOOSEST)}}}", PRIMARY
        raise PluginError(f"the high-level printer cannot write {getattr(op, 'name', op)}")

    # Statements

    def line(self, text: str) -> None:
        self.lines.append(INDENT * self.depth + text)

    def block(self, block: Block) -> None:
        self.depth += 1
        for op in block.ops:
            self.statement(op)
        self.depth -= 1

    def declaration(self, op: c.LocalOp) -> str:
        text = declared(c.held(op.result), op.sym_name.data)
        if op.constant is not None:
            text = f"static const {text}"
        start = c.expression_of(op.init)
        return f"{text};" if start is None else f"{text} = {self.wrap(start, ASSIGN)};"

    def declare(self, op: c.LocalOp) -> None:
        """A declaration, without its value where a `goto` passes it, which C++ forbids: that
        is set after it."""
        if self.cplusplus and op.init.blocks and passed(op):
            self.line(f"{declared(c.held(op.result), op.sym_name.data)};")
            self.line(f"{op.sym_name.data} = {self.loose(op.init)};")
        else:
            self.line(self.declaration(op))

    def jump(self, op: Operation | None) -> str | None:
        """The text of a statement that goes elsewhere: `break;`, `continue;`, a `goto` or a
        `return`."""
        if isinstance(op, c.BreakOp | c.ContinueOp):
            return "break;" if isinstance(op, c.BreakOp) else "continue;"
        if isinstance(op, c.GotoOp):
            label = op.label.data
            return f"goto {label};" if label else f"goto *{self.wrap_region(op.value)};"
        if isinstance(op, c.ReturnOp):
            value = self.loose(op.value)
            return f"return {value};" if value else "return;"
        return None

    def statement(self, op: Operation) -> None:
        jump = self.jump(op)
        if jump is not None:
            self.line(jump)
        elif isinstance(op, c.ExprOp):
            self.line(f"{self.loose(op.value)};")
        elif isinstance(op, c.IfOp):
            self.branch(op)
        elif isinstance(op, c.LocalOp):
            self.declare(op)
        elif isinstance(op, c.WhileOp | c.DoOp | c.ForOp | c.SwitchOp):
            self.loop(op)
        elif isinstance(op, c.LabelOp):
            # Before C23 a label stands before a statement, which a declaration is not.
            alone = op.next_op is None or isinstance(op.next_op, c.LocalOp)
            self.lines.append(INDENT * (self.depth - 1) + f"{op.label.data}:{';' * alone}")
        elif isinstance(op, c.CommentOp):
            self.line(f"/* {op.text.data} */")
        elif not isinstance(op, c.ParamOp):
            raise PluginError(f"the high-level printer cannot write {op.name}")

    def wrap_region(self, region: Region) -> str:
        value = c.expression_of(region)
        assert value is not None
        return self.wrap(value, UNARY)

    def branch(self, op: c.IfOp) -> None:
        then = op.then.block
        otherwise = op.otherwise.block
        jump = self.jump(c.lone(then))
        if otherwise.first_op is None and jump is not None:
            self.line(f"if ({self.loose(op.cond)}) {jump}")
            return
        self.line(f"if ({self.loose(op.cond)}) {{")
        self.block(then)
        while otherwise.first_op is not None:
            chained = c.lone(otherwise)
            if not isinstance(chained, c.IfOp):
                self.line("} else {")
                self.block(otherwise)
                break
            # An `if` alone in an `else` reads as one more arm of a chain.
            self.line(f"}} else if ({self.loose(chained.cond)}) {{")
            self.block(chained.then.block)
            otherwise = chained.otherwise.block
        self.line("}")

    def loop(self, op: c.WhileOp | c.DoOp | c.ForOp | c.SwitchOp) -> None:
        if isinstance(op, c.WhileOp):
            self.line(f"while ({self.loose(op.cond)}) {{")
            self.block(op.body.block)
            self.line("}")
        elif isinstance(op, c.DoOp):
            self.line("do {")
            self.block(op.body.block)
            self.line(f"}} while ({self.loose(op.cond)});")
        elif isinstance(op, c.ForOp):
            self.line(f"for ({self.start(op)}; {self.loose(op.cond)}; {self.loose(op.step)}) {{")
            self.block(op.body.block)
            self.line("}")
        else:
            self.switch(op)

    def start(self, op: c.ForOp) -> str:
        """What a `for` does before its first turn: an expression, or a declaration."""
        first = op.init.block.first_op if op.init.blocks else None
        if isinstance(first, c.LocalOp):
            return self.declaration(first).removesuffix(";")
        return self.loose(op.init)

    def switch(self, op: c.SwitchOp) -> None:
        self.line(f"switch ({self.loose(op.value)}) {{")
        for value, case in zip(op.values.data, op.cases, strict=True):
            self.line(f"case {value.data}:")
            self.case(case.block)
        if op.default.block.first_op is not None:
            self.line("default:")
            self.case(op.default.block)
        self.line("}")

    def case(self, block: Block) -> None:
        """A case's statements; braced when it declares a variable, which a label
        cannot stand right before in C, and a jump to the next label must not cross."""
        if not any(isinstance(op, c.LocalOp) for op in block.ops):
            self.block(block)
            return
        self.line(INDENT + "{")
        self.depth += 1
        self.block(block)
        self.depth -= 1
        self.line(INDENT + "}")

    # The whole function

    def unset(self) -> dict[str, Attribute]:
        """What the function reads that was in a register or on the stack when it was
        entered and is no parameter, each with its type."""
        return {
            op.text.data: c.held(op.result)
            for op in self.function.walk()
            if isinstance(op, c.NameOp) and op.address is None and op.text.data.startswith(UNSET)
        }

    def text(self, notes: dict[str, Any]) -> str:
        body = self.function.body.block
        parameters = [
            declared(c.held(op.result), op.sym_name.data)
            for op in body.ops
            if isinstance(op, c.ParamOp)
        ]
        returns = spelled(self.function.returns)
        name = identifier(self.function.sym_name.data)
        heading = f"{returns} {name}({', '.join(parameters) or 'void'})"
        ops = list(body.ops)
        work = next((i for i, op in enumerate(ops) if not declares(op)), len(ops))
        for text, kind in self.unset().items():
            self.line(f"{declared(kind, text)};")
        for op in ops[:work]:
            self.statement(op)
        if self.lines and work < len(ops):
            # A blank line between the declarations and the work.
            self.lines.append("")
        if any(isinstance(op, c.GotoOp) for op in self.function.walk()):
            self.line(f"/* not structured: {self.unstructured} */")
        for op in ops[work:]:
            self.statement(op)
        return "\n".join([*structure_lines(notes), heading, "{", *self.lines, "}"]) + "\n"


def written(module: ModuleOp, context: FunctionContext, cplusplus: bool) -> str:
    functions = [op for op in module.ops if isinstance(op, c.FuncOp)]
    if not functions:
        raise PluginError(
            "the high-level printer prints what the pass `c` raises; "
            "`ouro decompile --high` runs it"
        )
    program = context.analysis.program

    def taken(name: str) -> bool:
        return (program.function_named(name) or program.symbol_named(name)) is not None

    why = context.notes.get("structured", "")
    # The function stands last, after those that were taken out of it.
    function, *parts = (
        Writer(op, cplusplus, context.version, taken, why).text({}) for op in functions
    )
    structures = "\n".join([*structure_lines(context.notes), ""])
    return structures + "\n".join([*(f"static {part}" for part in parts), function])


@register_emitter
class CHighPrinter:
    """C from the `c` dialect, which the pass `c` raises from `high`."""

    name = "c-high"
    reads = ("high",)

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return written(module, context, cplusplus=False)


@register_emitter
class CxxHighPrinter:
    """C++ from the `c` dialect: memory is reached through named casts."""

    name = "c++-high"
    reads = ("high",)

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return written(module, context, cplusplus=True)


@register_emitter
class CAbstractPrinter:
    """C from the `c` dialect with the abstractions of `cs` found in it: `max(a, b)`,
    `rotl32(x, n)`, `swap(a, b)`."""

    name = "c-abstract"
    reads = ("high",)

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return written(module, context, cplusplus=False)


@register_emitter
class CxxAbstractPrinter:
    """C++ from the `c` dialect with the abstractions of `cs` found in it, by the
    standard library's name where the version asked for has one: `std::max(a, b)`,
    `std::rotl(x, n)` from C++20, `std::swap(a, b)`."""

    name = "c++-abstract"
    reads = ("high",)

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return written(module, context, cplusplus=True)
