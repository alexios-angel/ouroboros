"""Prints a function's IR as C.

A value read once is written where it is read, with as few brackets as C's
precedence allows. A value read more than once, or one whose reading cannot
be moved past a store or a call, gets a variable. Values a loop carries and
values a branch hands back are variables too, assigned at the end of each
turn or arm; the `merge` pass has already said which of them are the same.

A function whose control flow was not structured is printed block by block
with labels and `goto`.
"""

from __future__ import annotations

import io
from collections.abc import Sequence

from xdsl.dialects import arith, cf, func, scf, ub
from xdsl.dialects.builtin import IntegerType, ModuleOp
from xdsl.ir import Block, BlockArgument, Operation, Region, SSAValue

from ouroboros.core.registry import register_emitter
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    BoolOp,
    BranchIndOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    Compute,
    ConstOp,
    InputOp,
    LoadOp,
    ReturnOp,
    StoreOp,
    UndefOp,
    constant,
    opcode_of,
)
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.merge import LoopShape, identity_loop, loop_shape
from ouroboros.sleigh.types import OPCODES

INDENT = "    "
UNDEFINED = "UNDEFINED"

# C's precedence levels, tightest first.
PRIMARY, UNARY, MULTIPLY, ADD, SHIFT, RELATION, EQUALITY, AND, XOR, OR, LOGIC_AND, LOGIC_OR = range(
    12
)
LOOSEST = 20

# Per two-input operation: its C spelling, its level, and whether its inputs
# are read as signed numbers.
BINARY: dict[str, tuple[str, int, bool]] = {
    "INT_ADD": ("+", ADD, False), "INT_SUB": ("-", ADD, False),
    "INT_MULT": ("*", MULTIPLY, False), "INT_DIV": ("/", MULTIPLY, False),
    "INT_REM": ("%", MULTIPLY, False), "INT_SDIV": ("/", MULTIPLY, True),
    "INT_SREM": ("%", MULTIPLY, True), "INT_AND": ("&", AND, False),
    "INT_OR": ("|", OR, False), "INT_XOR": ("^", XOR, False),
    "INT_LEFT": ("<<", SHIFT, False), "INT_RIGHT": (">>", SHIFT, False),
    "INT_SRIGHT": (">>", SHIFT, True), "INT_EQUAL": ("==", EQUALITY, False),
    "INT_NOTEQUAL": ("!=", EQUALITY, False), "INT_LESS": ("<", RELATION, False),
    "INT_LESSEQUAL": ("<=", RELATION, False), "INT_SLESS": ("<", RELATION, True),
    "INT_SLESSEQUAL": ("<=", RELATION, True), "BOOL_AND": ("&&", LOGIC_AND, False),
    "BOOL_OR": ("||", LOGIC_OR, False), "BOOL_XOR": ("!=", EQUALITY, False),
    "FLOAT_ADD": ("+", ADD, False), "FLOAT_SUB": ("-", ADD, False),
    "FLOAT_MULT": ("*", MULTIPLY, False), "FLOAT_DIV": ("/", MULTIPLY, False),
    "FLOAT_EQUAL": ("==", EQUALITY, False), "FLOAT_NOTEQUAL": ("!=", EQUALITY, False),
    "FLOAT_LESS": ("<", RELATION, False), "FLOAT_LESSEQUAL": ("<=", RELATION, False),
}  # fmt: skip
OPPOSITE = {"==": "!=", "!=": "==", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}
CASTS = frozenset({"INT_ZEXT", "INT_SEXT", "SUBPIECE", "COPY"})
CALLS = (CallOp, CallIndOp, CallOtherOp, high.CallOp)
STATEMENTS = (
    StoreOp, ReturnOp, BranchIndOp, scf.IfOp, scf.WhileOp, scf.IndexSwitchOp, scf.YieldOp,
    scf.ConditionOp, cf.BranchOp, cf.ConditionalBranchOp, cf.SwitchOp, func.ReturnOp,
)  # fmt: skip
# Operations that only say how a truth value is to be read.
TRANSPARENT = (BoolOp, arith.TruncIOp, arith.XOrIOp, IndexCastUIOp)
LEAVES = (ConstOp, arith.ConstantOp, ub.PoisonOp, UndefOp, InputOp, high.VarOp, high.SymbolOp)
FLOATS = frozenset(name for name in OPCODES.values() if name.startswith("FLOAT_"))


def bits_of(value: SSAValue) -> int:
    kind = value.type
    return kind.width.data if isinstance(kind, IntegerType) else 64


def c_type(bits: int, signed: bool = False) -> str:
    if bits == 1:
        return "bool"
    if bits == 128:
        return "__int128" if signed else "unsigned __int128"
    return f"{'' if signed else 'u'}int{bits}_t"


def number(value: int, bits: int, signed: bool = False) -> str:
    value &= (1 << bits) - 1
    if signed and value >> (bits - 1):
        return f"-{number((1 << bits) - value, bits)}"
    return str(value) if value < 1024 else hex(value)


def quote(text: str) -> str:
    out = io.StringIO()
    for char in text:
        if char in '"\\':
            out.write("\\" + char)
        elif char == "\n":
            out.write("\\n")
        elif char == "\t":
            out.write("\\t")
        elif char.isprintable():
            out.write(char)
        else:
            out.write(f"\\x{ord(char):02x}")
    return f'"{out.getvalue()}"'


def is_poison(value: SSAValue) -> bool:
    return isinstance(value.owner, ub.PoisonOp | UndefOp)


class _Emitter:
    def __init__(self, module: ModuleOp, context: FunctionContext) -> None:
        self.context = context
        self.function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        self.language = context.analysis.language
        # The C name of every value that is a variable.
        self.names: dict[SSAValue, str] = {}
        self.shared: dict[str, str] = {}
        self.declared: dict[str, str] = {}
        self.parameters: dict[int, tuple[str, int]] = {}
        self.inline: set[SSAValue] = set()
        self.labels: dict[Block, str] = {}
        self.lines: list[str] = []
        self.depth = 1
        self.counter = 0

    # Names

    def fresh(self, bits: int) -> str:
        self.counter += 1
        name = f"v{self.counter}"
        self.declared[name] = c_type(bits)
        return name

    def variable(self, value: SSAValue) -> str:
        """The variable a value lives in, made on first asking."""
        if value not in self.names:
            hint = value.name_hint
            if hint and hint[:1] == "m" and hint[1:].isdigit():
                if hint not in self.shared:
                    self.shared[hint] = self.fresh(bits_of(value))
                self.names[value] = self.shared[hint]
            else:
                self.names[value] = self.fresh(bits_of(value))
        return self.names[value]

    def input_name(self, op: InputOp) -> tuple[str, int]:
        space, offset, size = op.varnode.key
        keys = self.context.notes.get("parameters", [])
        for index, key in enumerate(keys):
            if space == key[0] and key[1] <= offset and offset + size <= key[1] + key[2]:
                name, widest = self.parameters.get(index, (f"param_{index + 1}", 0))
                self.parameters[index] = (name, max(widest, 8 * size))
                return name, UNARY if 8 * size < self.parameters[index][1] else PRIMARY
        if space == "stack":
            return f"stack_{offset:x}" if offset >= 0 else f"uninit_{-offset:x}", PRIMARY
        index = next(s.index for s in self.language.spaces if s.name == space)
        return f"in_{self.language.register_name(index, offset, size) or hex(offset)}", PRIMARY

    # Deciding what is written in place

    def is_statement(self, op: Operation) -> bool:
        return isinstance(op, (*STATEMENTS, *CALLS))

    def cheap(self, value: SSAValue) -> bool:
        """Whether writing a value out again wherever it is read costs nothing."""
        owner = value.owner
        if isinstance(owner, LEAVES) or isinstance(value, BlockArgument):
            return True
        if isinstance(owner, BoolOp | arith.TruncIOp | IndexCastUIOp):
            return self.cheap(owner.operands[0])
        if isinstance(owner, Compute) and OPCODES[opcode_of(owner) or 0] in CASTS:
            inner = owner.inputs[0]
            return isinstance(inner.owner, LEAVES) or isinstance(inner, BlockArgument) or (
                inner not in self.inline
            )  # fmt: skip
        return False

    def readings(self, value: SSAValue) -> int:
        """How many times a value would be written out if it were written in place."""
        count = 0
        for use in value.uses:
            user = use.operation
            if isinstance(user, TRANSPARENT):
                count += self.readings(user.results[0])
            elif isinstance(user, scf.ConditionOp) and use.index == 0:
                loop = user.parent_op()
                # A loop printed as `while` tests once, in the branch.
                count += not (isinstance(loop, scf.WhileOp) and loop_shape(loop) is not None)
            else:
                count += 1
        return count

    def classify(self) -> None:
        """Choose, last operation first, which values are written where they are read."""
        for op in reversed(tuple(self.function.walk())):
            if self.is_statement(op) or not op.results:
                continue
            value = op.results[0]
            uses = self.readings(value)
            if isinstance(op, (*LEAVES, *TRANSPARENT)):
                self.inline.add(value)
            elif value.name_hint and value.name_hint[:1] == "m":
                continue
            elif isinstance(op, LoadOp):
                if uses == 1 and self.movable(op):
                    self.inline.add(value)
            elif uses == 1 or self.cheap(value):
                self.inline.add(value)

    def movable(self, load: LoadOp) -> bool:
        """Whether a load can be read where its value is used: nothing that might
        change memory may lie between."""
        value: SSAValue = load.result
        while True:
            uses = list(value.uses)
            if len(uses) != 1:
                return False
            user = uses[0].operation
            if self.is_statement(user) or user.results[0] not in self.inline:
                break
            value = user.results[0]
        if user.parent is not load.parent:
            return False
        between = load.next_op
        while between is not None and between is not user:
            if isinstance(between, (StoreOp | scf.IfOp | scf.WhileOp | scf.IndexSwitchOp, CALLS)):
                return False
            between = between.next_op
        return True

    # Expressions

    def wrap(self, value: SSAValue, level: int) -> str:
        text, own = self.expression(value)
        return f"({text})" if own > level else text

    def signed(self, value: SSAValue, level: int) -> str:
        """A value read as a signed number."""
        known = constant(value)
        if known is not None:
            return number(known, bits_of(value), signed=True)
        owner = value.owner
        if (
            value in self.inline
            and isinstance(owner, Compute)
            and OPCODES[opcode_of(owner) or 0] == "SUBPIECE"
            and constant(owner.inputs[1]) == 0
        ):
            # A cut followed by a signed reading is one cast.
            value = owner.inputs[0]
            text = f"({c_type(bits_of(owner.result), signed=True)}){self.wrap(value, UNARY)}"
            return f"({text})" if level < UNARY else text
        text = f"({c_type(bits_of(value), signed=True)}){self.wrap(value, UNARY)}"
        return f"({text})" if level < UNARY else text

    def condition(self, value: SSAValue, negate: bool = False) -> tuple[str, int]:
        """A value as a truth, optionally the other way round."""
        owner = value.owner
        if isinstance(owner, BoolOp | arith.TruncIOp):
            return self.condition(owner.operands[0], negate)
        if isinstance(owner, arith.XOrIOp):
            return self.condition(owner.operands[0], not negate)
        if isinstance(owner, Compute) and value in self.inline:
            name = OPCODES[opcode_of(owner) or 0]
            if name == "BOOL_NEGATE":
                return self.condition(owner.inputs[0], not negate)
            if negate and name in BINARY and BINARY[name][0] in OPPOSITE and name[:5] != "FLOAT":
                symbol, level, signed = BINARY[name]
                return self.binary(OPPOSITE[symbol], RELATION, signed, owner.inputs)
            if negate and name in ("BOOL_AND", "BOOL_OR"):
                # De Morgan: the negation moves inwards and the operator flips.
                symbol, level = ("||", LOGIC_OR) if name == "BOOL_AND" else ("&&", LOGIC_AND)
                parts = []
                for side in owner.inputs:
                    text, own = self.condition(side, True)
                    parts.append(f"({text})" if own > level else text)
                return f" {symbol} ".join(parts), level
        text, level = self.expression(value)
        if negate:
            return (f"!({text})" if level > UNARY else f"!{text}"), UNARY
        return text, level

    def binary(
        self, symbol: str, level: int, signed: bool, sides: Sequence[SSAValue]
    ) -> tuple[str, int]:
        left, right = sides
        # Bitwise operators and shifts bind in ways people misread, so their
        # operands are bracketed unless they are simple.
        inner = UNARY if level in (SHIFT, AND, XOR, OR) else level
        if signed:
            return f"{self.signed(left, inner)} {symbol} {self.signed(right, inner - 1)}", level
        if symbol in ("&&", "||"):
            a, la = self.condition(left)
            b, lb = self.condition(right)
            a = f"({a})" if la > level else a
            b = f"({b})" if lb >= level else b
            return f"{a} {symbol} {b}", level
        return f"{self.wrap(left, inner)} {symbol} {self.wrap(right, inner - 1)}", level

    def expression(self, value: SSAValue) -> tuple[str, int]:
        """The C text of a value and the precedence level of its outermost operator."""
        if value in self.names:
            return self.names[value], PRIMARY
        if value not in self.inline:
            return self.variable(value), PRIMARY
        return self.written(value.owner)

    def written(self, op: Operation | Block) -> tuple[str, int]:
        """The C text that works out an operation's first result."""
        assert isinstance(op, Operation)
        value = op.results[0]
        bits = bits_of(value)
        if isinstance(op, ConstOp):
            return number(op.number, bits), PRIMARY
        if isinstance(op, arith.ConstantOp):
            return str(getattr(getattr(op.value, "value", None), "data", 0)), PRIMARY
        if isinstance(op, ub.PoisonOp | UndefOp):
            return UNDEFINED, PRIMARY
        if isinstance(op, InputOp):
            name, level = self.input_name(op)
            return (f"({c_type(bits)}){name}", UNARY) if level == UNARY else (name, PRIMARY)
        if isinstance(op, high.VarOp):
            name = self.local(op)
            return (name, PRIMARY) if self.is_array(op) else (f"&{name}", UNARY)
        if isinstance(op, high.SymbolOp):
            if op.text is not None:
                return quote(op.text.data), PRIMARY
            return f"&{op.symbol.data}", UNARY
        if isinstance(op, BoolOp | arith.TruncIOp | arith.XOrIOp):
            return self.condition(value)
        if isinstance(op, IndexCastUIOp):
            return self.expression(op.input)
        if isinstance(op, LoadOp):
            return self.place(op.address, bits)
        if isinstance(op, high.FieldAccessOp):
            return f"{self.wrap(op.base, ADD)} + {op.offset.data}", ADD
        if isinstance(op, high.ArrayIndexOp):
            return (
                f"{self.wrap(op.base, ADD)} + {self.wrap(op.index, MULTIPLY)} * {op.scale.data}",
                ADD,
            )
        if isinstance(op, high.PtrCastOp):
            return self.expression(op.input)
        if isinstance(op, CALLS):
            return self.call(op), PRIMARY
        assert isinstance(op, Compute), op.name
        return self.computed(op, bits)

    def computed(self, op: Compute, bits: int) -> tuple[str, int]:
        name = OPCODES[opcode_of(op) or 0]
        inputs = op.inputs
        if name in BINARY:
            symbol, level, signed = BINARY[name]
            if name == "INT_ADD" and (k := constant(inputs[1])) is not None and k >> (bits - 1):
                # Adding a negative constant reads better as a subtraction.
                return f"{self.wrap(inputs[0], ADD)} - {number(-k, bits)}", ADD
            if name in ("INT_AND", "INT_OR", "INT_XOR") and (k := constant(inputs[1])) is not None:
                return f"{self.wrap(inputs[0], UNARY)} {symbol} {hex(k)}", level
            text, level = self.binary(symbol, level, signed, inputs)
            if signed and level in (MULTIPLY, SHIFT):
                # The result goes back to being an unsigned value.
                return f"({c_type(bits)})({text})", UNARY
            return text, level
        first = inputs[0]
        if name == "COPY":
            return self.expression(first)
        if name == "INT_ZEXT":
            return f"({c_type(bits)}){self.wrap(first, UNARY)}", UNARY
        if name == "INT_SEXT":
            return f"({c_type(bits, True)}){self.signed(first, UNARY)}", UNARY
        if name == "SUBPIECE":
            shift = 8 * (constant(inputs[1]) or 0)
            inner = f"({self.wrap(first, UNARY)} >> {shift})" if shift else self.wrap(first, UNARY)
            return f"({c_type(bits)}){inner}", UNARY
        if name == "PIECE":
            low = bits_of(inputs[1])
            high_part = f"({c_type(bits)}){self.wrap(first, UNARY)} << {low}"
            return f"{high_part} | {self.wrap(inputs[1], UNARY)}", OR
        if name == "INT_NEGATE":
            return f"~{self.wrap(first, UNARY)}", UNARY
        if name == "INT_2COMP":
            return f"-{self.wrap(first, UNARY)}", UNARY
        if name == "BOOL_NEGATE":
            return self.condition(first, True)
        if name == "FLOAT_NEG":
            return f"-{self.wrap(first, UNARY)}", UNARY
        # Everything else is written as a call of the operation's name.
        arguments = ", ".join(self.wrap(v, LOOSEST) for v in inputs)
        return f"{name}({arguments})", PRIMARY

    # Memory

    def local(self, op: high.VarOp) -> str:
        offset, size = op.offset.data, op.size.data
        name = f"local_{-offset:x}" if offset < 0 else f"stack_{offset:x}"
        if name not in self.declared:
            scalar = size in (1, 2, 4, 8)
            self.declared[name] = c_type(8 * size) if scalar else f"uint8_t[{size}]"
        return name

    def is_array(self, op: high.VarOp) -> bool:
        return op.size.data not in (1, 2, 4, 8)

    def place(self, address: SSAValue, bits: int) -> tuple[str, int]:
        """The C text of the `bits` wide thing at an address."""
        owner = address.owner
        if isinstance(owner, high.VarOp) and not self.is_array(owner):
            name = self.local(owner)
            if 8 * owner.size.data == bits:
                return name, PRIMARY
        if isinstance(owner, high.SymbolOp) and owner.text is None:
            return f"*({c_type(bits)} *)&{owner.symbol.data}", UNARY
        if isinstance(owner, high.ArrayIndexOp) and 8 * owner.scale.data == bits:
            base = self.wrap(owner.base, UNARY)
            return f"(({c_type(bits)} *){base})[{self.wrap(owner.index, LOOSEST)}]", PRIMARY
        return f"*({c_type(bits)} *){self.wrap(address, UNARY)}", UNARY

    def call(self, op: Operation) -> str:
        if isinstance(op, high.CallOp):
            callee = op.callee.data
            arguments = op.arguments
        elif isinstance(op, CallOp):
            callee = f"FUN_{op.target.data:08x}"
            arguments = op.arguments
        elif isinstance(op, CallIndOp):
            callee = f"(*(code *){self.wrap(op.callee, UNARY)})"
            arguments = op.arguments
        else:
            assert isinstance(op, CallOtherOp)
            callee = op.userop.data
            arguments = op.inputs
        return f"{callee}({', '.join(self.wrap(v, LOOSEST) for v in arguments)})"

    # Statements

    def line(self, text: str) -> None:
        self.lines.append(INDENT * self.depth + text)

    def copies(self, pairs: Sequence[tuple[SSAValue, SSAValue]]) -> None:
        """Assign each target its source, all at once as far as anyone can tell."""
        pending: list[tuple[str, str, SSAValue]] = []
        for target, source in pairs:
            if is_poison(source):
                continue
            name = self.variable(target)
            text = self.wrap(source, LOOSEST)
            if text != name:
                pending.append((name, text, source))
        last: list[str] = []
        while pending:
            for index, (name, text, _source) in enumerate(pending):
                others = pending[:index] + pending[index + 1 :]
                if not any(self.mentions(other, name) for _, other, _ in others):
                    self.line(f"{name} = {text};")
                    del pending[index]
                    break
            else:
                # Every target is still read by another copy: park one source.
                name, text, source = pending.pop(0)
                parked = self.fresh(bits_of(source))
                self.line(f"{parked} = {text};")
                last.append(f"{name} = {parked};")
        for text in last:
            self.line(text)

    @staticmethod
    def mentions(text: str, name: str) -> bool:
        at = text.find(name)
        while at >= 0:
            before = text[at - 1] if at else " "
            after = text[at + len(name)] if at + len(name) < len(text) else " "
            if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
                return True
            at = text.find(name, at + 1)
        return False

    def statement(self, op: Operation) -> None:
        if isinstance(op, StoreOp):
            target, _ = self.place(op.address, bits_of(op.value))
            self.line(f"{target} = {self.wrap(op.value, LOOSEST)};")
        elif isinstance(op, CALLS):
            used = [result for result in op.results if result.uses]
            if used:
                self.line(f"{self.variable(used[0])} = {self.call(op)};")
                for extra in used[1:]:
                    self.line(f"{self.variable(extra)} = {UNDEFINED};")
            else:
                self.line(f"{self.call(op)};")
        elif isinstance(op, ReturnOp):
            if not op.values:
                self.line("return;")
            elif not is_poison(op.values[0]):
                self.line(f"return {self.wrap(op.values[0], LOOSEST)};")
        elif isinstance(op, scf.IfOp):
            self.branch(op)
        elif isinstance(op, scf.IndexSwitchOp):
            self.switch(op)
        elif isinstance(op, scf.WhileOp):
            self.loop(op)
        elif isinstance(op, BranchIndOp):
            self.line(f"goto *{self.wrap(op.target, UNARY)};")
        elif isinstance(op, cf.BranchOp | cf.ConditionalBranchOp | cf.SwitchOp):
            self.jump(op)
        elif op.results and op.results[0] not in self.inline and op.results[0].uses:
            text, _ = self.written(op)
            self.line(f"{self.variable(op.results[0])} = {text};")

    def body(self, block: Block, results: Sequence[SSAValue] = ()) -> None:
        """Print a block, then hand its yielded values to `results`."""
        for op in block.ops:
            if isinstance(op, scf.YieldOp):
                self.copies([(r, v) for r, v in zip(results, op.operands, strict=True) if r.uses])
            elif not isinstance(op, scf.ConditionOp | func.ReturnOp):
                self.statement(op)

    def nested(self, region: Region, results: Sequence[SSAValue] = ()) -> list[str]:
        """The lines of a region printed one level in."""
        outer, self.lines = self.lines, []
        self.depth += 1
        block = region.blocks.first
        assert block is not None
        if block.next_block is None:
            self.body(block, results)
        else:
            self.blocks(region)
        self.depth -= 1
        inner, self.lines = self.lines, outer
        return inner

    def branch(self, op: scf.IfOp) -> None:
        then = self.nested(op.true_region, op.results)
        otherwise = self.nested(op.false_region, op.results)
        if not then and not otherwise:
            return
        negate = not then
        if negate:
            then, otherwise = otherwise, []
        self.line(f"if ({self.condition(op.cond, negate)[0]}) {{")
        self.lines += then
        if otherwise:
            self.line("} else {")
            self.lines += otherwise
        self.line("}")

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

    def loop(self, op: scf.WhileOp) -> None:
        found = identity_loop(op)
        before = op.before_region.blocks.first
        assert before is not None
        if found is None:
            self.line("/* a loop of a shape that is not printed */")
            return
        _, closing = found
        carried = list(before.args)
        shape = loop_shape(op)
        if shape is not None:
            self.tested_loop(op, shape, before, closing)
            return
        for result, variable in zip(op.results, carried, strict=True):
            self.names[result] = self.variable(variable)
        self.copies(list(zip(carried, op.arguments, strict=True)))
        self.line("do {")
        self.depth += 1
        self.body(before)
        flag = closing.operands[0]
        text = self.condition(flag)[0]
        handed = [(c, v) for c, v in zip(carried, closing.operands[1:], strict=True)]
        moving = [self.variable(c) for c, v in handed if not is_poison(v) and v is not c]
        if any(self.mentions(text, name) for name in moving):
            # The copies below would change what the condition reads.
            kept = self.fresh(1)
            self.line(f"{kept} = {text};")
            text = kept
        self.copies(handed)
        self.depth -= 1
        self.line(f"}} while ({text});")

    def tested_loop(
        self, op: scf.WhileOp, shape: LoopShape, before: Block, closing: scf.ConditionOp
    ) -> None:
        """Print a loop that tests before it works as `while`."""
        carried = list(before.args)
        handed = closing.operands[1:]
        for index, result in enumerate(op.results):
            self.names[result] = self.variable(carried[shape.alias.get(index, index)])
        self.copies(
            [
                (c, v)
                for i, (c, v) in enumerate(zip(carried, op.arguments, strict=True))
                if i not in shape.alias
            ]
        )
        branch = shape.branch
        outer, self.lines = self.lines, []
        self.depth += 1
        for inner in before.ops:
            if inner is branch:
                break
            self.statement(inner)
        self.copies([(carried[i], handed[i]) for i in shape.early])
        self.depth -= 1
        head, self.lines = self.lines, outer
        # What is handed on at the end of the work, and on the way out.
        way_out = shape.leaving.blocks.last
        assert way_out is not None and way_out.last_op is not None
        given = way_out.last_op.operands
        working, parting = [], []
        for index, (place, value) in enumerate(zip(carried, handed, strict=True)):
            if value.owner is branch:
                working.append((place, value))
                out = given[branch.results.index(value)]
                if op.results[index].uses and not is_poison(out):
                    parting.append((place, value))
            elif index in shape.late:
                working.append((place, value))
        leaving = self.nested(shape.leaving, branch.results)
        going = self.nested(shape.going, branch.results)
        self.depth += 1
        outer, self.lines = self.lines, []
        self.copies(parting)
        tail, self.lines = self.lines, []
        self.copies(working)
        end, self.lines = self.lines, outer
        self.depth -= 1
        stays = shape.going is branch.true_region
        if not head and not leaving and not tail:
            self.line(f"while ({self.condition(branch.cond, not stays)[0]}) {{")
            self.lines += going
            self.lines += end
        else:
            self.line("while (1) {")
            self.lines += head
            self.depth += 1
            if leaving or tail:
                self.line(f"if ({self.condition(branch.cond, stays)[0]}) {{")
                self.lines += [INDENT + text for text in [*leaving, *tail]]
                self.line(INDENT + "break;")
                self.line("}")
            else:
                self.line(f"if ({self.condition(branch.cond, stays)[0]}) break;")
            self.depth -= 1
            self.lines += going
            self.lines += end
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
            self.line(f"if ({self.condition(op.cond)[0]}) {{")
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

    # The whole function

    def emit(self) -> str:
        self.classify()
        region = self.function.body
        first = region.blocks.first
        assert first is not None
        if first.next_block is None:
            self.body(first)
        else:
            self.blocks(region)
        signature = self.context.notes.get("signature", {"params": 0, "returns": False})
        returned = next(
            (op.values[0] for op in self.function.walk() if isinstance(op, ReturnOp) and op.values),
            None,
        )
        kind = c_type(bits_of(returned)) if returned is not None else "void"
        parameters = ", ".join(
            f"{c_type(self.parameters[i][1])} {self.parameters[i][0]}"
            if i in self.parameters
            else f"uint64_t param_{i + 1}"
            for i in range(int(signature["params"]))
        )
        out = [f"{kind} {self.function.sym_name.data}({parameters or 'void'})", "{"]
        for name, declared in self.declared.items():
            if "[" in declared:
                base, _, extent = declared.partition("[")
                out.append(f"{INDENT}{base} {name}[{extent};")
            else:
                out.append(f"{INDENT}{declared} {name};")
        if self.declared:
            out.append("")
        note = self.context.notes.get("structured")
        if note:
            out.append(f"{INDENT}/* not structured: {note} */")
        return "\n".join([*out, *self.lines, "}"]) + "\n"


@register_emitter
class CPrinter:
    name = "c"

    def emit(self, module: ModuleOp, context: FunctionContext) -> str:
        return _Emitter(module, context).emit()
