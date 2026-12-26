"""Writes what p-code works out as expressions of the syntax tree.

What becomes a variable and what is written in place, which variables are signed, the casts
and the places memory is reached through are decided as the C printer decides them
(`Statements` holds the rules both use).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import cast

from xdsl.dialects import arith, ub
from xdsl.dialects.builtin import IntAttr, StringAttr
from xdsl.ir import Attribute, Operation, SSAValue

from ouroboros.abi.libraries import Constants, interfaces
from ouroboros.dialects import clike, high
from ouroboros.dialects.clike import CODE, OPPOSITE
from ouroboros.dialects.pcode import (
    NUMBER_OF,
    BoolOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    Compute,
    ConstOp,
    InputOp,
    LoadOp,
    UndefOp,
    constant,
    opcode_of,
)
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.clike.raiser import Raiser
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.graph.edges import bits_of
from ouroboros.passes.pcode.rules import match
from ouroboros.passes.pcode.statements import CALLS, OPERATORS, REAL_READS, SCALARS, Statements
from ouroboros.passes.pcode.types import called_as
from ouroboros.sleigh.types import OPCODES

# Signed operators whose result is read back as an unsigned number.
SIGNED_RESULTS = frozenset({"/", "%", ">>"})


def whole(bits: int) -> int:
    """The narrowest of C's whole numbers, of 8, 16, 32, 64 and 128 bits, to hold a value
    of `bits` bits."""
    # ponytail: past 128 bits this is a width C lacks.
    return 1 << (bits - 1).bit_length()


def spelled(names: Constants | None, argument: SSAValue) -> str | None:
    """A constant argument by the name its parameter's constants give it, if any."""
    number = constant(argument)
    if names is None or number is None:
        return None
    bits = bits_of(argument)
    signed = number - (1 << bits) if number >> (bits - 1) else number
    return names.spell(signed) or names.spell(number)


class Expressions(Statements, Raiser):
    """What a structured function of p-code works out, as expressions."""

    def __init__(self, context: FunctionContext) -> None:
        super().__init__()
        self.context = context
        self.language = context.analysis.language
        # The variables that values share which `merge` gave one name, and those of the frame.
        self.shared: dict[str, SSAValue] = {}
        self.frame: dict[str, SSAValue] = {}
        # The widest each parameter is read as, in bits.
        self.widest: dict[int, int] = {}

    # Variables

    def kind_of(self, value: SSAValue) -> Attribute:
        key = self.sign_key(value)
        if key in self.real_keys:
            return clike.FloatType.of(bits_of(value))
        return clike.IntType.of(bits_of(value), key in self.signed_keys)

    def variable(self, value: SSAValue) -> SSAValue:
        """The variable a value lives in, which is that of every value `merge` gave its name."""
        name = self.sign_key(value)
        if value not in self.places and isinstance(name, str):
            if name not in self.shared:
                self.shared[name] = self.fresh(self.kind_of(value))
            self.places[value] = self.shared[name]
        return super().variable(value)

    def unset(self, value: SSAValue) -> bool:
        return isinstance(value.owner, ub.PoisonOp | UndefOp)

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

    # Expressions

    def undefined(self, bits: int) -> SSAValue:
        return self.add(clike.UndefinedOp(result_types=[clike.IntType.of(bits)]))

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

    # Calls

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
