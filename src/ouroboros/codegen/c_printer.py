"""Prints a function's IR as C: the spelling `Printer` leaves to its language."""

from __future__ import annotations

from collections.abc import Container, Sequence
from typing import Any

from xdsl.dialects import cf, scf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.abi.libraries import Function
from ouroboros.codegen.elements import settled
from ouroboros.codegen.names import RESERVED
from ouroboros.codegen.printer import (
    INDENT,
    LOOSEST,
    PRIMARY,
    UNARY,
    Pointer,
    Printer,
    number,
    quote,
)
from ouroboros.core.languages import Target
from ouroboros.core.registry import register_emitter
from ouroboros.dialects import high
from ouroboros.dialects.pcode import InputOp, constant
from ouroboros.passes.context import FunctionContext

# What the listing calls the operations C has no sign for, with the width after it.
HELPERS = {
    "INT_CARRY": "carry", "INT_SCARRY": "scarry", "INT_SBORROW": "sborrow",
    "POPCOUNT": "popcount", "LZCOUNT": "lzcount",
}  # fmt: skip


# How many bits wide the whole numbers are that C has types for.
WIDTHS = (8, 16, 32, 64, 128)
# How the names begin of what was in a register or on the stack when the function was
# entered and is no parameter: a variable nothing was put in.
UNSET = ("in_", "stack_", "uninit_")
# The types C's standard gives what `main` is passed. A compiler takes no others.
OF_MAIN = {"param_1": "int", "param_2": "char **", "param_3": "char **"}


def c_type(bits: int, signed: bool = False) -> str:
    if bits == 1:
        return "bool"
    # A number of any other width is kept in the next wider one C has.
    bits = next((width for width in WIDTHS if width >= bits), bits)
    return f"{'' if signed else 'u'}int{bits}_t"


def c_literal(value: int, bits: int, signed: bool = False) -> str:
    """A whole number of `bits` bits as C writes it. C takes the digits of a constant for
    a number no wider than they need, and hexadecimal ones for an unsigned one."""
    value &= (1 << bits) - 1
    if signed and value >> (bits - 1):
        under = (1 << bits) - value
        if value << 1 == 1 << bits and bits in (32, 64):
            return f"INT{bits}_MIN"
        # A minus sign before an unsigned constant would leave it a large number.
        return f"-{number(under, bits)}{'LL' if under >> 31 and bits > 32 else ''}"
    if value >> 64:
        high, low = number(value >> 64, 64), number(value & (1 << 64) - 1, 64)
        return f"((uint128_t){high} << 64 | {low})"
    return number(value, bits)


def identifier(name: str) -> str:
    """A name as C can write it: the one the program gives, with what C has no letter for
    left out."""
    made = "".join(char if char.isalnum() or char == "_" else "_" for char in name)
    return f"{made}_" if made in RESERVED else f"_{made}" if made[:1].isdigit() else made


REAL_TYPES = {32: "float", 64: "double", 80: "long double"}
# What ends a constant, or the name of a function of `math.h`, of each such type.
REAL_ENDS = {32: "f", 64: "", 80: "l"}


def real_type(bits: int) -> str:
    return REAL_TYPES.get(bits, f"_Float{bits}")


def real_from_bits(text: str, bits: int) -> str:
    """The number whose bits a whole number holds. C has no word for it: a reader who
    wants to compile the output defines these, by a `union` or by `memcpy`."""
    return f"as_{real_type(bits).replace(' ', '_')}({text})"


def bits_of_real(text: str, bits: int) -> str:
    return f"as_uint{bits}({text})"


def math_name(name: str, bits: int) -> str:
    """A function of `math.h` for numbers of `bits` bits; `isnan` is one macro for all."""
    return name if name == "isnan" else f"{name}{REAL_ENDS.get(bits, '')}"


def real_number(digits: str, bits: int) -> str:
    """A constant of `bits` bits. The letter of the widest is a capital, as a small one
    looks like a digit."""
    return f"{digits}{REAL_ENDS.get(bits, '').replace('l', 'L')}"


def thread_local(target: Target) -> str:
    """The word that gives each thread its own copy of a variable.

    C99 has none of its own, so the compilers' word is used there.
    """
    if target.language == "c++" or target.at_least("c23"):
        return "thread_local"
    return "_Thread_local" if target.at_least("c11") else "__thread"


def structure_lines(notes: dict[str, Any]) -> list[str]:
    """The declarations of the structures in a function's notes, from the offset and
    width of each field, and which of them hold floating-point numbers."""
    out = []
    for name, layout in sorted(notes.get("structures", {}).items()):
        reals = notes.get("real_fields", {}).get(name, ())
        out += [f"struct {name} {{", *field_lines(layout, reals), "};", ""]
    return out


def field_lines(layout: list[tuple[int, int]], reals: Container[int] = ()) -> list[str]:
    out = []
    end = 0
    for offset, width in layout:
        if offset > end:
            # Bytes nothing here reads; they keep the next field in its place.
            out.append(f"{INDENT}uint8_t pad_{end:x}[{offset - end}];")
        # A field of no width is where the structure ends: an element of an array.
        if width:
            kind = real_type(8 * width) if offset in reals else c_type(8 * width)
            out.append(f"{INDENT}{kind} field_{offset:x};")
        end = offset + width
    return out


class CSyntax(Printer):
    """C. The one place a version shows is `thread_local` above."""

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
