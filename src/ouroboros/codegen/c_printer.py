"""Prints a function's IR as C: the spelling `Printer` leaves to its language."""

from __future__ import annotations

from collections.abc import Sequence

from xdsl.dialects import cf, scf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.abi.libraries import Function
from ouroboros.codegen.c_spelling import (
    HELPERS,
    bits_of_real,
    c_literal,
    c_type,
    identifier,
    math_name,
    real_from_bits,
    real_number,
    real_type,
    structure_lines,
)
from ouroboros.codegen.elements import settled
from ouroboros.codegen.expression_printer import Pointer
from ouroboros.codegen.printer import Printer
from ouroboros.codegen.spelling import INDENT, LOOSEST, PRIMARY, UNARY, quote
from ouroboros.core.interfaces import CodeEmitter
from ouroboros.core.registry import register_emitter
from ouroboros.dialects import high
from ouroboros.dialects.clike import UNSET
from ouroboros.dialects.pcode import InputOp, constant
from ouroboros.passes.context import FunctionContext

# The types C's standard gives what `main` is passed. A compiler takes no others.
OF_MAIN = {"param_1": "int", "param_2": "char **", "param_3": "char **"}


class CSyntax(Printer):
    """C. The one place a version shows is `thread_local` (`c_spelling.py`)."""

    speaks = "c"
    # Whether `x++` and a `for` with a start, a test and a step exist.
    increments = True
    counted_loops = True
    keeps_sign = False
    forever = "while (1) {"
    open_do = "do {"

    def kind(self, bits: int, signed: bool = False) -> str:
        """The type of a whole number of `bits` bits."""
        return c_type(bits, signed)

    def real_kind(self, bits: int) -> str:
        return real_type(bits)

    def real_number(self, digits: str, bits: int) -> str:
        return real_number(digits, bits)

    def from_bits(self, text: str, bits: int) -> str:
        return real_from_bits(text, bits)

    def to_bits(self, text: str, bits: int) -> str:
        return bits_of_real(text, bits)

    def real_call(self, name: str, bits: int, arguments: list[str]) -> str:
        return f"{math_name(name, bits)}({', '.join(arguments)})"

    def array(self, size: int) -> str:
        """The type of `size` bytes kept together."""
        return f"uint8_t[{size}]"

    def settle(self) -> None:
        """Give each local array the type of element the function reads and writes in it."""
        sizes = {
            name: int(declared.partition("[")[2][:-1])
            for name, declared in self.declared.items()
            if "[" in declared
        }
        if not sizes:
            return
        text, kinds = settled("\n".join(self.lines), sizes)
        self.lines = text.split("\n")
        for name, (kind, count) in kinds.items():
            self.declared[name] = f"{kind}[{count}]" if count else kind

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
        return Pointer(f"&{text}"), UNARY

    def array_start(self, name: str) -> str:
        return Pointer(name)

    def spelled(self, name: str) -> str:
        return identifier(name)

    def function_name(self, name: str) -> str:
        return Pointer(identifier(name))

    def literal(self, value: int, bits: int, signed: bool = False) -> str:
        return c_literal(value, bits, signed)

    def shifted(self, text: str, bits: int) -> str:
        """The constant `text` as a number of `bits` bits, to be shifted."""
        return self.cast(self.kind(bits), text)[0] if bits > 32 else text

    def wrapped(self, text: str, level: int, bits: int) -> tuple[str, int]:
        """C works out what is narrower than an `int` as an `int`, which loses nothing."""
        return self.cast(self.kind(bits), f"({text})") if bits < 32 else (text, level)

    def operation(self, name: str, bits: int) -> str:
        """The function the listing defines for an operation C has no sign for."""
        return f"{HELPERS.get(name, name.lower())}{bits}"

    def passed(self, value: SSAValue, index: int, described: Function | None) -> str:
        """An argument, as the type the function's header gives it where C does not make it
        that by itself: a pointer."""
        if described is None:
            return self.wrap(value, LOOSEST)
        if index >= len(described.parameters):
            return self.located(value, LOOSEST)
        (kind, _), form = described.parameters[index], described.takes[index][:1]
        if form and form != "p":
            return self.wrap(value, LOOSEST)
        text, owner = self.located(value), value.owner
        if constant(value) == 0 or (isinstance(owner, high.SymbolOp) and owner.text):
            return text
        kind = kind.removeprefix("const ")
        if form and not kind.endswith("*") and "(" not in kind:
            # A list of arguments that vary.
            kind = "void *"
        bare = kind == "void *" and isinstance(text, Pointer)
        return text if bare else self.cast(kind, text)[0]

    def given_back(self, text: str, described: Function) -> str:
        """A result is a pointer where the header says so, or where it names a type that
        may be one."""
        return text if described.gives[:1] not in ("p", "") else Pointer(text)

    def invert(self, text: str) -> str:
        """Every bit of `text` flipped."""
        return f"~{text}"

    def negate(self, text: str) -> str:
        # Two minus signs together would be read as a decrement.
        return f"-({text})" if text[0] == "-" else f"-{text}"

    def string(self, text: str) -> str:
        return quote(text)

    def indirect(self, text: str, returned: str | None, taken: list[str]) -> str:
        """The address `text` as a pointer to a function of these types."""
        return f"(({returned or 'void'} (*)({', '.join(taken) or 'void'})){text})"

    def atomic(self, kind: str, text: str) -> str:
        return f"(_Atomic {kind} *){text}"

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
        return f"goto *(void *){text};"

    @property
    def is_main(self) -> bool:
        return self.function.sym_name.data == "main"

    def find_signs(self, ops: Sequence[Operation]) -> None:
        super().find_signs(ops)
        first = self.context.notes.get("parameters", [])[:1]
        if self.is_main and first:
            self.signed_keys.add(("input", *first[0][:2]))

    def input_name(self, op: InputOp) -> tuple[str, int]:
        name, level = super().input_name(op)
        if name.startswith(UNSET):
            kind = self.real_kind if self.gives_real(op) else self.kind
            self.declared.setdefault(name, kind(8 * op.varnode.key[2]))
        shaped = self.context.notes.get("parameter_structures", {})
        pointer = name in {f"param_{index + 1}" for index in shaped} or (
            self.is_main and OF_MAIN.get(name, "").endswith("*")
        )
        return Pointer(name) if pointer and level == PRIMARY else name, level

    def parameter(self, kind: str, name: str) -> str:
        # ponytail: a `main` that reads all 64 bits of its first register keeps them, and
        # only gcc takes it. None was seen.
        wide = name == "param_1" and self.parameters.get(0, (name, 0))[1] > 32
        kind = OF_MAIN.get(name, kind) if self.is_main and not wide else kind
        return f"{kind}{'' if kind.endswith('*') else ' '}{name}"

    def structure_pointer(self, name: str) -> str:
        return f"struct {name} *"

    def heading(self, returned: str | None, name: str, parameters: list[str]) -> list[str]:
        """The lines that open the function."""
        name = identifier(name)
        returned = "int" if self.is_main else returned or "void"
        return [f"{returned} {name}({', '.join(parameters) or 'void'})", "{"]

    def leave(self) -> str:
        # A program ends with a number, whether or not `main` gives one.
        return "return 0;" if self.is_main else super().leave()

    def declaration(self, name: str, declared: str) -> str:
        """The line that declares a local variable."""
        if "[" in declared:
            base, _, extent = declared.partition("[")
            return f"{base} {name}[{extent};"
        return f"{declared} {name};"

    def switch(self, op: scf.IndexSwitchOp) -> None:
        text, numbers = self.cases(op)
        self.line(f"switch ({text}) {{")
        for value, region in zip(numbers, op.case_regions, strict=True):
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
            text, numbers = self.cases(op)
            self.line(f"switch ({text}) {{")
            taken = 0
            sizes = op.case_operand_segments.get_values() if op.case_values is not None else ()
            for value, block, size in zip(numbers, op.case_blocks, sizes, strict=True):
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
        return structure_lines(self.context.notes)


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

    def indirect(self, text: str, returned: str | None, taken: list[str]) -> str:
        kind = f"{returned or 'void'} (*)({', '.join(taken)})"
        return f"reinterpret_cast<{kind}>({text})"


@register_emitter
class CxxPrinter(CodeEmitter):
    name = "c++"
    reads = ("high",)
    language = "c++"

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return CxxSyntax(module, context).emit()


@register_emitter
class CPrinter(CodeEmitter):
    name = "c"
    reads = ("high",)
    language = "c"

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return CSyntax(module, context).emit()
