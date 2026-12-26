"""Raises a structured function to the `clike` dialect, the syntax tree of C, where the
passes after this one make it read better before it is printed. After Trail of Bits'
VAST and rev.ng's Clift, read for their ideas; none of their code is here.

What becomes a variable and what is written in place, which variables are signed,
the casts, the places memory is reached through and the shapes of loops are decided
as the C printer decides them (`Statements` holds the rules both use), so a function
raised and printed as it is reads as the C printer prints it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import cast

from xdsl.dialects import arith, cf, func, scf, ub
from xdsl.dialects.builtin import ArrayAttr, IntAttr, StringAttr
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.abi.libraries import Constants, interfaces
from ouroboros.dialects import clike, high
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
    opcode_of,
)
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.clike.build import TreeBuilder
from ouroboros.passes.context import FunctionContext, ops_of
from ouroboros.passes.pcode.merge import identity_loop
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
    handed_on,
    numbered,
    real_places,
)
from ouroboros.passes.pcode.types import called_as
from ouroboros.sleigh.types import OPCODES

# What an address is called through: C has no type for code of unknown shape.
CODE = clike.PointerType(clike.NamedType(StringAttr("code"), clike.VoidType()))
# Signed operators whose result is read back as an unsigned number.
SIGNED_RESULTS = frozenset({"/", "%", ">>"})
_ENDS_A_BODY = (scf.YieldOp, scf.ConditionOp, func.ReturnOp)


def whole(bits: int) -> int:
    """The narrowest of C's whole numbers, of 8, 16, 32, 64 and 128 bits, to hold a value
    of `bits` bits."""
    # ponytail: past 128 bits this is a width C lacks.
    return 1 << (bits - 1).bit_length()


def is_poison(value: SSAValue) -> bool:
    return isinstance(value.owner, ub.PoisonOp | UndefOp)


def mentions(block: Block, place: SSAValue) -> bool:
    """Whether an expression reads, writes or takes the address of a variable."""
    return any(place in op.operands for op in block.walk())


@dataclass(eq=False, slots=True)
class Copy:
    """A variable to be set, what it is set to, made in a block of its own, and the
    variables that take what it then holds."""

    place: SSAValue
    block: Block
    value: SSAValue
    onward: set[SSAValue]


def unread(pending: Sequence[Copy]) -> Copy | None:
    """A copy that sets a variable no other copy reads. One comes first where none reads
    what takes its value next either, as the two can then be one variable."""

    def read(copy: Copy, places: Iterable[SSAValue]) -> bool:
        others = (other.block for other in pending if other is not copy)
        return any(mentions(block, place) for block in others for place in places)

    free = [copy for copy in pending if not read(copy, [copy.place])]
    return min(free, key=lambda copy: read(copy, copy.onward), default=None)


def moved(source: Block, into: Block) -> None:
    """Move every operation of `source` to the end of `into`."""
    for op in list(source.ops):
        op.detach()
        into.add_op(op)


def prepend(block: Block, op: Operation) -> None:
    first = block.first_op
    if first is None:
        block.add_op(op)
    else:
        block.insert_op_before(op, first)


def spelled(names: Constants | None, argument: SSAValue) -> str | None:
    """A constant argument by the name its parameter's constants give it, if any."""
    number = constant(argument)
    if names is None or number is None:
        return None
    bits = bits_of(argument)
    signed = number - (1 << bits) if number >> (bits - 1) else number
    return names.spell(signed) or names.spell(number)


def spare_kind(value: SSAValue) -> Attribute:
    """The type of a variable that keeps `value` for a while: numbers lose their sign."""
    kind = clike.held(value)
    return clike.IntType.of(kind.bits.data) if isinstance(kind, clike.IntType) else kind


class Raiser(TreeBuilder, Statements):
    """Builds the `clike` form of one structured function."""

    def __init__(self, context: FunctionContext, function: func.FuncOp) -> None:
        super().__init__()
        self.context = context
        self.function = function
        self.language = context.analysis.language
        # The variable each value of the function lives in: a `clike.local` or a `clike.param`.
        self.places: dict[SSAValue, SSAValue] = {}
        self.shared: dict[str, SSAValue] = {}
        self.frame: dict[str, SSAValue] = {}
        self.declared: list[clike.LocalOp] = []
        self.params: list[clike.ParamOp] = []
        # The widest each parameter is read as, in bits.
        self.widest: dict[int, int] = {}
        self.labels: dict[Hashable, str] = {}
        self.counter = 0
        # The block that is all there is of the function, where one is.
        blocks = function.body.blocks
        self.only = blocks.first if len(blocks) == 1 else None

    # Variables

    def declare(self, name: str, kind: Attribute) -> SSAValue:
        local = clike.LocalOp(
            properties={"sym_name": StringAttr(name)},
            regions=[Region()],
            result_types=[clike.LValueType(kind)],
        )
        self.declared.append(local)
        return local.result

    def fresh(self, kind: Attribute) -> SSAValue:
        self.counter += 1
        return self.declare(f"local_{self.counter}", kind)

    def kind_of(self, value: SSAValue, key: object) -> Attribute:
        """The type of the variable `key` stands for, which `value` lives in."""
        if key in self.real_keys:
            return clike.FloatType.of(bits_of(value))
        return clike.IntType.of(bits_of(value), key in self.signed_keys)

    def variable(self, value: SSAValue) -> SSAValue:
        """The variable a value lives in, made on first asking."""
        place = self.places.get(value)
        if place is not None:
            return place
        hint = value.name_hint
        if hint and hint[:1] == "m" and hint[1:].isdigit():
            if hint not in self.shared:
                self.shared[hint] = self.fresh(self.kind_of(value, hint))
            place = self.shared[hint]
        else:
            place = self.fresh(self.kind_of(value, value))
        self.places[value] = place
        return place

    def local(self, op: high.VarOp) -> SSAValue:
        """The variable of a slot of the stack frame. What lies above the return address
        is the caller's, so it is named where it is used and not declared."""
        offset, size = op.offset.data, op.size.data
        if self.is_array(op):
            kind: Attribute = clike.ArrayType(clike.IntType.of(8), IntAttr(size))
        elif ("frame", offset) in self.real_keys:
            kind = clike.FloatType.of(8 * size)
        else:
            kind = clike.IntType.of(8 * size)
        if offset >= 0:
            return self.name(f"stack_{offset:x}", clike.LValueType(kind))
        name = f"frame_{-offset:x}"
        if name not in self.frame:
            self.frame[name] = self.declare(name, kind)
        return self.frame[name]

    @staticmethod
    def is_array(op: high.VarOp) -> bool:
        """Whether an object of the frame is written as an array of bytes: one that no
        number is as wide as, or one an address is worked out into, which C would
        otherwise count in steps of the number's width."""
        added = any(OPCODES[opcode_of(use.operation) or 0] == "INT_ADD" for use in op.result.uses)
        return op.size.data not in SCALARS or added

    def parameter_of(self, op: InputOp) -> int | None:
        """Which parameter a value from outside the function is part of, if any."""
        space, offset, size = op.varnode.key
        for index, key in enumerate(self.context.notes.get("parameters", [])):
            if space == key[0] and key[1] <= offset and offset + size <= key[1] + key[2]:
                return index
        return None

    def make_parameters(self, ops: Sequence[Operation]) -> None:
        """A `clike.param` for each parameter, as wide as it is read at its widest."""
        for op in ops:
            if isinstance(op, InputOp) and (index := self.parameter_of(op)) is not None:
                self.widest[index] = max(self.widest.get(index, 0), 8 * op.varnode.key[2])
        notes = self.context.notes
        keys = notes.get("parameters", [])
        pointers = notes.get("parameter_structures", {})
        signature = notes.get("signature", {"params": 0})
        for index in range(int(signature["params"])):
            if index in signature.get("reals", ()):
                kind: Attribute = clike.FloatType.of(self.widest.get(index, 64))
            elif index in pointers:
                kind = clike.PointerType(clike.StructType(StringAttr(pointers[index])))
            else:
                signed = index in self.widest and ("input", *keys[index][:2]) in self.signed_keys
                kind = clike.IntType.of(self.widest.get(index, 64), signed)
            name = StringAttr(f"param_{index + 1}")
            self.params.append(
                clike.ParamOp(properties={"sym_name": name}, result_types=[clike.LValueType(kind)])
            )

    # Making expressions

    def undefined(self, bits: int) -> SSAValue:
        return self.add(clike.UndefinedOp(result_types=[clike.IntType.of(bits)]))

    # Expressions

    def value(self, value: SSAValue) -> SSAValue:
        """The expression of a value read as a whole number, an address or a truth."""
        return self.whole(self.plain(value))

    def real(self, value: SSAValue) -> SSAValue:
        """The expression of a value read as a floating-point number."""
        kind = clike.FloatType.of(bits_of(value))
        known = constant(value)
        if known is not None:
            number = {"value": IntAttr(known)}
            return self.add(clike.ConstOp(properties=number, result_types=[kind]))
        return self.fitted(self.plain(value), kind)

    def whole(self, made: SSAValue) -> SSAValue:
        """An expression as a whole number: the bits of a floating-point one."""
        kind = made.type
        if not isinstance(kind, clike.FloatType):
            return made
        return self.intrinsic("TO_BITS", [made], clike.IntType.of(kind.width.data))

    def fitted(self, made: SSAValue, wanted: Attribute) -> SSAValue:
        """An expression as the kind of number `wanted` is, its bits kept."""
        if not isinstance(wanted, clike.FloatType):
            return self.whole(made)
        if isinstance(made.type, clike.FloatType):
            return made
        return self.intrinsic("FROM_BITS", [made], wanted)

    def plain(self, value: SSAValue) -> SSAValue:
        """The expression of a value: its variable, or what works it out, written in place."""
        place = self.places.get(value)
        if place is None and value not in self.inline:
            place = self.variable(value)
        if place is not None:
            return self.read(place)
        owner = value.owner
        assert isinstance(owner, Operation)
        return self.written(owner)

    def written(self, op: Operation) -> SSAValue:
        """The expression that works out an operation's first result."""
        bits = bits_of(op.results[0])
        if type(op) in NUMBER_OF:
            # A p-code computation, as most operations are.
            return self.computed(cast(Compute, op), bits)
        if isinstance(op, BoolOp | arith.TruncIOp | arith.XOrIOp):
            return self.condition(op.results[0])
        if isinstance(op, IndexCastUIOp | high.PtrCastOp):
            return self.value(op.input)
        if isinstance(op, LoadOp):
            return self.read(self.place(op.address, bits, self.gives_real(op)))
        if isinstance(op, CALLS):
            return self.call(op)
        if isinstance(op, high.MemberOp):
            return self.address(self.member(op, clike.IntType.of(8 * op.size.data)))
        if isinstance(op, high.FieldAccessOp):
            kind = clike.IntType.of(bits)
            return self.binary("+", self.value(op.base), self.const(op.offset.data, bits), kind)
        if isinstance(op, high.ArrayIndexOp):
            kind = clike.IntType.of(bits)
            base = self.value(op.base)
            scaled = self.binary("*", self.value(op.index), self.const(op.scale.data, bits), kind)
            return self.binary("+", base, scaled, kind)
        leaf = self.leaf(op, bits)
        if leaf is not None:
            return leaf
        assert isinstance(op, Compute), op.name
        return self.computed(op, bits)

    def leaf(self, op: Operation, bits: int) -> SSAValue | None:
        """The expression of an operation that reads no other value, if it is one."""
        if isinstance(op, ConstOp):
            return self.const(op.number, bits)
        if isinstance(op, arith.ConstantOp):
            return self.const(int(getattr(getattr(op.value, "value", None), "data", 0)), bits)
        if isinstance(op, ub.PoisonOp | UndefOp):
            return self.undefined(bits)
        if isinstance(op, InputOp):
            return self.input(op)
        if isinstance(op, high.VarOp):
            place = self.local(op)
            return self.read(place) if self.is_array(op) else self.address(place)
        if isinstance(op, high.SymbolOp):
            return self.symbol(op)
        if isinstance(op, high.NamedOp):
            return self.name(op.text.data, clike.IntType.of(bits))
        return None

    def input(self, op: InputOp) -> SSAValue:
        """A value the function is given: a parameter, or what a register or the stack
        held when it was called."""
        space, offset, size = op.varnode.key
        bits = bits_of(op.results[0])
        index = self.parameter_of(op)
        if index is None:
            if space == "stack":
                text = f"stack_{offset:x}" if offset >= 0 else f"uninit_{-offset:x}"
            else:
                number = next(s.index for s in self.language.spaces if s.name == space)
                text = f"in_{self.language.register_name(number, offset, size) or hex(offset)}"
            return self.name(text, clike.IntType.of(bits))
        if index < len(self.params):
            read = self.read(self.params[index].result)
        else:
            read = self.name(f"param_{index + 1}", clike.IntType.of(bits))
        if 8 * size >= self.widest[index]:
            return read
        cut = self.cast(clike.IntType.of(bits), self.whole(read))
        return self.fitted(cut, clike.FloatType.of(bits)) if self.gives_real(op) else cut

    def symbol(self, op: high.SymbolOp) -> SSAValue:
        """A string, a function or an address in a global."""
        if op.text is not None:
            kind = clike.PointerType(clike.IntType.of(8))
            return self.add(clike.StringOp(properties={"text": op.text}, result_types=[kind]))
        if self.context.analysis.program.function_at(op.address.data) is not None:
            return self.known(op, 0, CODE)
        start = self.start_of(op)
        if op.offset is None or not op.offset.data:
            return start
        number = clike.IntType.of(bits_of(op.result))
        far = self.const(op.offset.data, number.bits.data)
        return self.binary("+", self.cast(number, start), far, number)

    def known(self, op: high.SymbolOp, offset: int, kind: Attribute) -> SSAValue:
        """The name of what the program has `offset` bytes before the address `op` gives."""
        properties = {"text": op.symbol, "address": IntAttr(op.address.data - offset)}
        return self.add(clike.NameOp(properties=properties, result_types=[kind]))

    def start_of(self, op: high.SymbolOp) -> SSAValue:
        """The address of the global an address is in, which is the name of an array and `&`
        and the name of one number."""
        offset = 0 if op.offset is None else op.offset.data
        size = 1 if op.size is None else op.size.data
        if size in SCALARS:
            return self.address(
                self.known(op, offset, clike.LValueType(clike.IntType.of(8 * size)))
            )
        held = clike.ArrayType(clike.IntType.of(8), IntAttr(size))
        return self.read(self.known(op, offset, clike.LValueType(held)))

    def part(self, op: high.SymbolOp, kind: Attribute, bits: int) -> SSAValue:
        """The `kind`, `bits` wide, at an address in a global, as a place."""
        offset = 0 if op.offset is None else op.offset.data
        size = bits // 8 if op.size is None else op.size.data
        if 8 * size == bits and size in SCALARS and isinstance(kind, clike.IntType):
            return self.known(op, offset, clike.LValueType(kind))
        pointer = clike.PointerType(kind)
        index, over = divmod(offset, bits // 8)
        if not index or over:
            return self.deref(self.cast(pointer, self.symbol(op)))
        base = self.cast(pointer, self.start_of(op))
        operands = [base, self.const(index, 32)]
        return self.add(clike.SubscriptOp(operands=operands, result_types=[clike.LValueType(kind)]))

    def computed(self, op: Compute, bits: int) -> SSAValue:
        name = OPCODES[opcode_of(op) or 0]
        inputs = op.inputs
        if name in REAL_READS or name == "INT2FLOAT":
            return self.on_reals(name, inputs, bits)
        if name in OPERATORS:
            return self.operator(name, inputs, bits)
        first = inputs[0]
        if name == "COPY":
            return self.plain(first)
        if name == "INT_ZEXT":
            inner = self.unsigned(first)
            # A value widened with zeros fits in the next width C has.
            kind = clike.IntType.of(whole(bits))
            return inner if inner.type == kind else self.cast(kind, inner)
        if name == "INT_SEXT":
            return self.cast(clike.IntType.of(bits, True), self.signed(first))
        if name == "SUBPIECE":
            return self.cast(clike.IntType.of(bits), self.cut(first, constant(inputs[1]) or 0))
        if name == "PIECE":
            # The two pieces fit in the next width C has.
            kind = clike.IntType.of(whole(bits))
            high = self.binary(
                "<<",
                self.cast(kind, self.unsigned(first)),
                self.const(bits_of(inputs[1]), 32),
                kind,
            )
            return self.binary("|", high, self.unsigned(inputs[1]), kind)
        if name in ("INT_NEGATE", "INT_2COMP"):
            return self.unary("~" if name == "INT_NEGATE" else "-", self.value(first))
        if name == "BOOL_NEGATE":
            return self.condition(first, True)
        # Everything else is written as a call of the operation's name.
        return self.intrinsic(name, [self.value(value) for value in inputs], clike.IntType.of(bits))

    def on_reals(self, name: str, inputs: Sequence[SSAValue], bits: int) -> SSAValue:
        """An operation on floating-point numbers, or one that makes a number one."""
        kind: Attribute = clike.FloatType.of(bits)
        first = inputs[0]
        if name in OPERATORS:
            symbol = OPERATORS[name][0]
            compares = symbol in OPPOSITE
            left, right = self.real(first), self.real(inputs[1])
            return self.binary(symbol, left, right, clike.BOOL if compares else kind, compares)
        if name == "INT2FLOAT":
            # A number widened from an unsigned one has no sign to read.
            unsigned = first in self.inline and match(first, "INT_ZEXT") is not None
            return self.cast(kind, self.value(first) if unsigned else self.signed(first))
        if name == "FLOAT2FLOAT":
            return self.cast(kind, self.real(first))
        if name == "TRUNC":
            return self.cast(clike.IntType.of(bits, True), self.real(first))
        if name == "FLOAT_NEG":
            return self.unary("-", self.real(first))
        return self.intrinsic(name, [self.real(first)], clike.BOOL if name == "FLOAT_NAN" else kind)

    def operator(self, name: str, inputs: Sequence[SSAValue], bits: int) -> SSAValue:
        """A two-input operation C has an operator for."""
        symbol, signed = OPERATORS[name]
        logical = symbol in OPPOSITE or symbol in ("&&", "||")
        kind = clike.BOOL if logical else clike.IntType.of(bits, signed)
        known = constant(inputs[1])
        if name == "INT_ADD" and known is not None and known >> (bits - 1):
            # Adding a negative constant reads better as a subtraction.
            negated = self.const(-known % (1 << bits), bits)
            return self.binary("-", self.value(inputs[0]), negated, kind)
        if name in ("INT_AND", "INT_OR", "INT_XOR") and known is not None:
            return self.binary(symbol, self.value(inputs[0]), self.const(known, bits), kind)
        result = self.sides(symbol, signed, inputs, kind)
        if signed and symbol in SIGNED_RESULTS:
            # The result goes back to being an unsigned value.
            return self.cast(clike.IntType.of(bits), result)
        return result

    def sides(
        self,
        symbol: str,
        signed: bool,
        inputs: Sequence[SSAValue],
        kind: Attribute,
    ) -> SSAValue:
        left, right = inputs
        if signed:
            return self.binary(symbol, self.signed(left), self.signed(right), kind)
        if symbol in ("&&", "||"):
            return self.binary(symbol, self.condition(left), self.condition(right), kind)
        return self.binary(symbol, self.value(left), self.value(right), kind)

    def cut(self, value: SSAValue, offset: int) -> SSAValue:
        """A value moved down by `offset` bytes, before it is cut to a narrower width."""
        inner = self.value(value)
        if not offset:
            return inner
        return self.binary(">>", inner, self.const(8 * offset, 32), inner.type)

    def unsigned(self, value: SSAValue) -> SSAValue:
        """A value about to be widened with zeros: C copies the sign bit of a signed one."""
        inner = self.value(value)
        held = clike.held(inner)
        if isinstance(held, clike.IntType) and held.signed.data:
            return self.cast(clike.IntType.of(bits_of(value)), inner)
        return inner

    def signed(self, value: SSAValue) -> SSAValue:
        """A value read as a signed number."""
        known = constant(value)
        bits = bits_of(value)
        if known is not None:
            return self.const(known - (1 << bits) if known >> (bits - 1) else known, bits, True)
        if self.is_signed(value):
            return self.value(value)
        owner = value.owner
        if (
            value in self.inline
            and isinstance(owner, Compute)
            and OPCODES[opcode_of(owner) or 0] == "SUBPIECE"
            and constant(owner.inputs[1]) == 0
        ):
            # A cut followed by a signed reading is one cast.
            return self.cast(clike.IntType.of(bits, True), self.value(owner.inputs[0]))
        return self.cast(clike.IntType.of(bits, True), self.value(value))

    def condition(self, value: SSAValue, negate: bool = False) -> SSAValue:
        """A value as a truth, the other way round when `negate` is set."""
        owner = value.owner
        if isinstance(owner, BoolOp | arith.TruncIOp):
            return self.condition(owner.operands[0], negate)
        if isinstance(owner, arith.XOrIOp):
            return self.condition(owner.operands[0], not negate)
        if isinstance(owner, Compute) and value in self.inline:
            name = OPCODES[opcode_of(owner) or 0]
            if name == "BOOL_NEGATE":
                return self.condition(owner.inputs[0], not negate)
            turned = self.turned(owner, name) if negate else None
            if turned is not None:
                return turned
        truth = self.value(value)
        return self.unary("!", truth) if negate else truth

    def turned(self, owner: Compute, name: str) -> SSAValue | None:
        """The opposite of a comparison, or of truths joined, as one expression where
        there is one."""
        if name not in OPERATORS or name.startswith("FLOAT"):
            return None
        symbol, signed = OPERATORS[name]
        if symbol in OPPOSITE:
            return self.sides(OPPOSITE[symbol], signed, owner.inputs, clike.BOOL)
        if symbol in ("&&", "||"):
            # De Morgan: the negation moves inwards and the operator flips.
            left = self.condition(owner.inputs[0], True)
            right = self.condition(owner.inputs[1], True)
            return self.binary("||" if symbol == "&&" else "&&", left, right, clike.BOOL)
        return None

    # Memory

    def place(self, address: SSAValue, bits: int, real: bool = False) -> SSAValue:
        """The place of the `bits` wide thing at an address."""
        owner = address.owner
        kind: Attribute = clike.FloatType.of(bits) if real else clike.IntType.of(bits)
        if isinstance(owner, high.VarOp) and not self.is_array(owner):
            place = self.local(owner)
            if 8 * owner.size.data == bits:
                return place
        if isinstance(owner, high.MemberOp) and 8 * owner.size.data == bits:
            if owner.alias.data:
                return self.name(owner.alias.data, clike.LValueType(kind))
            return self.member(owner, kind)
        if isinstance(owner, high.SymbolOp) and owner.text is None:
            return self.part(owner, kind, bits)
        if isinstance(owner, high.ArrayIndexOp) and 8 * owner.scale.data == bits:
            base = self.cast(clike.PointerType(kind), self.value(owner.base))
            index = self.index(owner.index)
            return self.add(
                clike.SubscriptOp(operands=[base, index], result_types=[clike.LValueType(kind)])
            )
        return self.deref(self.cast(clike.PointerType(kind), self.value(address)))

    def member(self, op: high.MemberOp, kind: Attribute) -> SSAValue:
        """The field of the structure `op`'s base points at, as a place: `p->f`, or
        `p[i].f` where the base is an element of an array of structures."""
        element = op.base.owner
        if isinstance(element, high.ArrayIndexOp):
            base = self.value(element.base)
            held = (
                base.type.pointee if isinstance(base.type, clike.PointerType) else clike.VoidType()
            )
            at = [base, self.index(element.index)]
            structure = self.add(
                clike.SubscriptOp(operands=at, result_types=[clike.LValueType(held)])
            )
        else:
            structure = self.deref(self.value(op.base))
        return self.add(
            clike.MemberOp(
                operands=[structure],
                properties={"field": op.field},
                result_types=[clike.LValueType(kind)],
            )
        )

    def index(self, value: SSAValue) -> SSAValue:
        """An array index, without the widening C does to it anyway."""
        owner = value.owner
        if isinstance(owner, Compute) and value in self.inline:
            name = OPCODES[opcode_of(owner) or 0]
            inner = owner.inputs[0]
            if (name == "INT_SEXT" and self.is_signed(inner)) or (
                name == "INT_ZEXT" and not self.is_signed(inner)
            ):
                return self.value(inner)
        return self.value(value)

    def call(self, op: Operation) -> SSAValue:
        callee: str | None
        target: list[SSAValue] = []
        if isinstance(op, high.CallOp):
            callee, arguments = op.callee.data, list(op.arguments)
        elif isinstance(op, CallOp):
            callee, arguments = f"FUN_{op.target.data:08x}", list(op.arguments)
        elif isinstance(op, CallIndOp):
            callee, arguments = None, list(op.arguments)
            target.append(self.cast(CODE, self.value(op.callee)))
        else:
            assert isinstance(op, CallOtherOp)
            callee, arguments = op.userop.data, list(op.inputs)
        written = [*target, *self.arguments(op, callee, arguments)]
        kind: Attribute = clike.VoidType()
        if self.gives_real(op):
            kind = clike.FloatType.of(bits_of(op.results[0]))
        elif op.results:
            found = called_as(self.context.analysis.program, callee or "")
            kind = clike.IntType.of(bits_of(op.results[0]), bool(found.get("return_signed")))
        properties: dict[str, Attribute] = {} if callee is None else {"callee": StringAttr(callee)}
        if self.unchanging(op):
            properties["pure"] = IntAttr(1)
        return self.add(
            clike.CallOp(operands=[written], properties=properties, result_types=[kind])
        )

    def unchanging(self, op: Operation) -> bool:
        """Whether a call is of another of the program's functions that, by its own C,
        changes nothing its caller could see but what it gives back."""
        program = self.context.analysis.program
        if isinstance(op, high.CallOp):
            function = program.function_named(op.callee.data)
        else:
            function = program.function_at(op.target.data) if isinstance(op, CallOp) else None
        if function is None or function.entry == self.context.entry or not function.signature:
            return False
        return json.loads(function.signature).get("changes") is False

    def arguments(
        self, op: Operation, callee: str | None, arguments: Sequence[SSAValue]
    ) -> list[SSAValue]:
        """A call's arguments; a constant is written by its name where the callee's
        header names the constants that parameter takes."""
        described = interfaces().functions.get(callee or "")
        named = described.constants if described and isinstance(op, high.CallOp) else {}
        marked = None if isinstance(op, CallOtherOp) else getattr(op, "reals", None)
        reals = {index.data for index in marked or ()}
        written = []
        for index, argument in enumerate(arguments):
            if index in reals:
                written.append(self.real(argument))
                continue
            text = spelled(named.get(index), argument)
            kind = clike.IntType.of(bits_of(argument))
            written.append(self.value(argument) if text is None else self.name(text, kind))
        if callee == "atomic_compare_exchange_strong":
            # C wants the expected value in a place it can write what it found to.
            kind = clike.LValueType(clike.IntType.of(bits_of(arguments[1])))
            made = self.add(clike.CompoundOp(operands=[written[1]], result_types=[kind]))
            written[1] = self.address(made)
        return written

    # Statements

    def assigned(self, place: SSAValue, block: Block, value: SSAValue) -> None:
        """A statement that puts `value`, made in `block`, in the variable `place`."""
        outer = self.expressions
        self.expressions = block
        assignment = self.assignment(place, value)
        self.expressions = outer
        self.emit(clike.ExprOp(regions=[self.region(block, assignment)]))

    def kept(self, op: Operation) -> None:
        """Assign what `op` works out to its variable, when it has one of its own."""
        result = op.results[0] if op.results else None
        if result is not None and result not in self.inline and result.uses:
            place = self.variable(result)
            block, value = self.built(lambda: self.fitted(self.written(op), clike.held(place)))
            self.assigned(place, block, value)

    def statement(self, op: Operation) -> None:
        if not self.is_statement(op):
            self.kept(op)  # most operations, and none of the classes asked about below
        elif isinstance(op, StoreOp):
            real = self.stores_real(op)
            read = self.real if real else self.value
            self.compute(
                lambda: self.assignment(
                    self.place(op.address, bits_of(op.value), real), read(op.value)
                )
            )
        elif isinstance(op, CALLS):
            self.called(op)
        elif isinstance(op, ReturnOp):
            self.returned(op)
        elif isinstance(op, scf.IfOp):
            self.branch(op)
        elif isinstance(op, scf.IndexSwitchOp):
            self.switch(op)
        elif isinstance(op, scf.WhileOp):
            self.loop(op)
        elif isinstance(op, BranchIndOp):
            label = {"label": StringAttr("")}
            target = self.expressed(partial(self.value, op.target))
            self.emit(clike.GotoOp(properties=label, regions=[target]))
        elif isinstance(op, cf.BranchOp | cf.ConditionalBranchOp | cf.SwitchOp):
            self.jump(op)
        else:
            self.kept(op)

    def called(self, op: Operation) -> None:
        used = [result for result in op.results if result.uses]
        if not used:
            self.compute(partial(self.call, op))
            return
        place = self.variable(used[0])
        self.compute(lambda: self.assignment(place, self.fitted(self.call(op), clike.held(place))))
        for extra in used[1:]:
            block, value = self.built(partial(self.undefined, bits_of(extra)))
            self.assigned(self.variable(extra), block, value)

    def returned(self, op: ReturnOp) -> None:
        if not op.values:
            self.emit(clike.ReturnOp(regions=[Region()]))
        elif not is_poison(op.values[0]) or op.parent_block() is not self.only:
            # Nothing is said of a value nobody set, but where more follows the way out counts.
            read = self.value if op.returns_real is None else self.real
            self.emit(clike.ReturnOp(regions=[self.expressed(partial(read, op.values[0]))]))

    def copied(self, target: SSAValue, source: SSAValue) -> SSAValue:
        if isinstance(clike.held(self.variable(target)), clike.FloatType):
            return self.real(source)
        known = constant(source)
        if known is not None and self.is_signed(target):
            bits = bits_of(source)
            return self.const(known - (1 << bits) if known >> (bits - 1) else known, bits, True)
        return self.value(source)

    def onward(self, target: SSAValue) -> set[SSAValue]:
        """The variables that take what `target` holds, as it is, where control goes on."""
        handed = [pair for use in target.uses for pair in handed_on(use.operation)]
        return {self.places[to] for to, source in handed if source is target and to in self.places}

    def pending(self, pairs: Sequence[tuple[SSAValue, SSAValue]]) -> list[Copy]:
        """The copies worth making: each target's variable, its source made in a block of
        its own. A copy of a variable to itself is left out."""
        pending = []
        for target, source in pairs:
            if is_poison(source):
                continue
            place = self.variable(target)
            block, value = self.built(partial(self.copied, target, source))
            owner = value.owner
            if isinstance(owner, clike.ReadOp) and owner.place is place:
                block.erase()  # Its read would still count as a use of the variable.
            else:
                pending.append(Copy(place, block, value, self.onward(target)))
        return pending

    def copies(self, pairs: Sequence[tuple[SSAValue, SSAValue]]) -> None:
        """Assign each target its source, all at once as far as anyone can tell."""
        pending = self.pending(pairs)
        parked: list[tuple[SSAValue, SSAValue]] = []
        while pending:
            copy = unread(pending)
            if copy is not None:
                pending.remove(copy)
                self.assigned(copy.place, copy.block, copy.value)
                continue
            # Every target is still read by another copy: park one source.
            copy = pending.pop(0)
            spare = self.fresh(spare_kind(copy.value))
            self.assigned(spare, copy.block, copy.value)
            parked.append((copy.place, spare))
        for place, spare in parked:
            self.assigned(place, *self.built(partial(self.read, spare)))

    def body(self, block: Block, results: Sequence[SSAValue] = ()) -> None:
        """The statements of a block, then its yielded values handed to `results`."""
        for op in block.ops:
            if not isinstance(op, _ENDS_A_BODY):
                self.statement(op)
            elif isinstance(op, scf.YieldOp):
                handed = zip(results, op.operands, strict=True)
                self.copies([(result, value) for result, value in handed if result.uses])

    def nested(self, region: Region, results: Sequence[SSAValue] = ()) -> Block:
        """The statements of a region, in a block of their own."""
        first = region.blocks.first
        assert first is not None
        if first.next_block is None:
            return self.collected(partial(self.body, first, results))
        return self.collected(partial(self.blocks, region))

    def branch(self, op: scf.IfOp) -> None:
        then = self.nested(op.true_region, op.results)
        otherwise = self.nested(op.false_region, op.results)
        self.either(partial(self.condition, op.cond), op.cond, then, otherwise)

    def either(
        self,
        test: Callable[[bool], SSAValue],
        asked: SSAValue | None,
        then: Block,
        otherwise: Block,
    ) -> None:
        """An `if` on what `test` makes, the other way round when it is told so. `asked` is
        the one value it asks, if it asks no more."""
        if then.first_op is None and otherwise.first_op is None:
            return
        forks = getattr(self.context.analysis.abi, "forks", ())
        sides = None if asked is None else fork_sides(asked, forks)
        if sides is not None:
            # After a fork the same code runs twice; the test tells which copy this is.
            for block, side in ((then, sides[0]), (otherwise, sides[1])):
                text = StringAttr(f"in the {side} process")
                prepend(block, clike.CommentOp(properties={"text": text}))
        negate = then.first_op is None
        if negate:
            then, otherwise = otherwise, Block()
        made = self.expressed(partial(test, negate))
        self.emit(clike.IfOp(regions=[made, Region(then), Region(otherwise)]))

    def switch(self, op: scf.IndexSwitchOp) -> None:
        if tuple(op.cases.get_values()) == (0,):
            self.zero_or_not(op)
            return
        test, numbers = self.choice(op)
        cases = []
        for region in op.case_regions:
            case = self.nested(region, op.results)
            case.add_op(clike.BreakOp())
            cases.append(Region(case))
        default = Region(self.nested(op.default_region, op.results))
        self.emit(clike.SwitchOp(properties=numbers, regions=[test, default, cases]))

    def choice(self, op: cf.SwitchOp | scf.IndexSwitchOp) -> tuple[Region, dict[str, Attribute]]:
        """What a `switch` goes by, and the number of each case."""
        flag, signed, numbers = numbered(op)
        test = self.expressed(partial(self.signed if signed else self.value, flag))
        return test, {"values": ArrayAttr([IntAttr(number) for number in numbers])}

    def zero_or_not(self, op: scf.IndexSwitchOp) -> None:
        """A `switch` with one case, for 0, as an `if` on its value as a truth: what the
        structuring makes of a flag that says which way to go on."""
        then = self.nested(op.default_region, op.results)
        otherwise = self.nested(op.case_regions[0], op.results)
        if then.first_op is None and otherwise.first_op is None:
            return
        negate = then.first_op is None
        if negate:
            then, otherwise = otherwise, Block()
        flag = partial(self.value, op.arg)
        test = self.expressed(lambda: self.unary("!", flag()) if negate else flag())
        self.emit(clike.IfOp(regions=[test, Region(then), Region(otherwise)]))

    def loop(self, op: scf.WhileOp) -> None:
        found = identity_loop(op)
        if found is None:
            self.tested_loop(op)
            return
        before, closing = found
        carried = list(before.args)
        for result, variable in zip(op.results, carried, strict=True):
            self.places[result] = self.variable(variable)
        self.copies(list(zip(carried, op.arguments, strict=True)))
        tests: list[Region] = []

        def turn() -> None:
            self.body(before)
            tests.append(self.closing_test(closing, carried))

        body = self.collected(turn)
        self.emit(clike.DoOp(regions=[Region(body), tests[0]]))

    def closing_test(self, closing: scf.ConditionOp, carried: Sequence[SSAValue]) -> Region:
        """The test of a loop that tests after it works, made before the copies that end
        a turn, which it must not see."""
        block, test = self.built(partial(self.condition, closing.operands[0]))
        handed = list(zip(carried, closing.operands[1:], strict=True))
        moving = [self.variable(t) for t, v in handed if not is_poison(v) and v is not t]
        if any(mentions(block, place) for place in moving):
            # The copies below would change what the test reads.
            kept = self.fresh(clike.BOOL)
            self.assigned(kept, block, test)
            block, test = self.built(partial(self.read, kept))
        self.copies(handed)
        return self.region(block, test)

    def tested_loop(self, op: scf.WhileOp) -> None:
        """A loop that tests before it works."""
        before, after = op.before_region.blocks.first, op.after_region.blocks.first
        assert before is not None and after is not None
        closing = before.last_op
        assert isinstance(closing, scf.ConditionOp)
        handed = closing.operands[1:]
        self.copies(list(zip(before.args, op.arguments, strict=True)))
        head = self.collected(partial(self.body, before))
        entering = self.handed_on(after.args, handed)
        leaving = self.handed_on(op.results, handed)
        work = self.nested(op.after_region, before.args)
        if head.first_op is None and leaving.first_op is None:
            test = self.expressed(partial(self.condition, closing.operands[0]))
        else:
            # The work before the test, and on the way out the copies the loop leaves with.
            test = self.expressed(partial(self.const, 1, 32))
            leaving.add_op(clike.BreakOp())
            done = self.expressed(partial(self.condition, closing.operands[0], True))
            head.add_op(clike.IfOp(regions=[done, Region(leaving), Region(Block())]))
        moved(entering, head)
        moved(work, head)
        self.emit(clike.WhileOp(regions=[test, Region(head)]))

    def handed_on(self, targets: Sequence[SSAValue], values: Sequence[SSAValue]) -> Block:
        """The copies of `values` to those of `targets` that are read, as statements."""
        pairs = [(t, v) for t, v in zip(targets, values, strict=True) if t.uses]
        return self.collected(partial(self.copies, pairs))

    # Control flow that was not structured

    def label(self, to: Hashable) -> str:
        """The name of where a jump goes: a block, or what else stands for a place."""
        return self.labels.setdefault(to, f"L{len(self.labels) + 1}")

    def blocks(self, region: Region) -> None:
        for index, block in enumerate(region.blocks):
            if index:
                self.emit(clike.LabelOp(properties={"label": StringAttr(self.label(block))}))
            self.body(block)

    def go(self, block: Block, values: Sequence[SSAValue]) -> None:
        self.copies(list(zip(block.args, values, strict=True)))
        label = {"label": StringAttr(self.label(block))}
        self.emit(clike.GotoOp(properties=label, regions=[Region()]))

    def jump(self, op: Operation) -> None:
        if isinstance(op, cf.BranchOp):
            self.go(op.successor, op.arguments)
        elif isinstance(op, cf.ConditionalBranchOp):
            test = self.expressed(partial(self.condition, op.cond))
            then = self.collected(partial(self.go, op.then_block, op.then_arguments))
            otherwise = self.collected(partial(self.go, op.else_block, op.else_arguments))
            self.emit(clike.IfOp(regions=[test, Region(then), Region(otherwise)]))
        elif isinstance(op, cf.SwitchOp):
            self.switched(op)

    def switched(self, op: cf.SwitchOp) -> None:
        test, numbers = self.choice(op)
        sizes = op.case_operand_segments.get_values() if op.case_values is not None else ()
        cases = []
        taken = 0
        for block, size in zip(op.case_blocks, sizes, strict=True):
            handed = op.case_operands[taken : taken + size]
            cases.append(Region(self.collected(partial(self.go, block, handed))))
            taken += size
        default = Region(self.collected(partial(self.go, op.default_block, op.default_operands)))
        self.emit(clike.SwitchOp(properties=numbers, regions=[test, default, cases]))

    # The whole function

    def returns(self, ops: Sequence[Operation]) -> Attribute:
        returned = next(
            (op.values[0] for op in ops if isinstance(op, ReturnOp) and op.values), None
        )
        if returned is None:
            return clike.VoidType()
        signature = self.context.notes.get("signature", {})
        if signature.get("returns_real"):
            return clike.FloatType.of(bits_of(returned))
        return clike.IntType.of(bits_of(returned), bool(signature.get("return_signed")))

    def raised(self) -> clike.FuncOp:
        region = self.function.body
        ops = ops_of(region)
        self.classify(ops)
        self.find_signs(ops)
        self.find_reals(ops, real_places(self.context))
        self.make_parameters(ops)
        statements = self.nested(region)
        body = Block([*self.params, *self.declared])
        moved(statements, body)
        properties = {"sym_name": self.function.sym_name, "returns": self.returns(ops)}
        return clike.FuncOp(properties=properties, regions=[Region(body)])
