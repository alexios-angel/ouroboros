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

from ouroboros.abi.libraries import interfaces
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
from ouroboros.passes.merge import identity_loop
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
# Operations that read their inputs as signed numbers, and their unsigned twins.
SIGNED_READS = frozenset(
    {"INT_SLESS", "INT_SLESSEQUAL", "INT_SDIV", "INT_SREM", "INT_SRIGHT", "INT_SEXT"}
)
UNSIGNED_READS = frozenset({"INT_LESS", "INT_LESSEQUAL", "INT_DIV", "INT_REM", "INT_RIGHT"})
OPPOSITE = {"==": "!=", "!=": "==", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}
CASTS = frozenset({"INT_ZEXT", "INT_SEXT", "SUBPIECE", "COPY"})
CALLS = (CallOp, CallIndOp, CallOtherOp, high.CallOp)
STATEMENTS = (
    StoreOp, ReturnOp, BranchIndOp, scf.IfOp, scf.WhileOp, scf.IndexSwitchOp, scf.YieldOp,
    scf.ConditionOp, cf.BranchOp, cf.ConditionalBranchOp, cf.SwitchOp, func.ReturnOp,
)  # fmt: skip
# Operations that only say how a truth value is to be read.
TRANSPARENT = (BoolOp, arith.TruncIOp, arith.XOrIOp, IndexCastUIOp)
LEAVES = (
    ConstOp, arith.ConstantOp, ub.PoisonOp, UndefOp, InputOp,
    high.VarOp, high.SymbolOp, high.NamedOp,
)  # fmt: skip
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
        # Variables and parameters read as signed numbers and never as unsigned ones.
        self.signed_keys: set[object] = set()

    # Names

    def fresh(self, bits: int, signed: bool = False) -> str:
        self.counter += 1
        name = f"local_{self.counter}"
        self.declared[name] = c_type(bits, signed)
        return name

    def sign_key(self, value: SSAValue) -> object:
        """What stands for the variable a value lives in, when signs are counted."""
        owner = value.owner
        if isinstance(owner, InputOp):
            return ("input", *owner.varnode.key[:2])
        hint = value.name_hint
        return hint if hint and hint[:1] == "m" and hint[1:].isdigit() else value

    def find_signs(self) -> None:
        """Decide which variables are signed from how they are compared, divided and widened."""
        signed: set[object] = set()
        unsigned: set[object] = set()
        for op in self.function.walk():
            if not isinstance(op, Compute):
                continue
            name = OPCODES[opcode_of(op) or 0]
            if name in SIGNED_READS or name in UNSIGNED_READS:
                read = op.inputs[:1] if name in ("INT_SRIGHT", "INT_RIGHT") else op.inputs
                into = signed if name in SIGNED_READS else unsigned
                into.update(self.sign_key(value) for value in read)
        self.signed_keys = signed - unsigned

    def is_signed(self, value: SSAValue) -> bool:
        """Whether a value is printed as a variable of a signed type."""
        named = value not in self.inline or isinstance(value.owner, InputOp)
        return named and self.sign_key(value) in self.signed_keys

    def variable(self, value: SSAValue) -> str:
        """The variable a value lives in, made on first asking."""
        if value not in self.names:
            hint = value.name_hint
            if hint and hint[:1] == "m" and hint[1:].isdigit():
                if hint not in self.shared:
                    self.shared[hint] = self.fresh(bits_of(value), hint in self.signed_keys)
                self.names[value] = self.shared[hint]
            else:
                self.names[value] = self.fresh(bits_of(value), value in self.signed_keys)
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
        if self.is_signed(value):
            return self.wrap(value, level)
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
            if self.context.analysis.program.function_at(op.address.data) is not None:
                return op.symbol.data, PRIMARY
            return f"&{op.symbol.data}", UNARY
        if isinstance(op, BoolOp | arith.TruncIOp | arith.XOrIOp):
            return self.condition(value)
        if isinstance(op, IndexCastUIOp):
            return self.expression(op.input)
        if isinstance(op, LoadOp):
            return self.place(op.address, bits)
        if isinstance(op, high.NamedOp):
            return op.text.data, PRIMARY
        if isinstance(op, high.MemberOp):
            return f"&{self.wrap(op.base, PRIMARY)}->{op.field.data}", UNARY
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
            if self.is_signed(first):
                # Widening a signed variable in C would copy its sign bit.
                narrow = c_type(bits_of(first))
                return f"({c_type(bits)})({narrow}){self.wrap(first, UNARY)}", UNARY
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
        name = f"frame_{-offset:x}" if offset < 0 else f"stack_{offset:x}"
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
        if isinstance(owner, high.MemberOp) and 8 * owner.size.data == bits:
            if owner.alias.data:
                return owner.alias.data, PRIMARY
            return f"{self.wrap(owner.base, PRIMARY)}->{owner.field.data}", PRIMARY
        if isinstance(owner, high.SymbolOp) and owner.text is None:
            # A global is written by its name, taken to have the width it is read with.
            return owner.symbol.data, PRIMARY
        if isinstance(owner, high.ArrayIndexOp) and 8 * owner.scale.data == bits:
            base = self.wrap(owner.base, UNARY)
            return f"(({c_type(bits)} *){base})[{self.index(owner.index)}]", PRIMARY
        return f"*({c_type(bits)} *){self.wrap(address, UNARY)}", UNARY

    def index(self, value: SSAValue) -> str:
        """An array index, without the widening C does to it anyway."""
        owner = value.owner
        if isinstance(owner, Compute) and value in self.inline:
            name = OPCODES[opcode_of(owner) or 0]
            inner = owner.inputs[0]
            if (name == "INT_SEXT" and self.is_signed(inner)) or (
                name == "INT_ZEXT" and not self.is_signed(inner)
            ):
                return self.wrap(inner, LOOSEST)
        return self.wrap(value, LOOSEST)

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
        written = [self.wrap(v, LOOSEST) for v in arguments]
        described = interfaces().functions.get(callee) if isinstance(op, high.CallOp) else None
        if described is not None:
            # A constant passed where the library's header names constants is
            # written by that name.
            for index, names in described.constants.items():
                number = constant(arguments[index]) if index < len(arguments) else None
                if number is not None:
                    bits = bits_of(arguments[index])
                    signed = number - (1 << bits) if number >> (bits - 1) else number
                    written[index] = names.spell(signed) or names.spell(number) or written[index]
        if callee == "atomic_compare_exchange_strong":
            # C wants the expected value in a place it can write what it found to.
            written[1] = f"&({c_type(bits_of(arguments[1]))}){{{written[1]}}}"
        return f"{callee}({', '.join(written)})"

    # Statements

    def line(self, text: str) -> None:
        self.lines.append(INDENT * self.depth + text)

    def assign(self, name: str, text: str) -> None:
        """Write `name = text;`, as `name += x;` or `name++;` where that is what it is."""
        for symbol in ("+", "-", "*", "&", "|", "^", "<<", ">>"):
            lead = f"{name} {symbol} "
            if not text.startswith(lead):
                continue
            rest = text[len(lead) :]
            # Only `+` may swallow a longer tail: a + b - c is a + (b - c).
            simple = " " not in rest or (rest[0] == "(" and rest.find(")") == len(rest) - 1)
            if not simple and (symbol != "+" or any(c in rest for c in "*/%&|^<>?")):
                continue
            if rest == "1" and symbol in "+-":
                self.line(f"{name}{symbol}{symbol};")
            else:
                self.line(f"{name} {symbol}= {rest};")
            return
        self.line(f"{name} = {text};")

    def copies(self, pairs: Sequence[tuple[SSAValue, SSAValue]]) -> None:
        """Assign each target its source, all at once as far as anyone can tell."""
        pending: list[tuple[str, str, SSAValue]] = []
        for target, source in pairs:
            if is_poison(source):
                continue
            name = self.variable(target)
            known = constant(source)
            if known is not None and self.is_signed(target):
                text = number(known, bits_of(source), signed=True)
            else:
                text = self.wrap(source, LOOSEST)
            if text != name:
                pending.append((name, text, source))
        last: list[str] = []
        while pending:
            for index, (name, text, _source) in enumerate(pending):
                others = pending[:index] + pending[index + 1 :]
                if not any(self.mentions(other, name) for _, other, _ in others):
                    self.assign(name, text)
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
            self.assign(self.variable(op.results[0]), text)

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
        sides = self.fork_sides(op.cond)
        if sides is not None:
            # After a fork the same code runs twice; the test tells which copy this is.
            indent = INDENT * (self.depth + 1)
            then = [f"{indent}/* in the {sides[0]} process */", *then]
            otherwise = [f"{indent}/* in the {sides[1]} process */", *otherwise]
        negate = not then
        if negate:
            then, otherwise = otherwise, []
        self.line(f"if ({self.condition(op.cond, negate)[0]}) {{")
        self.lines += then
        if otherwise:
            self.line("} else {")
            self.lines += otherwise
        self.line("}")

    def fork_sides(self, cond: SSAValue) -> tuple[str, str] | None:
        """Which process each side of a test on the result of `fork` runs in."""
        abi = self.context.analysis.abi
        forks = getattr(abi, "forks", ())
        flipped = False
        value = cond
        while isinstance(value.owner, TRANSPARENT):
            flipped ^= isinstance(value.owner, arith.XOrIOp)
            value = value.owner.operands[0]
        owner = value.owner
        name = OPCODES.get(opcode_of(owner) or 0) if isinstance(owner, Compute) else None
        if not isinstance(owner, Compute) or name not in ("INT_EQUAL", "INT_NOTEQUAL"):
            return None
        tested, other = owner.inputs
        if constant(tested) == 0:
            tested, other = other, tested
        if constant(other) != 0:
            return None
        while isinstance(tested.owner, Compute) and OPCODES[opcode_of(tested.owner) or 0] in (
            "SUBPIECE", "INT_ZEXT", "INT_SEXT",
        ):  # fmt: skip
            tested = tested.owner.inputs[0]
        if not isinstance(tested.owner, high.CallOp) or tested.owner.callee.data not in forks:
            return None
        zero_is_true = (name == "INT_EQUAL") != flipped
        return ("child", "parent") if zero_is_true else ("parent", "child")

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
            self.tested_loop(op)
            return
        _, closing = found
        carried = list(before.args)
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

    def tested_loop(self, op: scf.WhileOp) -> None:
        """Print a loop that tests before it works."""
        before, after = op.before_region.blocks.first, op.after_region.blocks.first
        assert before is not None and after is not None
        closing = before.last_op
        assert isinstance(closing, scf.ConditionOp)
        handed = closing.operands[1:]
        self.copies(list(zip(before.args, op.arguments, strict=True)))
        outer, self.lines = self.lines, []
        self.depth += 1
        self.body(before)
        head, self.lines = self.lines, []
        self.copies([(a, v) for a, v in zip(after.args, handed, strict=True) if a.uses])
        entering, self.lines = self.lines, []
        self.depth += 1
        self.copies([(r, v) for r, v in zip(op.results, handed, strict=True) if r.uses])
        leaving, self.lines = self.lines, outer
        self.depth -= 2
        work = self.nested(op.after_region, before.args)
        if not head and not leaving:
            test = self.condition(closing.operands[0])[0]
            step = work[-1].strip() if work else ""
            start = self.lines[-1].strip() if self.lines else ""
            counter = step.rstrip(";").removesuffix("++").removesuffix("--").split(" ")[0]
            stepped = step.endswith(("++;", "--;")) or f"{counter} += " in step
            if (
                stepped
                and counter.isidentifier()
                and self.mentions(test, counter)
                and start.startswith(f"{counter} = ")
                and not entering
            ):
                # A start, a test and a step on one variable: a `for`.
                self.lines.pop()
                work.pop()
                self.line(f"for ({start.rstrip(';')}; {test}; {step.rstrip(';')}) {{")
            else:
                self.line(f"while ({test}) {{")
        else:
            self.line("while (1) {")
            self.lines += head
            test = self.condition(closing.operands[0], True)[0]
            if leaving:
                self.line(f"{INDENT}if ({test}) {{")
                self.lines += leaving
                self.line(f"{INDENT}{INDENT}break;")
                self.line(f"{INDENT}}}")
            else:
                self.line(f"{INDENT}if ({test}) break;")
        self.lines += entering
        self.lines += work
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

    def structures(self) -> list[str]:
        """The declarations of the structures this function's parameters point at."""
        out = []
        for name, layout in sorted(self.context.notes.get("structures", {}).items()):
            out.append(f"struct {name} {{")
            end = 0
            for offset, width in layout:
                if offset > end:
                    # Bytes nothing here reads; they keep the next field in its place.
                    out.append(f"{INDENT}uint8_t pad_{end:x}[{offset - end}];")
                out.append(f"{INDENT}{c_type(8 * width)} field_{offset:x};")
                end = offset + width
            out += ["};", ""]
        return out

    def emit(self) -> str:
        self.classify()
        self.find_signs()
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
        kind = "void"
        if returned is not None:
            kind = c_type(bits_of(returned), bool(signature.get("return_signed")))
        keys = self.context.notes.get("parameters", [])
        pointers = self.context.notes.get("parameter_structures", {})
        parameters = ", ".join(
            f"struct {pointers[i]} *{self.parameters.get(i, (f'param_{i + 1}',))[0]}"
            if i in pointers
            else f"{c_type(self.parameters[i][1], ('input', *keys[i][:2]) in self.signed_keys)}"
            f" {self.parameters[i][0]}"
            if i in self.parameters
            else f"uint64_t param_{i + 1}"
            for i in range(int(signature["params"]))
        )
        out = [
            *self.structures(),
            f"{kind} {self.function.sym_name.data}({parameters or 'void'})",
            "{",
        ]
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
