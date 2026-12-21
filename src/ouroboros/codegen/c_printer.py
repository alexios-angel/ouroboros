"""Prints a function's IR as C: the spelling `Printer` leaves to its language."""

from __future__ import annotations

from collections.abc import Sequence

from xdsl.dialects import cf, scf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.codegen.printer import INDENT, LOOSEST, PRIMARY, UNARY, Printer, quote
from ouroboros.core.languages import Target
from ouroboros.core.registry import register_emitter
from ouroboros.passes.context import FunctionContext


def c_type(bits: int, signed: bool = False) -> str:
    if bits == 1:
        return "bool"
    if bits == 128:
        return "__int128" if signed else "unsigned __int128"
    return f"{'' if signed else 'u'}int{bits}_t"


def thread_local(target: Target) -> str:
    """The word that gives each thread its own copy of a variable.

    C99 has none of its own, so the compilers' word is used there.
    """
    if target.language == "c++" or target.at_least("c23"):
        return "thread_local"
    return "_Thread_local" if target.at_least("c11") else "__thread"


def structure_lines(layouts: dict[str, list[tuple[int, int]]]) -> list[str]:
    """The declarations of structures, from the offset and width of each field."""
    out = []
    for name, layout in sorted(layouts.items()):
        out += [f"struct {name} {{", *field_lines(layout), "};", ""]
    return out


def field_lines(layout: list[tuple[int, int]]) -> list[str]:
    out = []
    end = 0
    for offset, width in layout:
        if offset > end:
            # Bytes nothing here reads; they keep the next field in its place.
            out.append(f"{INDENT}uint8_t pad_{end:x}[{offset - end}];")
        # A field of no width is where the structure ends: an element of an array.
        if width:
            out.append(f"{INDENT}{c_type(8 * width)} field_{offset:x};")
        end = offset + width
    return out


class CSyntax(Printer):
    """C. The one place a version shows is `thread_local` above."""

    speaks = "c"
    # Whether `x++` and a `for` with a start, a test and a step exist.
    increments = True
    counted_loops = True
    forever = "while (1) {"
    open_do = "do {"

    def kind(self, bits: int, signed: bool = False) -> str:
        """The type of a whole number of `bits` bits."""
        return c_type(bits, signed)

    def array(self, size: int) -> str:
        """The type of `size` bytes kept together."""
        return f"uint8_t[{size}]"

    def cast(self, kind: str, text: str) -> tuple[str, int]:
        """`text`, which binds at least as tightly as a unary operator, read as `kind`."""
        return f"({kind}){text}", UNARY

    def deref(self, kind: str, text: str) -> tuple[str, int]:
        """The `kind` at the address `text`."""
        return f"*({kind} *){text}", UNARY

    def element(self, kind: str, base: str, index: str) -> tuple[str, int]:
        """The `index`th `kind` counted from the address `base`."""
        return f"(({kind} *){base})[{index}]", PRIMARY

    def member(self, base: str, field: str) -> str:
        """A field of the structure the pointer `base` points at."""
        return f"{base}->{field}"

    def address(self, text: str) -> tuple[str, int]:
        return f"&{text}", UNARY

    def invert(self, text: str) -> str:
        """Every bit of `text` flipped."""
        return f"~{text}"

    def negate(self, text: str) -> str:
        return f"-{text}"

    def string(self, text: str) -> str:
        return quote(text)

    def indirect(self, text: str, count: int) -> str:
        """The address `text` as something that can be called with `count` arguments."""
        return f"(*(code *){text})"

    def expected(self, kind: str, text: str) -> str:
        """A place holding `text` that a compare-and-exchange can write to."""
        return f"&({kind}){{{text}}}"

    def truth(self, value: SSAValue, text: str, level: int, negate: bool) -> tuple[str, int]:
        """`text` as the condition of a test, the other way round when `negate` is set."""
        if negate:
            return (f"!({text})" if level > UNARY else f"!{text}"), UNARY
        return text, level

    def open_if(self, test: str) -> str:
        return f"if ({test}) {{"

    def break_if(self, test: str) -> str:
        return f"if ({test}) break;"

    def open_while(self, test: str) -> str:
        return f"while ({test}) {{"

    def close_do(self, test: str) -> list[str]:
        """The lines that end a loop which tests after it works."""
        return [f"}} while ({test});"]

    def computed_jump(self, text: str) -> str:
        return f"goto *{text};"

    def parameter(self, kind: str, name: str) -> str:
        return f"{kind}{'' if kind.endswith('*') else ' '}{name}"

    def structure_pointer(self, name: str) -> str:
        return f"struct {name} *"

    def heading(self, returned: str | None, name: str, parameters: list[str]) -> list[str]:
        """The lines that open the function."""
        return [f"{returned or 'void'} {name}({', '.join(parameters) or 'void'})", "{"]

    def declaration(self, name: str, declared: str) -> str:
        """The line that declares a local variable."""
        if "[" in declared:
            base, _, extent = declared.partition("[")
            return f"{base} {name}[{extent};"
        return f"{declared} {name};"

    def switch(self, op: scf.IndexSwitchOp) -> None:
        self.line(f"switch ({self.wrap(op.arg, LOOSEST)}) {{")
        for value, region in zip(op.cases.get_values(), op.case_regions, strict=True):
            self.line(f"case {value}:")
            self.lines += self.nested(region, op.results)
            self.line(INDENT + "break;")
        default = self.nested(op.default_region, op.results)
        if default:
            self.line("default:")
            self.lines += default
        self.line("}")

    # Unstructured control flow

    def label(self, block: Block) -> str:
        if block not in self.labels:
            self.labels[block] = f"L{len(self.labels) + 1}"
        return self.labels[block]

    def go(self, block: Block, values: Sequence[SSAValue]) -> None:
        self.copies(list(zip(block.args, values, strict=True)))
        self.line(f"goto {self.label(block)};")

    def jump(self, op: Operation) -> None:
        if isinstance(op, cf.BranchOp):
            self.go(op.successor, op.arguments)
        elif isinstance(op, cf.ConditionalBranchOp):
            self.line(self.open_if(self.condition(op.cond)[0]))
            self.depth += 1
            self.go(op.then_block, op.then_arguments)
            self.depth -= 1
            self.line("} else {")
            self.depth += 1
            self.go(op.else_block, op.else_arguments)
            self.depth -= 1
            self.line("}")
        elif isinstance(op, cf.SwitchOp):
            self.line(f"switch ({self.wrap(op.flag, LOOSEST)}) {{")
            taken = 0
            values = op.case_values.get_values() if op.case_values is not None else ()
            sizes = op.case_operand_segments.get_values() if op.case_values is not None else ()
            for value, block, size in zip(values, op.case_blocks, sizes, strict=True):
                self.line(f"case {value}:")
                self.depth += 1
                self.go(block, op.case_operands[taken : taken + size])
                self.depth -= 1
                taken += size
            self.line("default:")
            self.depth += 1
            self.go(op.default_block, op.default_operands)
            self.depth -= 1
            self.line("}")

    def blocks(self, region: Region) -> None:
        for index, block in enumerate(region.blocks):
            if index:
                self.lines.append(INDENT * (self.depth - 1) + f"{self.label(block)}:")
            self.body(block)

    def structures(self) -> list[str]:
        """The declarations of the structures this function's parameters point at."""
        return structure_lines(self.context.notes.get("structures", {}))


class CxxSyntax(CSyntax):
    """C++, where it must differ from C: memory is reached through named casts.

    A cast between numbers stays in C's spelling, which C++ also reads; the
    printer does not know there whether a pointer is involved, and
    `static_cast` would be wrong when one is.
    """

    speaks = "c++"

    def deref(self, kind: str, text: str) -> tuple[str, int]:
        return f"*reinterpret_cast<{kind} *>({text})", UNARY

    def element(self, kind: str, base: str, index: str) -> tuple[str, int]:
        return f"reinterpret_cast<{kind} *>({base})[{index}]", PRIMARY

    def indirect(self, text: str, count: int) -> str:
        return f"(*reinterpret_cast<code *>({text}))"


@register_emitter
class CxxPrinter:
    name = "c++"
    reads = ("high",)

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return CxxSyntax(module, context).emit()


@register_emitter
class CPrinter:
    name = "c"
    reads = ("high",)

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return CSyntax(module, context).emit()
