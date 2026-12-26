"""Writes the conversions that C does not make by itself where the tree means them.

An expression of the `c` dialect has the type its value is meant to have. The text it is
printed as has the type C gives it, by rules of C's own: what is narrower than an `int` is
worked out as an `int`, both sides of an operator are made one type, and a constant is no
wider than its digits need. Where the two types differ the values may differ too: `a + b` of
two bytes goes past 255, and `x << 40` of an `int` loses its top. Nor does C take a number
for an address, or the address of one thing for that of another.

This pass goes over each expression from the inside outwards and keeps what C makes of every
part of it. It writes a cast where C's value would not be the tree's, and only there: the low
bits of a sum are right whatever C works it out as, so a sum that is only stored or masked
needs none. It runs last, as the casts would hide what the passes before it look for.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import cache, reduce
from typing import Any, ClassVar, NamedTuple

from xdsl.context import Context
from xdsl.dialects.builtin import ArrayAttr, Builtin, ModuleOp, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue
from xdsl.parser import Parser

from ouroboros.abi.libraries import BUILT_IN, Function
from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import c, cs
from ouroboros.passes.clike.evaluate import REAL, Kind, common, promoted, stored
from ouroboros.passes.clike.evaluate import typed as sized
from ouroboros.passes.clike.idioms import read_of
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode.prototype import library_function
from ouroboros.passes.pcode.to_clike import CODE

INT = c.IntType.of(32, True)
VOID = c.PointerType(c.VoidType())
BYTES = c.PointerType(c.IntType.of(8))
# Operators whose low bits depend on the low bits of their sides alone.
LOW = frozenset({"+", "-", "*", "&", "|", "^"})
JOINS = frozenset({"&&", "||"})
EQUAL = frozenset({"==", "!="})
# The types a library's header names that are no pointers, by the letter it says of each.
LETTERS = {"i": True, "u": False}


class Given(NamedTuple):
    """What C makes of the text of an expression: the type it has, and whether its value is
    the one the tree means. Where it is not, it is so in the low bits: in as many as the
    tree's own type has."""

    kind: Attribute
    exact: bool = True


def shape(kind: Attribute) -> Kind:
    """A number's type as the interpreter of the dialect has it."""
    kind = c.bare(kind)
    if isinstance(kind, c.IntType):
        return (kind.bits.data, bool(kind.signed.data), 0)
    if isinstance(kind, c.FloatType):
        return (kind.width.data, False, REAL)
    return (64, False, 1)


def number_type(kind: Kind) -> Attribute:
    bits, signed, what = kind
    return c.FloatType.of(bits) if what == REAL else c.IntType.of(bits, signed)


def bits(kind: Attribute) -> int:
    return shape(kind)[0]


def is_signed(kind: Attribute) -> bool:
    return shape(kind)[1]


def is_real(kind: Attribute) -> bool:
    return isinstance(c.bare(kind), c.FloatType)


def is_pointer(kind: Attribute) -> bool:
    return isinstance(c.bare(kind), c.PointerType)


def plain(kind: Attribute) -> Attribute:
    """A type without the names it is written by, all the way down, but for one of which
    nothing else is known."""
    if isinstance(kind, c.NamedType) and isinstance(kind.canonical, c.VoidType):
        return kind
    kind = c.bare(kind)
    if isinstance(kind, c.PointerType):
        return c.PointerType(plain(kind.pointee))
    if isinstance(kind, c.FunctionType):
        return c.FunctionType(plain(kind.returns), ArrayAttr(plain(one) for one in kind.params))
    return kind


def is_global_array(value: SSAValue) -> bool:
    """Whether a value is where an array of the program begins."""
    read = value.owner
    named = isinstance(read, c.ReadOp) and isinstance(read.place.owner, c.NameOp)
    return named and isinstance(c.bare(c.held(read.place)), c.ArrayType)


def alike(given: Attribute, wanted: Attribute, cplusplus: bool) -> bool:
    """Whether a pointer of one type goes where one of the other does: they point at the
    same, or one of them at nothing said, which C++ takes of the second alone. Numbers of
    one width that differ in their sign pass in C, as a `char` and a byte do."""
    a, b = plain(given), plain(wanted)
    if a == b or b == VOID:
        return True
    if cplusplus or a == VOID:
        return not cplusplus
    assert isinstance(a, c.PointerType) and isinstance(b, c.PointerType)
    inner = (a.pointee, b.pointee)
    return all(isinstance(kind, c.IntType) for kind in inner) and bits(inner[0]) == bits(inner[1])


def rounder(text: str) -> str:
    """A number written in hexadecimal written in decimal instead where no more of its
    decimal digits are other than 0 than of its hexadecimal digits are other than 0
    and f, as 1000000007, 86400 or 1200 read best, and not 0x400, 0xffff or an address.
    After rev.ng's choice of base by the digits."""
    if not text.startswith("0x"):
        return text
    digits = str(int(text, 16))
    uneven = sum(digit != "0" for digit in digits)
    return digits if uneven <= sum(digit not in "0f" for digit in text[2:]) else text


def literal(value: int, kind: Attribute, mask: bool = False) -> str:
    """A whole number as the listing writes it: a `mask` in hexadecimal. The digits of a
    large one say what C takes it for only in hexadecimal, so in decimal a letter does."""
    size, signed = bits(kind) if isinstance(c.bare(kind), c.IntType) else 64, is_signed(kind)
    if -1 << 63 <= value < 0:
        under = -value
        if under == 1 << 31 or under == 1 << 63:
            return f"INT{under.bit_length()}_MIN"
        # A minus sign before an unsigned constant would leave it a large number.
        return f"-{rounder(_digits(under))}{'LL' if under >> 31 else ''}"
    value &= (1 << size) - 1
    if value >> 64:
        return f"((uint128_t){hex(value >> 64)} << 64 | {hex(value & (1 << 64) - 1)})"
    text = hex(value) if mask else rounder(_digits(value))
    return f"{text}U" if value >> 31 and text[:2] != "0x" and not signed else text


def _digits(value: int) -> str:
    return str(value) if value < 1024 else hex(value)


def literal_type(value: int, kind: Attribute, mask: bool = False) -> Attribute:
    """What C takes the text `literal` gives for."""
    text = literal(value, kind, mask)
    size = value.bit_length() if value >= 0 else (-value - 1).bit_length()
    if size > 64 or value < -1 << 63:
        return c.IntType.of(128)
    if size < 32:
        return INT
    unsigned = value >= 0 and (text[-1] == "U" or (text[:2] == "0x" and size in (32, 64)))
    return c.IntType.of(32 if size == 32 and unsigned else 64, not unsigned)


@cache
def _context() -> Context:
    context = Context()
    context.load_dialect(Builtin)
    context.load_dialect(c.C)
    return context


def written_type(program: ProgramDB, name: str) -> c.FunctionType | None:
    """What a function of the program takes and gives, by the C it was last written as, or
    else by the sizes found for it."""
    found = stored(program, name)
    if found is not None and "type" in found:
        made = Parser(_context(), found["type"]).parse_attribute()
        assert isinstance(made, c.FunctionType)
        return made
    return sized(program, name)


def header_type(text: str, letter: str) -> Attribute:
    """A type as a header names it, with what is known of it: `size_t`, `const char *`."""
    name = StringAttr(text)
    if "(" in text:
        return c.NamedType(name, c.PointerType(c.NamedType(name, c.VoidType())))
    if text.endswith("*"):
        inner = text.removesuffix("*").strip().removeprefix("const ").removesuffix(" const")
        known = {"void": c.VoidType(), "char": c.IntType.of(8, True)}
        held = header_type(inner, "") if inner.endswith("*") else known.get(inner)
        pointee = held or c.NamedType(StringAttr(inner), c.VoidType())
        return c.NamedType(name, c.PointerType(pointee))
    if letter[:1] in LETTERS:
        return c.NamedType(name, c.IntType.of(8 * int(letter[1:]), LETTERS[letter[0]]))
    if letter[:1] == "f":
        return c.NamedType(name, c.FloatType.of(8 * int(letter[1:])))
    if letter[:1] == "p":
        # A list of arguments that vary.
        return VOID
    return c.VoidType() if text == "void" else c.NamedType(name, c.VoidType())


def header_types(described: Function) -> c.FunctionType:
    """What a library function takes and gives, by its header."""
    letters = described.takes or ("",) * len(described.parameters)
    pairs = zip(described.parameters, letters, strict=True)
    taken = [header_type(kind, letter) for (kind, _), letter in pairs]
    return c.FunctionType(header_type(described.returns, described.gives), ArrayAttr(taken))


def type_of(function: c.FuncOp) -> c.FunctionType:
    """What a function takes and gives."""
    taken = [c.held(op.result) for op in function.walk() if isinstance(op, c.ParamOp)]
    return c.FunctionType(function.returns, ArrayAttr(taken))


class Converter:
    """Goes over the expressions of one function."""

    def __init__(
        self, function: c.FuncOp, context: FunctionContext, beside: Mapping[str, c.FunctionType]
    ) -> None:
        self.function = function
        # What the functions written with this one take and give, by name.
        self.beside = beside
        self.context = context
        self.program = context.analysis.program
        self.word = 8 * context.analysis.pointer_size
        self.cplusplus: bool = context.options.get("c_convert", {}).get("cplusplus", False)
        self.given: dict[SSAValue, Given] = {}

    def convert(self) -> None:
        """Write the casts."""
        for op in list(self.function.walk()):
            handler = self.HANDLERS.get(type(op))
            if handler is not None:
                self.given[op.results[0]] = handler(self, op)
            elif isinstance(op, c.YieldOp):
                self.yielded(op)

    # Writing casts

    def of(self, op: Operation, index: int) -> Given:
        return self.given[op.operands[index]]

    def cast(self, op: Operation, index: int, kind: Attribute) -> Given:
        """Write an operand of `op` with a cast to `kind`."""
        value = op.operands[index]
        inner = value.owner
        if isinstance(inner, c.CastOp) and is_pointer(kind) and self.is_of_address(inner):
            value = inner.operand
        made = c.CastOp(operands=[value], result_types=[kind])
        block = op.parent_block()
        assert block is not None
        block.insert_op_before(made, op)
        op.operands[index] = made.result
        if isinstance(inner, c.CastOp) and not inner.result.uses:
            inner.detach()
            inner.erase()
        self.given[made.result] = Given(c.bare(kind))
        return self.given[made.result]

    def is_of_address(self, cast: c.CastOp) -> bool:
        """Whether a cast makes an address a number, which is then as wide as an address:
        what cuts one is a cast of that number."""
        return is_pointer(self.given[cast.operand].kind)

    def exact(self, op: Operation, index: int) -> Given:
        """An operand as the value the tree means."""
        given = self.of(op, index)
        return given if given.exact else self.cast(op, index, op.operands[index].type)

    def truth(self, op: Operation, index: int) -> None:
        """An operand asked whether it is 0: the bits past the tree's own would count."""
        given = self.of(op, index)
        if not is_pointer(given.kind) and bits(given.kind) > bits(op.operands[index].type):
            self.exact(op, index)

    def fit(self, op: Operation, index: int, wanted: Attribute) -> None:
        """An operand put where a `wanted` goes, as an assignment or a call puts it."""
        value, given = op.operands[index], self.of(op, index)
        if isinstance(c.bare(wanted), c.VoidType | c.StructType):
            # Nothing is known of the type but its name.
            if isinstance(wanted, c.NamedType) and not isinstance(value.owner, c.ConstOp):
                self.cast(op, index, wanted)
        elif is_pointer(wanted):
            nothing = isinstance(value.owner, c.ConstOp) and value.owner.value.data == 0
            same = is_pointer(given.kind) and alike(given.kind, wanted, self.cplusplus)
            # What a global's elements are is settled by every use of it, so each says its own.
            same = same and not (is_global_array(value) and plain(wanted) == BYTES)
            if not nothing and not same:
                self.address(op, index)
                self.cast(op, index, wanted)
        elif is_pointer(given.kind):
            self.cast(op, index, wanted)
        elif is_real(wanted) or bits(value.type) < bits(wanted):
            self.exact(op, index)

    def address(self, op: Operation, index: int) -> None:
        """An operand about to be made an address: all the bits of one are asked for."""
        if not is_pointer(self.of(op, index).kind) and bits(op.operands[index].type) < self.word:
            self.exact(op, index)

    def reached(self, op: Operation, index: int, held: Attribute) -> None:
        """An operand that something of the type `held` is read or written through."""
        given = self.of(op, index)
        if not is_pointer(given.kind) or plain(given.kind) != c.PointerType(plain(held)):
            self.address(op, index)
            self.cast(op, index, c.PointerType(held))

    # Statements

    def yielded(self, op: c.YieldOp) -> None:
        """What a statement needs of its expression."""
        region, statement = op.parent_region(), op.parent_op()
        if isinstance(statement, c.ReturnOp):
            self.fit(op, 0, self.function.returns)
        elif isinstance(statement, c.LocalOp):
            self.started(op, c.held(statement.result))
        elif isinstance(statement, c.SwitchOp):
            self.exact(op, 0)
        elif isinstance(statement, c.GotoOp):
            self.fit(op, 0, VOID)
        elif region is getattr(statement, "cond", None):
            self.truth(op, 0)

    def started(self, op: c.YieldOp, held: Attribute) -> None:
        """What a variable starts as."""
        value = op.value.owner
        if not isinstance(held, c.ArrayType):
            self.fit(op, 0, held)
        elif isinstance(value, c.ListOp):
            for index in range(len(value.elements)):
                self.fit(value, index, held.element)

    # Leaves and places

    def constant(self, op: c.ConstOp) -> Given:
        kind = op.result.type
        if is_real(kind) or kind == c.BOOL:
            return Given(kind)
        return Given(literal_type(op.value.data, kind, is_mask(op)))

    def name(self, op: c.NameOp) -> Given:
        kind, text = op.result.type, op.text.data
        if kind == CODE:
            found = self.declared(text)
            return Given(kind if found is None else c.PointerType(found))
        if text.endswith(")"):
            # The block of the thread that runs, which a function gives the address of.
            return Given(VOID)
        # The value of a macro is an `int`.
        return Given(INT if isinstance(kind, c.IntType) and not text.startswith(UNSET) else kind)

    def itself(self, op: Operation) -> Given:
        return Given(c.bare(op.results[0].type))

    def read(self, op: c.ReadOp) -> Given:
        held = c.bare(c.held(op.place))
        if self.given.get(op.place) == Given(VOID):
            return Given(VOID)
        if isinstance(held, c.ArrayType):
            return Given(c.PointerType(held.element))
        return Given(held, is_pointer(held) or shape(held) == shape(op.result.type))

    def addressed(self, op: c.AddrOp) -> Given:
        return Given(c.PointerType(c.held(op.place)))

    def deref(self, op: c.DerefOp) -> Given:
        held = c.held(op.result)
        if not isinstance(held, c.VoidType):
            self.reached(op, 0, held)
        return Given(held)

    def subscript(self, op: c.SubscriptOp) -> Given:
        self.reached(op, 0, c.held(op.result))
        self.exact(op, 1)
        return Given(c.held(op.result))

    def compound(self, op: c.CompoundOp) -> Given:
        self.fit(op, 0, c.held(op.result))
        return Given(c.held(op.result))

    # Operators

    def assign(self, op: c.AssignOp) -> Given:
        held, symbol = c.held(op.place), op.op.data
        if not symbol:
            self.fit(op, 1, held)
        elif is_pointer(held) or symbol in ("<<", ">>"):
            self.exact(op, 1)
        elif is_pointer(self.of(op, 1).kind):
            self.cast(op, 1, held)
        elif symbol not in LOW:
            self.meant(op, 1, Given(c.bare(held)), held)
        return Given(c.bare(held))

    def step(self, op: c.StepOp) -> Given:
        return Given(c.bare(c.held(op.place)))

    def binary(self, op: c.BinaryOp) -> Given:
        symbol, kind = op.op.data, op.result.type
        if symbol in JOINS:
            self.truth(op, 0)
            self.truth(op, 1)
            return Given(INT)
        if isinstance(moved := c.bare(kind), c.PointerType):
            self.reached(op, 0, moved.pointee)
            self.exact(op, 1)
            return Given(kind)
        if any(is_pointer(self.of(op, index).kind) for index in (0, 1)):
            return self.on_addresses(op)
        if any(is_real(self.of(op, index).kind) for index in (0, 1)):
            sides = [self.exact(op, index).kind for index in (0, 1)]
            compared = symbol not in ("+", "-", "*", "/")
            return Given(INT if compared else number_type(common(*map(shape, sides))))
        if symbol in ("<<", ">>"):
            return self.shift(op)
        return self.low(op) if symbol in LOW else self.whole(op)

    def on_addresses(self, op: c.BinaryOp) -> Given:
        """An operator that takes an address for a number, or compares two."""
        symbol, kind = op.op.data, op.result.type
        kinds = [self.of(op, index).kind for index in (0, 1)]
        if symbol in LOW:
            for index in [index for index in (0, 1) if is_pointer(kinds[index])]:
                self.cast(op, index, kind)
            return self.low(op)
        if all(map(is_pointer, kinds)):
            if not alike(kinds[0], kinds[1], self.cplusplus) and kinds[0] != VOID:
                self.cast(op, 1, kinds[0])
            return Given(INT)
        number = 0 if is_pointer(kinds[1]) else 1
        owner = op.operands[number].owner
        if symbol not in EQUAL or not isinstance(owner, c.ConstOp) or owner.value.data:
            self.cast(op, 1 - number, c.IntType.of(self.word))
            return self.whole(op)
        return Given(INT)

    def low(self, op: c.BinaryOp) -> Given:
        """An operator whose low bits are right in any type wide enough to hold them."""
        kind = op.result.type
        if bits(self.shared(op)) < bits(kind):
            # An `int` would lose what goes past its width.
            self.cast(op, int(isinstance(op.lhs.owner, c.ConstOp)), kind)
        shared = self.shared(op)
        if shape(shared) == shape(kind):
            return Given(shared)
        stays = [self.of(op, index).exact and self.positive(op, index) for index in (0, 1)]
        if op.op.data == "&":
            return Given(shared, any(stays))
        return Given(shared, all(stays) and (op.op.data in "|^" or self.holds(op)))

    def holds(self, op: c.BinaryOp) -> bool:
        """Whether a sum, a difference or a product of two numbers that are not negative is
        never one its type cannot hold, as `32 - n` of an `n` below 32."""
        kind, symbol = shape(op.result.type), op.op.data
        least = op.lhs.owner.value.data if isinstance(op.lhs.owner, c.ConstOp) else 0
        lhs, rhs = self.most(op.lhs), self.most(op.rhs)
        most = {"+": lhs + rhs, "*": lhs * rhs, "-": lhs}[symbol]
        return most < 1 << (kind[0] - kind[1]) and (symbol != "-" or rhs <= least)

    def most(self, value: SSAValue) -> int:
        """The largest number an expression may give that is never negative."""
        op, size = value.owner, shape(value.type)
        top = (1 << (size[0] - size[1])) - 1
        if isinstance(op, c.ConstOp):
            return op.value.data
        if isinstance(op, c.BinaryOp) and isinstance(op.rhs.owner, c.ConstOp):
            number = op.rhs.owner.value.data
            if op.op.data == "&" and number >= 0:
                return min(top, number)
            if op.op.data == "%" and number > 0:
                return min(top, number - 1)
        if isinstance(op, c.ReadOp) and isinstance(op.place.owner, c.LocalOp):
            start = c.expression_of(op.place.owner.init)
            once = all(isinstance(use.operation, c.ReadOp) for use in op.place.uses)
            if once and start is not None and isinstance(c.bare(start.type), c.IntType):
                return min(top, self.most(start)) if not is_signed(start.type) else top
        return top

    def shared(self, op: Operation) -> Attribute:
        """The type C works out what is made of two numbers in."""
        return number_type(common(*(shape(self.of(op, index).kind) for index in (0, 1))))

    def positive(self, op: Operation, index: int) -> bool:
        """Whether an operand is known not to be negative."""
        value = op.operands[index]
        owner = value.owner
        return not is_signed(value.type) or (isinstance(owner, c.ConstOp) and owner.value.data >= 0)

    def fits(self, op: Operation, index: int, kind: Attribute) -> bool:
        """Whether a `kind` can hold every number an operand can be."""
        size, signed, _ = shape(op.operands[index].type)
        wide, sign, _ = shape(kind)
        if signed == sign or (self.positive(op, index) and signed):
            return size <= wide
        return size < wide and not signed

    def shift(self, op: c.BinaryOp) -> Given:
        kind = op.result.type
        self.exact(op, 1)
        if op.op.data == ">>":
            return Given(number_type(promoted(shape(self.exact(op, 0).kind))))
        made = number_type(promoted(shape(self.of(op, 0).kind)))
        if bits(made) < bits(kind):
            made = number_type(promoted(shape(self.cast(op, 0, kind).kind)))
        return Given(made, shape(made) == shape(kind))

    def whole(self, op: c.BinaryOp) -> Given:
        """A division or a comparison, which asks for the whole of both its sides, in the
        type the tree's own make: a side that would be read as another number is cast."""
        meant = common(shape(op.lhs.type), shape(op.rhs.type))
        for index in (0, 1):
            if self.agrees(op, meant):
                break
            narrow = bits(op.operands[index].type) < 32
            self.cast(op, index, op.operands[index].type if narrow else number_type(meant))
        return Given(self.shared(op) if op.op.data in ("/", "%") else INT)

    def agrees(self, op: c.BinaryOp, meant: Kind) -> bool:
        """Whether C reads both sides of a division or a comparison as the numbers they are
        in the type `meant`."""
        shared = shape(self.shared(op))
        sides = [(self.of(op, index), op.operands[index].type) for index in (0, 1)]
        same = shared == meant or (op.op.data in EQUAL and shared[0] == meant[0])
        if same and all(given.exact or bits(kind) >= meant[0] for given, kind in sides):
            return True
        kept = meant[1] or all(self.positive(op, index) for index in (0, 1))
        held = shared[1] or all(self.positive(op, index) for index in (0, 1))
        return kept and held and all(given.exact for given, _ in sides)

    def meant(self, op: Operation, index: int, other: Given, kind: Attribute) -> None:
        """The value side of `place /= value`: a number of the type of the place."""
        given = self.exact(op, index)
        shared = common(shape(given.kind), shape(other.kind))
        fits = shared[1] or (not is_signed(kind) and self.positive(op, index))
        if not fits:
            self.cast(op, index, kind)

    def unary(self, op: c.UnaryOp) -> Given:
        kind = op.result.type
        if op.op.data == "!":
            self.truth(op, 0)
            return Given(INT)
        given = self.of(op, 0)
        if is_real(given.kind):
            return given
        if bits(number_type(promoted(shape(given.kind)))) < bits(kind) or is_pointer(given.kind):
            given = self.cast(op, 0, kind)
        made = promoted(shape(given.kind))
        return Given(number_type(made), made == shape(kind))

    def casted(self, op: c.CastOp) -> Given:
        kind, value = op.result.type, op.operand
        given = self.given[value]
        if op.implicit is not None:
            return self.left_out(op)
        if is_pointer(kind):
            self.address(op, 0)
        elif is_pointer(given.kind):
            if bits(kind) != self.word:
                self.cast(op, 0, c.IntType.of(self.word))
        elif kind == c.BOOL:
            self.truth(op, 0)
        elif is_real(kind) or bits(kind) > bits(value.type):
            self.exact(op, 0)
        return Given(c.bare(kind))

    def left_out(self, op: c.CastOp) -> Given:
        """A cast that is not written, as C makes it: what is read is what it is of."""
        to, start = shape(op.result.type), shape(op.operand.type)
        given = self.given[op.operand]
        if is_pointer(given.kind) or is_pointer(op.result.type):
            return given
        if to[0] > start[0] or to[2] == REAL:
            given = self.exact(op, 0)
        wider = to[0] > start[0] and (to[1] or not start[1])
        same = to[0] >= start[0] and to[1] == start[1]
        return Given(given.kind, given.exact and (to[2] == REAL or wider or same))

    def select(self, op: c.SelectOp) -> Given:
        kind = op.result.type
        self.truth(op, 0)
        for index in (1, 2):
            self.fit(op, index, kind)
        if is_pointer(kind):
            return Given(kind)
        arms = [self.of(op, index) for index in (1, 2)]
        shared = common(*(shape(arm.kind) for arm in arms))
        kept = shared[1] or all(self.positive(op, index) for index in (1, 2))
        exact = all(arm.exact and self.fits(op, index, kind) for index, arm in enumerate(arms, 1))
        if shared[2] == REAL or (kept and exact):
            return Given(number_type(shared))
        if shared[0] < bits(kind):
            shared = common(shape(self.cast(op, 1, kind).kind), shape(arms[1].kind))
        return Given(number_type(shared), shared == shape(kind))

    # Calls

    def call(self, op: c.CallOp) -> Given:
        if op.callee is None:
            return self.through(op)
        found = self.declared(op.callee.data)
        params = [] if found is None else list(found.params)
        self.pass_on(op, 0, params, read_of(op, self.context))
        if found is None and not op.callee.data.startswith(BUILT_IN):
            self.as_numbers(op)
        return self.gives(op, op.result.type if found is None else found.returns)

    def as_numbers(self, op: c.CallOp) -> None:
        """The addresses given to a function nothing is known of made numbers: that is what
        the file declares it to take."""
        for index in range(len(op.operands)):
            if is_pointer(self.of(op, index).kind):
                self.cast(op, index, c.IntType.of(self.word))

    def declared(self, name: str) -> c.FunctionType | None:
        """What a function takes and gives as the listing or a header declares it."""
        described = library_function(self.program, name)
        if described is not None:
            return header_types(described)
        return self.beside.get(name) or written_type(self.program, name)

    def through(self, op: c.CallOp) -> Given:
        """A call of an address: it is cast to a pointer to a function of these types."""
        kind = op.arguments[0].type
        inner = kind.pointee if isinstance(kind, c.PointerType) else None
        if not isinstance(inner, c.FunctionType):
            taken = [value.type for value in op.arguments[1:]]
            inner = c.FunctionType(op.result.type, ArrayAttr(taken))
            cast = op.arguments[0].owner
            if isinstance(cast, c.CastOp):
                op.operands[0] = cast.operand
                cast.detach()
                cast.erase()
            self.cast(op, 0, c.PointerType(inner))
        self.pass_on(op, 1, list(inner.params), {})
        return self.gives(op, inner.returns)

    def pass_on(
        self, op: Operation, first: int, params: list[Attribute], read: dict[int, int]
    ) -> None:
        """The arguments of a call, each as its parameter, or, where it has none, as wide
        as the callee reads it. Where nothing says how wide that is, all of it is passed;
        what is narrower than an `int` is passed as one."""
        for index in range(first, len(op.operands)):
            if index - first < len(params):
                self.fit(op, index, params[index - first])
                continue
            kind = op.operands[index].type
            wide = read.get(index) or bits(kind)
            given = self.exact(op, index) if wide >= bits(kind) else self.of(op, index)
            if is_real(kind):
                # C makes a `float` a `double` here by itself.
                self.fit(op, index, given.kind if is_real(given.kind) else kind)
            elif not is_pointer(given.kind) and promoted(shape(given.kind))[0] != max(wide, 32):
                self.cast(op, index, c.IntType.of(wide, is_signed(kind)))

    @staticmethod
    def gives(op: Operation, declared: Attribute) -> Given:
        """What a call gives, where the function is declared to give a `declared`."""
        meant, found = op.results[0].type, c.bare(declared)
        same = is_pointer(found) or shape(found)[:2] == shape(meant)[:2]
        return Given(found, same or bits(found) < bits(meant))

    def intrinsic(self, op: c.IntrinsicOp) -> Given:
        """An operation the listing has a function for, of numbers as wide as these."""
        for index, value in enumerate(op.arguments):
            self.fit(op, index, value.type)
        kind = op.result.type
        counts = op.callee.data in ("POPCOUNT", "LZCOUNT")
        return Given(INT if kind == c.BOOL or counts else c.bare(kind))

    def apply(self, op: cs.ApplyOp) -> Given:
        """An abstraction: a macro that compares its values as they are, or a function."""
        name, first = op.abstraction.data, op.arguments[0].type
        if op.row.reads:
            found = self.declared(name)
            self.fit(op, 0, VOID if found is None else next(iter(found.params)))
            return Given(c.IntType.of(32) if found is None else c.bare(found.returns))
        if name in ("min", "max", "clamp"):
            return self.compared(op)
        if name == "gcd":
            for index in (0, 1):
                self.fit(op, index, c.IntType.of(64))
            return Given(self.shared(op) if self.cplusplus else c.IntType.of(64))
        for index in range(len(op.arguments)):
            self.fit(op, index, INT if index else first)
        if self.cplusplus and shape(self.of(op, 0).kind) != shape(first):
            # C++'s own function takes the width it works in from what it is given.
            self.cast(op, 0, first)
        if name in ("popcount", "clz", "ctz"):
            return Given(INT)
        made = promoted(shape(first)) if name == "abs" else shape(first)
        return Given(number_type(made), made == shape(first))

    def compared(self, op: cs.ApplyOp) -> Given:
        """The least or the greatest of some numbers, compared in the type they share. C++'s
        own function takes numbers of one type only."""
        places = range(len(op.arguments))
        kinds = [shape(self.exact(op, index).kind) for index in places]
        shared = reduce(common, kinds)
        kept = shared[1] or all(self.positive(op, index) for index in places)
        if kept and not (self.cplusplus and len(set(kinds)) > 1):
            return Given(number_type(shared))
        for index in places:
            if kinds[index] != shape(op.result.type):
                self.cast(op, index, op.result.type)
        return Given(c.bare(op.result.type))

    HANDLERS: ClassVar[dict[type[Operation], Callable[[Any, Any], Given]]] = {
        c.ConstOp: constant, c.StringOp: itself, c.ListOp: itself, c.UndefinedOp: itself,
        c.NameOp: name, c.ReadOp: read, c.AddrOp: addressed, c.DerefOp: deref,
        c.MemberOp: itself, c.SubscriptOp: subscript, c.CompoundOp: compound,
        c.AssignOp: assign, c.StepOp: step, c.BinaryOp: binary, c.UnaryOp: unary,
        c.CastOp: casted, c.SelectOp: select, c.CallOp: call, c.IntrinsicOp: intrinsic,
        cs.ApplyOp: apply, cs.SwapOp: itself,
    }  # fmt: skip


# How the names begin of what was in a register or on the stack when the function was
# entered and is no parameter: a variable nothing was put in.
UNSET = ("in_", "stack_", "uninit_")


def is_mask(op: c.ConstOp) -> bool:
    """Whether a constant is printed as a mask is: on the right of `&`, `|` or `^`."""
    return any(
        isinstance(use.operation, c.BinaryOp) and use.index == 1 and use.operation.op.data in "&|^"
        for use in op.result.uses
    )


@register_pass
class Convert:
    """Writes a cast wherever C, by its own rules, would make another value of an
    expression than the tree means, or refuse it. What the function takes and gives, as C
    types, goes into its signature, for its callers' arguments to be written by."""

    name = "c_convert"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        functions = [op for op in module.ops if isinstance(op, c.FuncOp)]
        kinds = {function.sym_name.data: type_of(function) for function in functions}
        for function in functions:
            Converter(function, context, kinds).convert()
        signature = context.notes.setdefault("signature", {"params": 0, "returns": False})
        signature["type"] = str(kinds[functions[0].sym_name.data])
