"""Prints a function's IR as Rust: the spelling `Printer` leaves to its language.

The output is what the machine code does, written in Rust's syntax: an
`unsafe extern "C" fn` over whole numbers and raw pointers. It is not the Rust
the program may once have been. Rust has no `goto`, so a function that was not
structured is printed as a loop over a `match` on the block to run next.
"""

from __future__ import annotations

from collections.abc import Sequence

from xdsl.dialects import cf, scf
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.codegen.expression_printer import BINARY, is_poison
from ouroboros.codegen.printer import Printer, bits_of
from ouroboros.codegen.spelling import EQUALITY, INDENT, PRIMARY, UNARY, quote
from ouroboros.core.interfaces import CodeEmitter
from ouroboros.core.registry import register_emitter
from ouroboros.dialects.clike import OPPOSITE
from ouroboros.dialects.pcode import BranchIndOp, Compute, ReturnOp, opcode_of
from ouroboros.passes.context import FunctionContext
from ouroboros.sleigh.types import OPCODES

# Operations whose result Rust takes as a `bool`.
TRUTHS = frozenset(
    name for name, (symbol, _, _) in BINARY.items() if symbol in OPPOSITE or symbol in ("&&", "||")
) | {"BOOL_NEGATE"}
JUMPS = (cf.BranchOp, cf.ConditionalBranchOp, cf.SwitchOp, BranchIndOp)


def rust_type(bits: int, signed: bool = False) -> str:
    return "bool" if bits == 1 else f"{'i' if signed else 'u'}{bits}"


class RustSyntax(Printer):
    speaks = "rust"
    increments = False
    counted_loops = False
    keeps_sign = True
    forever = "loop {"
    open_do = "loop {"

    def __init__(self, module: ModuleOp, context: FunctionContext) -> None:
        super().__init__(module, context)
        # Texts this printer wrote as casts: a cast of one of them joins its chain.
        self.casts: set[str] = set()
        # The variable and the loop of the block machine being printed, innermost last.
        self.machines: list[tuple[str, str]] = []
        self.machine_count = 0

    def kind(self, bits: int, signed: bool = False) -> str:
        return rust_type(bits, signed)

    def real_kind(self, bits: int) -> str:
        return f"f{bits}"

    def real_number(self, digits: str, bits: int) -> str:
        return digits

    def from_bits(self, text: str, bits: int) -> str:
        return f"f{bits}::from_bits({text})"

    def to_bits(self, text: str, bits: int) -> str:
        return f"f{bits}::to_bits({text})"

    def real_call(self, name: str, bits: int, arguments: list[str]) -> str:
        method = {"isnan": "is_nan", "fabs": "abs"}.get(name, name)
        return f"f{bits}::{method}({', '.join(arguments)})"

    def array(self, size: int) -> str:
        return f"[u8; {size}]"

    def cast(self, kind: str, text: str) -> tuple[str, int]:
        inner = text[1:-1] if text in self.casts else text
        made = f"({inner} as {kind})"
        self.casts.add(made)
        return made, PRIMARY

    def deref(self, kind: str, text: str) -> tuple[str, int]:
        return f"*({text} as *mut {kind})", UNARY

    def element(self, kind: str, base: str, index: str) -> tuple[str, int]:
        simple = index.replace("_", "a").isalnum()
        count = f"{index if simple else f'({index})'} as usize"
        return f"*({base} as *mut {kind}).add({count})", UNARY

    def member(self, base: str, field: str) -> str:
        return f"(*{base}).{field}"

    def address(self, text: str) -> tuple[str, int]:
        return f"(&raw mut {text} as u64)", PRIMARY

    def invert(self, text: str) -> str:
        return f"!{text}"

    def negate(self, text: str) -> str:
        # Unsigned numbers have no unary minus.
        return f"(0 - {text})"

    def string(self, text: str) -> str:
        if self.target.at_least("2021"):
            return f"c{quote(text, greedy=False)}.as_ptr()"
        # Editions before 2021 have no C string literal: a byte string with its own end.
        return f'b{quote(text, greedy=False)[:-1]}\\0".as_ptr() as *const core::ffi::c_char'

    def array_start(self, name: str) -> str:
        return self.address(name)[0]

    def atomic(self, kind: str, text: str) -> str:
        return text

    def indirect(self, text: str, returned: str | None, taken: list[str]) -> str:
        made = f'unsafe extern "C" fn({", ".join(taken)}){f" -> {returned}" if returned else ""}'
        return f"core::mem::transmute::<u64, {made}>({text})"

    def expected(self, kind: str, text: str) -> str:
        return f"&mut {text}"

    def truth(self, value: SSAValue, text: str, level: int, negate: bool) -> tuple[str, int]:
        owner = value.owner
        is_truth = bits_of(value) == 1 or (
            value in self.inline
            and isinstance(owner, Compute)
            and OPCODES[opcode_of(owner) or 0] in TRUTHS
        )
        if not is_truth:
            # A number is not a truth in Rust: say which numbers count.
            text = f"({text})" if level >= EQUALITY else text
            return f"{text} {'==' if negate else '!='} 0", EQUALITY
        if negate:
            return (f"!({text})" if level > UNARY else f"!{text}"), UNARY
        return text, level

    def open_if(self, test: str) -> str:
        return f"if {test} {{"

    def break_if(self, test: str) -> str:
        return f"if {test} {{ break; }}"

    def open_while(self, test: str) -> str:
        return f"while {test} {{"

    def close_do(self, test: str) -> list[str]:
        return [f"{INDENT}if !({test}) {{ break; }}", "}"]

    def computed_jump(self, text: str) -> str:
        return f'unreachable!("a jump to an address worked out at run time: {{:#x}}", {text});'

    def parameter(self, kind: str, name: str) -> str:
        return f"{name}: {kind}"

    def structure_pointer(self, name: str) -> str:
        return f"*mut {name}"

    def heading(self, returned: str | None, name: str, parameters: list[str]) -> list[str]:
        result = f" -> {returned}" if returned else ""
        return [f'pub unsafe extern "C" fn {name}({", ".join(parameters)}){result} {{']

    def declaration(self, name: str, declared: str) -> str:
        if declared.startswith("["):
            return f"let mut {name}: {declared} = [0; {declared[5:-1]}];"
        # Every variable starts with a value: Rust will not take the compiler's
        # word that a block machine assigns before it reads.
        start = {"bool": "false", "f32": "0.0", "f64": "0.0", "f80": "0.0"}.get(declared, "0")
        return f"let mut {name}: {declared} = {start};"

    def switch(self, op: scf.IndexSwitchOp) -> None:
        text, numbers = self.cases(op)
        self.line(f"match {text} {{")
        self.depth += 1
        for value, region in zip(numbers, op.case_regions, strict=True):
            self.line(f"{value} => {{")
            self.lines += self.nested(region, op.results)
            self.line("}")
        self.line("_ => {")
        self.lines += self.nested(op.default_region, op.results)
        self.line("}")
        self.depth -= 1
        self.line("}")

    # Unstructured control flow

    def label(self, block: Block) -> str:
        if block not in self.labels:
            self.labels[block] = str(len(self.labels) + 1)
        return self.labels[block]

    def go(self, block: Block, values: Sequence[SSAValue]) -> None:
        self.copies(list(zip(block.args, values, strict=True)))
        state, loop = self.machines[-1]
        self.line(f"{state} = {self.label(block)};")
        self.line(f"continue '{loop};")

    def arm(self, pattern: str, block: Block, values: Sequence[SSAValue]) -> None:
        self.line(f"{pattern} => {{")
        self.depth += 1
        self.go(block, values)
        self.depth -= 1
        self.line("}")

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
            self.line(f"match {text} {{")
            self.depth += 1
            taken = 0
            sizes = op.case_operand_segments.get_values() if op.case_values is not None else ()
            for value, block, size in zip(numbers, op.case_blocks, sizes, strict=True):
                self.arm(str(value), block, op.case_operands[taken : taken + size])
                taken += size
            self.arm("_", op.default_block, op.default_operands)
            self.depth -= 1
            self.line("}")

    def leaves(self, block: Block) -> bool:
        """Whether a block's last statement already takes control somewhere else."""
        last = block.last_op
        if isinstance(last, ReturnOp):
            return not last.values or not is_poison(last.values[0])
        return isinstance(last, JUMPS)

    def blocks(self, region: Region) -> None:
        """A loop that runs one block a turn; each block says which one is next."""
        self.machine_count += 1
        state, loop = f"block_{self.machine_count}", f"blocks_{self.machine_count}"
        self.declared[state] = "u32"
        self.machines.append((state, loop))
        first = region.blocks.first
        assert first is not None
        self.line(f"{state} = {self.label(first)};")
        self.line(f"'{loop}: loop {{")
        self.line(f"{INDENT}match {state} {{")
        self.depth += 2
        for block in region.blocks:
            self.line(f"{self.label(block)} => {{")
            self.depth += 1
            self.body(block)
            if not self.leaves(block):
                self.line(f"break '{loop};")
            self.depth -= 1
            self.line("}")
        self.line("_ => unreachable!(),")
        self.depth -= 2
        self.line(f"{INDENT}}}")
        self.line("}")
        self.machines.pop()

    def structures(self) -> list[str]:
        out = []
        for name, layout in sorted(self.context.notes.get("structures", {}).items()):
            out += ["#[repr(C)]", f"pub struct {name} {{"]
            end = 0
            reals = self.context.notes.get("real_fields", {}).get(name, ())
            for offset, width in layout:
                kind = self.real_kind if offset in reals else self.kind
                if offset > end:
                    # Bytes nothing here reads; they keep the next field in its place.
                    out.append(f"{INDENT}pub pad_{end:x}: [u8; {offset - end}],")
                out.append(f"{INDENT}pub field_{offset:x}: {kind(8 * width)},")
                end = offset + width
            out += ["}", ""]
        return out


@register_emitter
class RustPrinter(CodeEmitter):
    name = "rust"
    reads = ("high",)
    language = "rust"

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return RustSyntax(module, context).emit()
