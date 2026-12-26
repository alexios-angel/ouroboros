"""Prints a function's IR as text in a C-like language: what C and Rust share.

`Printer` decides what is written where; a subclass (`c_printer`, `rust_printer`)
says how its language spells a type, a cast, a test or a loop.

A value read once is written where it is read, with as few brackets as
precedence allows. A value read more than once, or one whose reading cannot
be moved past a store or a call, gets a variable. Values a loop carries and
values a branch hands back are variables too, assigned at the end of each
turn or arm; the `merge` pass has already said which of them are the same.

A function whose control flow was not structured is printed block by block,
in whatever way the language has of jumping between blocks.
"""

from __future__ import annotations

import io
import math
from abc import ABC, abstractmethod
from collections.abc import Sequence
from decimal import Context
from fractions import Fraction
from itertools import zip_longest
from string import hexdigits
from typing import cast

from xdsl.dialects import arith, cf, func, scf, ub
from xdsl.dialects.builtin import ModuleOp
from xdsl.ir import Block, Operation, Region, SSAValue

from ouroboros.abi.libraries import Function
from ouroboros.core import floating
from ouroboros.core.languages import Target
from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    NUMBER_OF,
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
    fits,
    opcode_of,
)
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.context import FunctionContext, ops_of
from ouroboros.passes.pcode.merge import identity_loop
from ouroboros.passes.pcode.prototype import library_function
from ouroboros.passes.pcode.rules import match
from ouroboros.passes.pcode.statements import (
    CALLS,
    OPERATORS,
    OPPOSITE,
    REAL_READS,
    SCALARS,
    Statements,
    bits_of,
    fork_sides,
    numbered,
    real_places,
)
from ouroboros.passes.pcode.types import called_as
from ouroboros.sleigh.types import OPCODES

INDENT = "    "
# What is written for a value the program never set. Any number will do.
UNDEFINED = "0 /* undefined */"

# Precedence levels, tightest first. C's and Rust's agree where it matters here.
PRIMARY, UNARY, MULTIPLY, ADD, SHIFT, RELATION, EQUALITY, AND, XOR, OR, LOGIC_AND, LOGIC_OR = range(
    12
)
LOOSEST = 20

# How tightly each binary operator binds.
LEVEL_OF = {
    "*": MULTIPLY, "/": MULTIPLY, "%": MULTIPLY, "+": ADD, "-": ADD, "<<": SHIFT, ">>": SHIFT,
    "<": RELATION, "<=": RELATION, ">": RELATION, ">=": RELATION, "==": EQUALITY,
    "!=": EQUALITY, "&": AND, "^": XOR, "|": OR, "&&": LOGIC_AND, "||": LOGIC_OR,
}  # fmt: skip
# Per two-input operation: its spelling, its level, and whether its inputs
# are read as signed numbers.
BINARY: dict[str, tuple[str, int, bool]] = {
    name: (symbol, LEVEL_OF[symbol], signed) for name, (symbol, signed) in OPERATORS.items()
}
# The operators whose result can need more bits than the numbers it is worked out from.
GROWS = frozenset(("+", "-", "*", "<<"))
# What `math.h` calls the operations on floating-point numbers that C has no operator for.
NAMED_REALS = {
    "FLOAT_NAN": "isnan", "FLOAT_ABS": "fabs", "FLOAT_SQRT": "sqrt",
    "CEIL": "ceil", "FLOOR": "floor", "ROUND": "round",
}  # fmt: skip
_ENDS_A_BODY = fits(scf.YieldOp, scf.ConditionOp, func.ReturnOp)


class Pointer(str):
    """Text the language reads as a pointer, and not as the number an address is. It binds
    at least as tightly as a unary operator."""

    __slots__ = ()


def number(value: int, bits: int, signed: bool = False) -> str:
    value &= (1 << bits) - 1
    if signed and value >> (bits - 1):
        return f"-{number((1 << bits) - value, bits)}"
    return str(value) if value < 1024 else hex(value)


def decimal(value: int, bits: int) -> str | None:
    """The shortest digits that read back as the floating-point number `value` holds the
    bits of; None for one that has none, such as an infinity."""
    known = floating.exact(value, bits // 8)
    if known is None or known != known or floating.encode(known, bits // 8) != value:
        return None
    if isinstance(known, Fraction):
        parts = known.as_integer_ratio()
        shorter = (str(Context(prec=count).divide(*parts)) for count in range(1, 22))
        # What a double says of it is tried first, as `100.0` reads better than `1E+2`.
        tried = (repr(floating.as_float(known)), *shorter)
        digits = next(text for text in tried if floating.encode(floating.read(text), 10) == value)
    elif not math.isfinite(known):
        return None
    else:
        digits = repr(known)
    if bits == 32:
        tried = (f"{known:.{count}g}" for count in range(1, 10))
        digits = next(repr(n) for n in map(float, tried) if floating.encode(n, 4) == value)
    return digits if any(letter in digits for letter in ".eE") else f"{digits}.0"


# The letters C has an escape of its own for that is used here.
ESCAPED = {"\n": "\\n", "\t": "\\t"}


def quote(text: str, greedy: bool = True) -> str:
    """Bytes, given as text of a letter each, as a literal. `greedy` is for C, which takes
    every digit after `\\x` for one of the number: one that such a digit follows is written
    in base eight, where a number has three digits at most."""
    out = io.StringIO()
    for char, after in zip_longest(text, text[1:], fillvalue=""):
        if char in '"\\':
            out.write("\\" + char)
        elif char in ESCAPED:
            out.write(ESCAPED[char])
        elif char.isprintable() and (char.isascii() or ord(char) > 0xFF):
            out.write(char)
        elif greedy and after and after in hexdigits:
            out.write(f"\\{ord(char):03o}")
        else:
            out.write(f"\\x{ord(char):02x}")
    return f'"{out.getvalue()}"'


def is_poison(value: SSAValue) -> bool:
    return isinstance(value.owner, ub.PoisonOp | UndefOp)


class Printer(Statements, ABC):
    """Walks one function's IR and writes it out. A subclass says how its language spells things.
    What is written in place and which variables are signed it decides as `Statements` does."""

    # The language this prints, as `core/languages.py` names it.
    speaks: str
    # Whether `x++` and a `for` with a start, a test and a step exist.
    increments: bool
    counted_loops: bool
    # Whether a number that was widened with its sign has to be read as a signed one.
    keeps_sign: bool
    # The line that opens a loop with no test, and one that tests after it works.
    forever: str
    open_do: str

    @abstractmethod
    def kind(self, bits: int, signed: bool = False) -> str:
        """The type of a whole number of `bits` bits."""

    @abstractmethod
    def real_kind(self, bits: int) -> str:
        """The type of a floating-point number of `bits` bits."""

    @abstractmethod
    def real_number(self, digits: str, bits: int) -> str:
        """The floating-point constant `digits`, which has a point or an exponent."""

    @abstractmethod
    def from_bits(self, text: str, bits: int) -> str:
        """The floating-point number the whole number `text` holds the bits of."""

    @abstractmethod
    def to_bits(self, text: str, bits: int) -> str:
        """The bits of the floating-point number `text`, as a whole number."""

    @abstractmethod
    def real_call(self, name: str, bits: int, arguments: list[str]) -> str:
        """The function `name` of C's `math.h`, asked of numbers of `bits` bits."""

    @abstractmethod
    def array(self, size: int) -> str:
        """The type of `size` bytes kept together."""

    @abstractmethod
    def cast(self, kind: str, text: str) -> tuple[str, int]:
        """`text`, which binds at least as tightly as a unary operator, read as `kind`."""

    @abstractmethod
    def deref(self, kind: str, text: str) -> tuple[str, int]:
        """The `kind` at the address `text`."""

    @abstractmethod
    def element(self, kind: str, base: str, index: str) -> tuple[str, int]:
        """The `index`th `kind` counted from the address `base`."""

    @abstractmethod
    def member(self, base: str, field: str) -> str:
        """A field of the structure the pointer `base` points at."""

    @abstractmethod
    def address(self, text: str) -> tuple[str, int]:
        """The address of the place `text`."""

    @abstractmethod
    def array_start(self, name: str) -> str:
        """The address of the first of the bytes kept together under `name`."""

    @abstractmethod
    def invert(self, text: str) -> str:
        """Every bit of `text` flipped."""

    @abstractmethod
    def negate(self, text: str) -> str:
        """`text` taken from zero."""

    @abstractmethod
    def string(self, text: str) -> str:
        """A string constant."""

    @abstractmethod
    def indirect(self, text: str, returned: str | None, taken: list[str]) -> str:
        """The address `text` as something that can be called with arguments of the types
        `taken`, and gives a `returned`, or nothing anyone reads."""

    @abstractmethod
    def expected(self, kind: str, text: str) -> str:
        """A place holding `text` that a compare-and-exchange can write to."""

    @abstractmethod
    def atomic(self, kind: str, text: str) -> str:
        """The address `text` as that of a `kind` that threads share."""

    def spelled(self, name: str) -> str:
        """A name the program gives something, as the language can write it."""
        return name

    def function_name(self, name: str) -> str:
        """The same for a function, whose name stands for its address."""
        return name

    def settle(self) -> None:
        """What is left to do to the lines and the declarations once all is printed."""

    @abstractmethod
    def truth(self, value: SSAValue, text: str, level: int, negate: bool) -> tuple[str, int]:
        """`text` as the condition of a test, the other way round when `negate` is set."""

    @abstractmethod
    def open_if(self, test: str) -> str: ...

    @abstractmethod
    def break_if(self, test: str) -> str: ...

    @abstractmethod
    def open_while(self, test: str) -> str: ...

    @abstractmethod
    def close_do(self, test: str) -> list[str]:
        """The lines that end a loop which tests after it works."""

    @abstractmethod
    def computed_jump(self, text: str) -> str:
        """A jump to an address worked out as the program runs."""

    @abstractmethod
    def parameter(self, kind: str, name: str) -> str: ...

    @abstractmethod
    def structure_pointer(self, name: str) -> str: ...

    @abstractmethod
    def heading(self, returned: str | None, name: str, parameters: list[str]) -> list[str]:
        """The lines that open the function."""

    @abstractmethod
    def declaration(self, name: str, declared: str) -> str:
        """The line that declares a local variable."""

    @abstractmethod
    def switch(self, op: scf.IndexSwitchOp) -> None:
        """Print a choice among numbered cases."""

    @abstractmethod
    def jump(self, op: Operation) -> None:
        """Print a branch between blocks of a function that was not structured."""

    @abstractmethod
    def blocks(self, region: Region) -> None:
        """Print a region of several blocks that branch to each other."""

    @abstractmethod
    def structures(self) -> list[str]:
        """The declarations of the structures this function's parameters point at."""

    def __init__(self, module: ModuleOp, context: FunctionContext) -> None:
        super().__init__()
        self.context = context
        self.target = Target.of(self.speaks, context.version)
        self.function = next(op for op in module.ops if isinstance(op, func.FuncOp))
        self.language = context.analysis.language
        # The C name of every value that is a variable.
        self.names: dict[SSAValue, str] = {}
        self.shared: dict[str, str] = {}
        self.declared: dict[str, str] = {}
        # The variables that hold floating-point numbers.
        self.real_names: set[str] = set()
        self.parameters: dict[int, tuple[str, int]] = {}
        self.labels: dict[Block, str] = {}
        self.lines: list[str] = []
        self.depth = 1
        self.counter = 0

    # Names

    def fresh(self, bits: int, signed: bool = False, real: bool = False) -> str:
        self.counter += 1
        name = f"local_{self.counter}"
        self.declared[name] = self.real_kind(bits) if real else self.kind(bits, signed)
        if real:
            self.real_names.add(name)
        return name

    def variable(self, value: SSAValue) -> str:
        """The variable a value lives in, made on first asking."""
        if value not in self.names:
            hint = value.name_hint
            if hint and hint[:1] == "m" and hint[1:].isdigit():
                if hint not in self.shared:
                    self.shared[hint] = self.fresh(
                        bits_of(value), hint in self.signed_keys, hint in self.real_keys
                    )
                self.names[value] = self.shared[hint]
            else:
                self.names[value] = self.fresh(
                    bits_of(value), value in self.signed_keys, value in self.real_keys
                )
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

    # Expressions

    def wrap(self, value: SSAValue, level: int) -> str:
        """A value read as a whole number."""
        text, own = self.expression(value)
        if self.is_real(value):
            return self.to_bits(text, bits_of(value))
        if isinstance(text, Pointer):
            text, own = self.cast(self.kind(bits_of(value)), text)
        return f"({text})" if own > level else text

    def located(self, value: SSAValue, level: int = UNARY) -> str:
        """A value read as the address of something: a pointer where it is one already."""
        text, own = self.expression(value)
        if not isinstance(text, Pointer):
            return self.wrap(value, level)
        return Pointer(f"({text})") if own > level else text

    def real(self, value: SSAValue, level: int) -> str:
        """A value read as a floating-point number."""
        bits, known = bits_of(value), constant(value)
        if known is not None and (digits := decimal(known, bits)) is not None:
            number = self.real_number(digits, bits)
            return f"({number})" if digits[0] == "-" and level < UNARY else number
        if not self.is_real(value):
            return self.from_bits(self.wrap(value, LOOSEST), bits)
        text, own = self.expression(value)
        return f"({text})" if own > level else text

    def read(self, value: SSAValue, real: bool, level: int = LOOSEST) -> str:
        return self.real(value, level) if real else self.wrap(value, level)

    def signed(self, value: SSAValue, level: int) -> str:
        """A value read as a signed number."""
        known = constant(value)
        if known is not None:
            return self.literal(known, bits_of(value), signed=True)
        if self.is_signed(value):
            return self.wrap(value, level)
        inner, kind = value, self.kind(bits_of(value), signed=True)
        if value in self.inline:
            cut, widened = match(value, "SUBPIECE"), match(value, "INT_SEXT")
            if cut is not None and constant(cut[1]) == 0:
                # A cut followed by a signed reading is one cast.
                inner = cut[0]
            if widened is not None:
                # So is a widening that copies the sign.
                text, own = self.cast(kind, self.signed(widened[0], UNARY))
                return f"({text})" if own > level else text
        text, own = self.cast(kind, self.wrap(inner, UNARY))
        return f"({text})" if own > level else text

    def cases(self, op: cf.SwitchOp | scf.IndexSwitchOp) -> tuple[str, list[int]]:
        """What a `switch` goes by, as text, and the number of each case."""
        flag, signed, numbers = numbered(op)
        return self.signed(flag, LOOSEST) if signed else self.wrap(flag, LOOSEST), numbers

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
        return self.truth(value, text, level, negate)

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
        text = self.wrap(left, inner)
        if symbol in ("<<", ">>") and constant(left) is not None:
            # A constant by itself is as wide as its digits need, and not as `left` is.
            text = self.shifted(text, bits_of(left))
        return f"{text} {symbol} {self.wrap(right, inner - 1)}", level

    def shifted(self, text: str, bits: int) -> str:
        """The constant `text` as a number of `bits` bits, to be shifted."""
        return text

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
        if type(op) in NUMBER_OF:
            # A p-code computation, as most operations are. Its class is under none of
            # the ones asked about below, so nothing is lost by asking this first.
            return self.computed(cast(Compute, op), bits)
        if isinstance(op, ConstOp):
            return self.literal(op.number, bits), PRIMARY
        if isinstance(op, arith.ConstantOp):
            return str(getattr(getattr(op.value, "value", None), "data", 0)), PRIMARY
        if isinstance(op, ub.PoisonOp | UndefOp):
            return UNDEFINED, PRIMARY
        if isinstance(op, InputOp):
            return self.given(op, bits)
        if isinstance(op, high.VarOp):
            name = self.local(op)
            return (self.array_start(name), PRIMARY) if self.is_array(op) else self.address(name)
        if isinstance(op, high.SymbolOp):
            return self.named(op)
        if isinstance(op, BoolOp | arith.TruncIOp | arith.XOrIOp):
            return self.condition(value)
        if isinstance(op, IndexCastUIOp):
            return self.expression(op.input)
        if isinstance(op, LoadOp):
            return self.place(op.address, bits, self.gives_real(op))
        if isinstance(op, high.NamedOp):
            return Pointer(op.text.data), PRIMARY
        if isinstance(op, high.MemberOp):
            return self.address(self.member(self.wrap(op.base, PRIMARY), op.field.data))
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

    def named(self, op: high.SymbolOp) -> tuple[str, int]:
        """The address of something the program names."""
        name = self.spelled(op.symbol.data)
        if op.text is not None:
            return Pointer(self.string(op.text.data)), PRIMARY
        if self.context.analysis.program.function_at(op.address.data) is not None:
            return self.function_name(op.symbol.data), PRIMARY
        start = self.array_start(name), PRIMARY
        if op.size is None or op.size.data in SCALARS:
            start = self.address(name)
        if op.offset is None or not op.offset.data:
            return start
        text = start[0]
        if isinstance(text, Pointer):
            text, _ = self.cast(self.kind(bits_of(op.result)), text)
        return f"{text} + {op.offset.data}", ADD

    def part(self, op: high.SymbolOp, kind: str, width: int) -> tuple[str, int]:
        """The `kind`, `width` bytes wide, that is so far into a global object."""
        assert op.offset is not None and op.size is not None
        whole, offset = op.size.data in SCALARS, op.offset.data
        name = self.spelled(op.symbol.data)
        start = self.address(name)[0] if whole else self.array_start(name)
        if not offset:
            return self.deref(kind, start)
        if offset % width == 0:
            return self.element(kind, start, str(offset // width))
        return self.deref(kind, f"({self.named(op)[0]})")

    def given(self, op: InputOp, bits: int) -> tuple[str, int]:
        """What a register held when the function was entered, a parameter as a rule."""
        name, level = self.input_name(op)
        if self.gives_real(op) and level == UNARY:
            # The low half of a `double`: a `float` some of the code reads from it.
            whole = self.cast(self.kind(bits), self.to_bits(name, 64))[0]
            return self.from_bits(whole, bits), PRIMARY
        return self.cast(self.kind(bits), name) if level == UNARY else (name, PRIMARY)

    def computed(self, op: Compute, bits: int) -> tuple[str, int]:
        name = OPCODES[opcode_of(op) or 0]
        inputs = op.inputs
        if name in REAL_READS or name == "INT2FLOAT":
            return self.on_reals(name, inputs, bits)
        if name in BINARY:
            return self.on_two(name, inputs, bits)
        first = inputs[0]
        if name == "COPY":
            return self.expression(first)
        if name == "INT_ZEXT":
            if self.is_signed(first):
                # Widening a signed variable in C would copy its sign bit.
                narrow, _ = self.cast(self.kind(bits_of(first)), self.wrap(first, UNARY))
                return self.cast(self.kind(bits), narrow)
            return self.cast(self.kind(bits), self.wrap(first, UNARY))
        if name == "INT_SEXT":
            # Its sign is copied when it is widened, whatever the type it is widened to.
            return self.cast(self.kind(bits, self.keeps_sign), self.signed(first, UNARY))
        if name == "SUBPIECE":
            shift = 8 * (constant(inputs[1]) or 0)
            inner = f"({self.wrap(first, UNARY)} >> {shift})" if shift else self.wrap(first, UNARY)
            return self.cast(self.kind(bits), inner)
        if name == "PIECE":
            low = bits_of(inputs[1])
            high_part = f"{self.cast(self.kind(bits), self.wrap(first, UNARY))[0]} << {low}"
            return f"{high_part} | {self.wrap(inputs[1], UNARY)}", OR
        if name == "INT_NEGATE":
            return self.wrapped(self.invert(self.wrap(first, UNARY)), UNARY, bits)
        if name == "INT_2COMP":
            return self.wrapped(self.negate(self.wrap(first, UNARY)), UNARY, bits)
        if name == "BOOL_NEGATE":
            return self.condition(first, True)
        # Everything else is written as a call of the operation's name.
        arguments = ", ".join(self.wrap(v, LOOSEST) for v in inputs)
        return f"{self.operation(name, bits_of(first))}({arguments})", PRIMARY

    def on_two(self, name: str, inputs: Sequence[SSAValue], bits: int) -> tuple[str, int]:
        """An operation on two whole numbers that the language has a sign for."""
        symbol, level, signed = BINARY[name]
        k = constant(inputs[1])
        if k is not None and name == "INT_ADD" and k >> (bits - 1):
            # Adding a negative constant reads better as a subtraction.
            text = f"{self.wrap(inputs[0], ADD)} - {self.literal(-k, bits)}"
            return self.wrapped(text, ADD, bits)
        if k is not None and name in ("INT_AND", "INT_OR", "INT_XOR"):
            known = self.literal(k, bits) if k >> 64 else hex(k)
            return f"{self.wrap(inputs[0], UNARY)} {symbol} {known}", level
        text, level = self.binary(symbol, level, signed, inputs)
        if signed and level in (MULTIPLY, SHIFT):
            # The result goes back to being an unsigned value.
            return self.cast(self.kind(bits), f"({text})")
        return self.wrapped(text, level, bits) if symbol in GROWS else (text, level)

    def operation(self, name: str, bits: int) -> str:
        """The name an operation on numbers of `bits` bits is called by where the language
        has no sign for it."""
        return name

    def leave(self) -> str:
        """The statement that ends a function which gives nothing back."""
        return "return;"

    def wrapped(self, text: str, level: int, bits: int) -> tuple[str, int]:
        """The result of arithmetic, `text`, cut to the `bits` bits it is worked out in."""
        return text, level

    def literal(self, value: int, bits: int, signed: bool = False) -> str:
        """A whole number, as the language writes one of `bits` bits."""
        return number(value, bits, signed)

    def on_reals(self, name: str, inputs: Sequence[SSAValue], bits: int) -> tuple[str, int]:
        """An operation on floating-point numbers, or one that makes a number one."""
        first = inputs[0]
        if name in BINARY:
            symbol, level, _ = BINARY[name]
            return f"{self.real(first, level)} {symbol} {self.real(inputs[1], level - 1)}", level
        if name == "INT2FLOAT":
            # A number widened from an unsigned one has no sign to read.
            widened = match(first, "INT_ZEXT") if first in self.inline else None
            whole = self.wrap(widened[0], UNARY) if widened else self.signed(first, UNARY)
            return self.cast(self.real_kind(bits), whole)
        if name == "FLOAT2FLOAT":
            return self.cast(self.real_kind(bits), self.real(first, UNARY))
        if name == "TRUNC":
            return self.cast(self.kind(bits, signed=True), self.real(first, UNARY))
        if name == "FLOAT_NEG":
            return f"-{self.real(first, UNARY - 1)}", UNARY
        called = NAMED_REALS[name]
        return self.real_call(called, bits_of(first), [self.real(first, LOOSEST)]), PRIMARY

    # Memory

    def local(self, op: high.VarOp) -> str:
        offset, size = op.offset.data, op.size.data
        name = f"frame_{-offset:x}" if offset < 0 else f"stack_{offset:x}"
        if name not in self.declared:
            scalar = size in SCALARS
            real = scalar and ("frame", offset) in self.real_keys
            kind = self.real_kind if real else self.kind
            self.declared[name] = kind(8 * size) if scalar else self.array(size)
        return name

    def is_array(self, op: high.VarOp) -> bool:
        return op.size.data not in SCALARS

    def place(self, address: SSAValue, bits: int, real: bool = False) -> tuple[str, int]:
        """The C text of the `bits` wide thing at an address."""
        owner = address.owner
        kind = self.real_kind(bits) if real else self.kind(bits)
        if isinstance(owner, high.VarOp) and not self.is_array(owner):
            name = self.local(owner)
            if 8 * owner.size.data == bits:
                return name, PRIMARY
        if isinstance(owner, high.MemberOp) and 8 * owner.size.data == bits:
            if owner.alias.data:
                pointer = bits == 8 * self.context.analysis.pointer_size
                return Pointer(owner.alias.data) if pointer else owner.alias.data, PRIMARY
            return self.member(self.located(owner.base, PRIMARY), owner.field.data), PRIMARY
        if isinstance(owner, high.SymbolOp) and owner.text is None:
            size = bits // 8 if owner.size is None else owner.size.data
            if 8 * size == bits and size in SCALARS and not real:
                return self.spelled(owner.symbol.data), PRIMARY
            if owner.size is not None:
                return self.part(owner, kind, bits // 8)
        if isinstance(owner, high.ArrayIndexOp) and 8 * owner.scale.data == bits:
            return self.element(kind, self.located(owner.base), self.index(owner.index))
        sides = match(address, "INT_ADD") if address in self.inline else None
        array = sides[0].owner if sides is not None else None
        if sides is not None and isinstance(array, high.VarOp) and self.is_array(array):
            index, over = divmod(constant(sides[1]) or 0, bits // 8)
            if index and not over and 8 * array.size.data > index * bits:
                return self.element(kind, self.located(sides[0]), str(index))
        return self.deref(kind, self.located(address))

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
        assert isinstance(op, high.CallOp | CallOp | CallIndOp | CallOtherOp)
        if isinstance(op, CallOtherOp):
            return self.named_call(op.userop.data, op.inputs, set())
        arguments = op.arguments
        reals = {index.data for index in op.reals or ()}
        if isinstance(op, high.CallOp):
            return self.named_call(op.callee.data, arguments, reals)
        if isinstance(op, CallOp):
            callee = f"FUN_{op.target.data:08x}"
        else:
            used = op.results[0] if op.results and op.results[0].uses else None
            kind = self.real_kind if self.gives_real(op) else self.kind
            taken = [
                (self.real_kind if i in reals else self.kind)(bits_of(value))
                for i, value in enumerate(arguments)
            ]
            returned = None if used is None else kind(bits_of(used))
            callee = self.indirect(self.located(op.callee), returned, taken)
        written = [self.read(value, i in reals) for i, value in enumerate(arguments)]
        return f"{callee}({', '.join(written)})"

    def named_call(self, callee: str, arguments: Sequence[SSAValue], reals: set[int]) -> str:
        """A call of a function that has a name: the program's own, or a library's. What
        the kernel is asked for is written as the library's function that asks for it."""
        program = self.context.analysis.program
        described = library_function(program, callee)
        written = [
            self.real(value, LOOSEST) if i in reals else self.passed(value, i, described)
            for i, value in enumerate(arguments)
        ]
        shapes = {} if described else called_as(program, callee).get("structures", {})
        for index, shape in shapes.items():
            if int(index) < len(arguments):
                text = self.located(arguments[int(index)])
                written[int(index)] = self.cast(self.structure_pointer(shape), text)[0]
        if callee.startswith("atomic_"):
            written[0] = self.atomic(self.kind(bits_of(arguments[-1])), self.located(arguments[0]))
        if callee == "atomic_compare_exchange_strong":
            # C wants the expected value in a place it can write what it found to.
            written[1] = self.expected(self.kind(bits_of(arguments[1])), written[1])
        if described is None:
            return f"{self.function_name(callee)}({', '.join(written)})"
        self.name_constants(described, arguments, written)
        return self.given_back(f"{described.name}({', '.join(written)})", described)

    def passed(self, value: SSAValue, index: int, described: Function | None) -> str:
        """A whole number or an address as the `index`th argument of a call."""
        return self.wrap(value, LOOSEST)

    def given_back(self, text: str, described: Function) -> str:
        """A call of a library's function, `text`, as what the function gives."""
        return text

    def name_constants(
        self, described: Function, arguments: Sequence[SSAValue], written: list[str]
    ) -> None:
        """Write a constant passed where the library's header names constants by that name."""
        for index, names in described.constants.items():
            number = constant(arguments[index]) if index < len(arguments) else None
            if number is not None:
                bits = bits_of(arguments[index])
                signed = number - (1 << bits) if number >> (bits - 1) else number
                written[index] = names.spell(signed) or names.spell(number) or written[index]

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
            # A sum of floating-point numbers is rounded at each step, so it may not.
            simple = " " not in rest or (rest[0] == "(" and rest.find(")") == len(rest) - 1)
            longer = symbol == "+" and name not in self.real_names
            if not simple and (not longer or any(c in rest for c in "*/%&|^<>?")):
                continue
            if rest == "1" and symbol in "+-" and self.increments:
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
                text = self.literal(known, bits_of(source), signed=True)
            elif self.is_real(target):
                text = self.real(source, LOOSEST)
            else:
                text = self.bare(self.wrap(source, LOOSEST), bits_of(target))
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
                parked = self.fresh(bits_of(source), real=self.is_real(source))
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

    def kept(self, op: Operation) -> None:
        """Assign what `op` works out to its variable, when it has one of its own."""
        if op.results and op.results[0] not in self.inline and op.results[0].uses:
            text = self.fitted(op, self.written(op)[0])
            self.assign(self.variable(op.results[0]), text)

    def fitted(self, op: Operation, text: str) -> str:
        """`text`, which works out the result of `op`, as the kind of number the variable
        it is kept in holds."""
        bits = bits_of(op.results[0])
        if isinstance(text, Pointer):
            text = self.cast(self.kind(bits), text)[0]
        wanted, given = self.is_real(op.results[0]), self.gives_real(op)
        if wanted == given:
            return text if wanted else self.bare(text, bits)
        convert = self.from_bits if wanted else self.to_bits
        return convert(text, bits)

    def bare(self, text: str, bits: int) -> str:
        """`text` without the cast to a number of `bits` bits that what it is written to
        makes anyway."""
        lead = f"({self.kind(bits)})("
        if not text.startswith(lead) or text[-1] != ")":
            return text
        inner = text[len(lead) : -1]
        depth = 0
        for char in inner:
            depth += (char == "(") - (char == ")")
            if depth < 0:
                return text
        return inner

    def statement(self, op: Operation) -> None:
        if not self.is_statement(op):
            self.kept(op)  # most operations, and none of the classes asked about below
        elif isinstance(op, StoreOp):
            real, bits = self.stores_real(op), bits_of(op.value)
            target, _ = self.place(op.address, bits, real)
            text = self.read(op.value, real)
            self.line(f"{target} = {text if real else self.bare(text, bits)};")
        elif isinstance(op, CALLS):
            used = [result for result in op.results if result.uses]
            if used:
                self.line(f"{self.variable(used[0])} = {self.fitted(op, self.call(op))};")
                for extra in used[1:]:
                    self.line(f"{self.variable(extra)} = {UNDEFINED};")
            else:
                self.line(f"{self.call(op)};")
        elif isinstance(op, ReturnOp):
            if not op.values:
                self.line(self.leave())
            elif not is_poison(op.values[0]):
                value, real = op.values[0], op.returns_real is not None
                text = self.read(value, real)
                self.line(f"return {text if real else self.bare(text, bits_of(value))};")
        elif isinstance(op, scf.IfOp):
            self.branch(op)
        elif isinstance(op, scf.IndexSwitchOp):
            self.switch(op)
        elif isinstance(op, scf.WhileOp):
            self.loop(op)
        elif isinstance(op, BranchIndOp):
            self.line(self.computed_jump(self.wrap(op.target, UNARY)))
        elif isinstance(op, cf.BranchOp | cf.ConditionalBranchOp | cf.SwitchOp):
            self.jump(op)
        else:
            self.kept(op)

    def body(self, block: Block, results: Sequence[SSAValue] = ()) -> None:
        """Print a block, then hand its yielded values to `results`."""
        for op in block.ops:
            if not _ENDS_A_BODY(type(op)):
                self.statement(op)
            elif isinstance(op, scf.YieldOp):
                self.copies([(r, v) for r, v in zip(results, op.operands, strict=True) if r.uses])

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
        self.line(self.open_if(self.condition(op.cond, negate)[0]))
        self.lines += then
        if otherwise:
            self.line("} else {")
            self.lines += otherwise
        self.line("}")

    def fork_sides(self, cond: SSAValue) -> tuple[str, str] | None:
        return fork_sides(cond, getattr(self.context.analysis.abi, "forks", ()))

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
        self.line(self.open_do)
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
        for closing_line in self.close_do(text):
            self.line(closing_line)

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
                self.counted_loops
                and stepped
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
                self.line(self.open_while(test))
        else:
            self.line(self.forever)
            self.lines += head
            test = self.condition(closing.operands[0], True)[0]
            if leaving:
                self.line(INDENT + self.open_if(test))
                self.lines += leaving
                self.line(f"{INDENT}{INDENT}break;")
                self.line(f"{INDENT}}}")
            else:
                self.line(INDENT + self.break_if(test))
        self.lines += entering
        self.lines += work
        self.line("}")

    # The whole function

    def emit(self) -> str:
        region = self.function.body
        ops = ops_of(region)
        self.classify(ops)
        self.find_signs(ops)
        signature = self.context.notes.get("signature", {"params": 0, "returns": False})
        keys = self.context.notes.get("parameters", [])
        self.find_reals(ops, real_places(self.context))
        first = region.blocks.first
        assert first is not None
        if first.next_block is None:
            self.body(first)
        else:
            self.blocks(region)
        returned = next(
            (op.values[0] for op in ops if isinstance(op, ReturnOp) and op.values),
            None,
        )
        kind = None
        if returned is not None:
            kind = self.kind(bits_of(returned), bool(signature.get("return_signed")))
            if signature.get("returns_real"):
                kind = self.real_kind(bits_of(returned))
        pointers = self.context.notes.get("parameter_structures", {})
        parameters = []
        for i in range(int(signature["params"])):
            name, bits = self.parameters.get(i, (f"param_{i + 1}", 64))
            if i in signature.get("reals", ()):
                wide = self.real_kind(bits)
            elif i in pointers:
                wide = self.structure_pointer(pointers[i])
            else:
                signed = i in self.parameters and ("input", *keys[i][:2]) in self.signed_keys
                wide = self.kind(bits, signed)
            parameters.append(self.parameter(wide, name))
        self.settle()
        out = [
            *self.structures(),
            *self.heading(kind, self.function.sym_name.data, parameters),
        ]
        for name, declared in self.declared.items():
            out.append(INDENT + self.declaration(name, declared))
        if self.declared:
            out.append("")
        note = self.context.notes.get("structured")
        if note:
            out.append(f"{INDENT}/* not structured: {note} */")
        return "\n".join([*out, *self.lines, "}"]) + "\n"
