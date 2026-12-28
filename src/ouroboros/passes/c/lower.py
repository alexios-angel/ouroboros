"""Lowers a function of the `clike` dialect to p-code over blocks, which the other passes read.

What C leaves to its compiler is settled here: where each variable is kept, how far apart
the elements of an array lie, which numbers a conversion goes through, and which way each
test jumps. A variable whose address nothing takes is a value and no memory. A structure is
passed as the address of a copy, and one a function gives back is written where its first
argument says; both ends of such a call are the program's own, so nothing else can tell.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import islice, zip_longest
from typing import Any

from xdsl.dialects import cf, func
from xdsl.dialects.builtin import (
    ArrayAttr,
    DenseIntElementsAttr,
    IntAttr,
    ModuleOp,
    StringAttr,
    UnitAttr,
    VectorType,
)
from xdsl.dialects.builtin import i1 as TRUTH
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros import _ouro
from ouroboros.abi.libraries import library_function
from ouroboros.analysis.flow import comes_back
from ouroboros.core.registry import register_pass
from ouroboros.db.program import ProgramDB
from ouroboros.dialects import clike, high
from ouroboros.dialects.pcode import (
    BoolOp,
    CallIndOp,
    ConstOp,
    InputOp,
    LoadOp,
    ReadOp,
    ReturnOp,
    StoreOp,
    VarnodeAttr,
    WriteOp,
    compute,
    int_type,
    size_of,
)
from ouroboros.loaders.c_types import (
    VOID,
    Array,
    Field,
    Number,
    Pointer,
    Record,
    Type,
    Types,
)
from ouroboros.passes.c.source import Unsupported, described, types_of
from ouroboros.passes.context import FunctionContext
from ouroboros.passes.pcode import flat, rebuild
from ouroboros.passes.pcode.lift import module_of
from ouroboros.sleigh.types import OPCODE_NUMBERS

Key = tuple[str, int, int]
# Which arguments of a call are floating-point numbers, and whether what it gives is one.
Reals = tuple[Sequence[int], bool]

ADDRESS = 8
LONG = Number(8, signed=True)
# Where the parameters are said to arrive: no register of a processor is out there.
ARGUMENTS = 1 << 20
# What each variable and each parameter is given of the space it is in, or a multiple of it.
ROOM = 16
# A structure of more parts than this is copied by a call of `memcpy`.
FEW_PARTS = 8

TURNED = {">": "<", ">=": "<="}
WHOLE = {
    "+": "INT_ADD", "-": "INT_SUB", "*": "INT_MULT", "&": "INT_AND", "|": "INT_OR",
    "^": "INT_XOR", "<<": "INT_LEFT", "==": "INT_EQUAL", "!=": "INT_NOTEQUAL",
    "/": "INT_DIV", "%": "INT_REM", ">>": "INT_RIGHT", "<": "INT_LESS", "<=": "INT_LESSEQUAL",
}  # fmt: skip
SIGNED = WHOLE | {
    "/": "INT_SDIV", "%": "INT_SREM", ">>": "INT_SRIGHT",
    "<": "INT_SLESS", "<=": "INT_SLESSEQUAL",
}  # fmt: skip
REAL = {
    "+": "FLOAT_ADD", "-": "FLOAT_SUB", "*": "FLOAT_MULT", "/": "FLOAT_DIV",
    "==": "FLOAT_EQUAL", "!=": "FLOAT_NOTEQUAL", "<": "FLOAT_LESS", "<=": "FLOAT_LESSEQUAL",
}  # fmt: skip


@dataclass(slots=True)
class Place:
    """Where something is kept: in `slot`, a variable that is no memory, or at `address`.
    With `bits` it is only the part of the number there that a bit-field has."""

    slot: Key | None = None
    address: SSAValue | None = None
    bits: Field | None = None

    @property
    def at(self) -> SSAValue:
        assert self.address is not None
        return self.address


def is_real(kind: Type) -> bool:
    return isinstance(kind, Number) and kind.real


def is_signed(kind: Type) -> bool:
    return isinstance(kind, Number) and kind.signed


def parts(region: Region) -> tuple[list[Operation], SSAValue]:
    """The operations of an expression, and which value it gives."""
    *ops, last = region.block.ops
    return ops, last.operands[0]


def leaves(types: Types, kind: Type, at: int = 0) -> Iterator[tuple[int, int]]:
    """Where the numbers and pointers a structure is made of lie, and how wide each is. A
    union is one number where one is as wide, and else its bytes."""
    if isinstance(kind, Array):
        for index in range(kind.count or 0):
            yield from leaves(types, kind.of, at + index * types.size(kind.of))
    elif isinstance(kind, Record) and kind.name.startswith("union "):
        size = types.size(kind)
        yield from [(at, size)] if size in (1, 2, 4, 8) else ((at + i, 1) for i in range(size))
    elif isinstance(kind, Record):
        for held in types.layout(kind).fields.values():
            yield from leaves(types, held.type, at + held.offset)
    else:
        yield at, types.width(kind)


def thing(value: SSAValue) -> tuple[int, str] | None:
    """Where the global or function is laid out that a pointer is the address of, and its
    name. None for any other pointer."""
    owner = value.owner
    while isinstance(owner, clike.CastOp):
        owner = owner.operand.owner
    if not isinstance(owner, clike.AddrOp | clike.ReadOp):
        return None
    # An array that is read is the address of its first item.
    read = isinstance(owner, clike.ReadOp) and not isinstance(
        described(clike.held(owner.place)), Array
    )
    place = owner.place.owner
    if read or not isinstance(place, clike.NameOp) or place.address is None:
        return None
    return place.address.data, place.text.data


class Blocks:
    """Builds the blocks of a function, one operation after another."""

    def __init__(self) -> None:
        # What every way through the function comes by first: its parameters, and the
        # addresses of what it keeps in memory.
        self.entry = Block()
        self.block = Block()
        self.region = Region([self.entry, self.block])
        self.entry_ends = cf.BranchOp(self.block)

    def emit(self, op: Operation) -> SSAValue:
        self.block.add_op(op)
        return op.results[0]

    def const(self, number: int, size: int) -> SSAValue:
        return self.emit(ConstOp.of(number, size))

    def compute(self, name: str, inputs: Sequence[SSAValue], size: int) -> SSAValue:
        return self.emit(compute(OPCODE_NUMBERS[name], inputs, size))

    def at(self, block: Block) -> None:
        """Go on in `block`."""
        self.region.add_block(block)
        self.block = block

    def end(self, op: Operation) -> None:
        """End the block with `op`. What comes next is reached by a label, or not at all."""
        self.block.add_op(op)
        self.at(Block())

    def go(self, block: Block) -> None:
        self.end(cf.BranchOp(block))

    def split(self, test: SSAValue, yes: Block, no: Block) -> None:
        """Go to `yes` where a truth holds, and else to `no`."""
        flag = BoolOp.build(operands=[test], result_types=[TRUTH])
        self.block.add_op(flag)
        self.end(cf.ConditionalBranchOp(flag.result, yes, [], no, []))


class Values(Blocks):
    """Works out what C says of values and of the places that hold them."""

    def __init__(self, types: Types) -> None:
        super().__init__()
        self.types = types
        # Each object kept in memory: where it is from where the function began, and its end.
        self.frame: list[tuple[int, int]] = []
        self.below = 0

    # Numbers

    def resized(self, value: SSAValue, signed: bool, size: int) -> SSAValue:
        """A whole number as one `size` bytes wide."""
        held = size_of(value)
        if held == size:
            return value
        if held > size:
            return self.compute("SUBPIECE", [value, self.const(0, 4)], size)
        return self.compute("INT_SEXT" if signed else "INT_ZEXT", [value], size)

    def converted(self, value: SSAValue, was: Type, kind: Type) -> SSAValue:
        """A number or a pointer as another type of either."""
        size = self.types.width(kind)
        if isinstance(kind, Number) and kind.truth:
            return self.truth(value, was)
        if is_real(was) and is_real(kind):
            return value if was == kind else self.compute("FLOAT2FLOAT", [value], size)
        if is_real(kind):
            # The operation takes its input for one with a sign.
            wide = value if is_signed(was) else self.resized(value, False, 2 * size_of(value))
            return self.compute("INT2FLOAT", [wide], size)
        if is_real(was):
            # What it gives has a sign, and must hold every number of the type.
            wide = max(4, size if is_signed(kind) else 2 * size)
            return self.resized(self.compute("TRUNC", [value], wide), True, size)
        return self.resized(value, is_signed(was), size)

    def truth(self, value: SSAValue, was: Type) -> SSAValue:
        zero = self.const(0, size_of(value))
        return self.compute("FLOAT_NOTEQUAL" if is_real(was) else "INT_NOTEQUAL", [value, zero], 1)

    def moved(self, base: SSAValue, sign: str, index: SSAValue, step: int) -> SSAValue:
        """The address `index` steps from `base`, one way or the other."""
        far = self.compute("INT_MULT", [index, self.const(step, ADDRESS)], ADDRESS)
        return self.compute(WHOLE[sign], [base, far], ADDRESS)

    def past(self, base: SSAValue, offset: int) -> SSAValue:
        return self.compute("INT_ADD", [base, self.const(offset, ADDRESS)], ADDRESS)

    # Places

    def slot(self, size: int) -> Place:
        """A variable that is a value and no memory."""
        self.below += ROOM
        return Place(slot=("stack", -self.below, size))

    def room(self, kind: Type) -> SSAValue:
        """The address of memory of the function's own for something of a type."""
        size = self.types.size(kind)
        self.below += ROOM * -(-size // ROOM)
        self.frame.append((-self.below, size))
        given = {"offset": IntAttr(-self.below), "size": IntAttr(size)}
        made = high.VarOp.build(properties=given, result_types=[int_type(ADDRESS)])
        self.entry.add_op(made)
        return made.result

    def load(self, place: Place, kind: Type) -> SSAValue:
        """What a place holds. A structure or an array is where it is."""
        if place.slot is not None:
            return self.emit(ReadOp.of(*place.slot))
        if isinstance(kind, Array | Record):
            return place.at
        held = self.emit(LoadOp.of(place.at, self.types.width(kind)))
        return held if place.bits is None else self.cut(held, place.bits, place.bits.start)

    def store(self, place: Place, value: SSAValue, kind: Type) -> SSAValue:
        """Put a value in a place. Gives what the place then holds."""
        if isinstance(kind, Record):
            self.copy(place.at, value, kind)
        elif place.slot is not None:
            self.block.add_op(WriteOp.of(*place.slot, value))
        elif place.bits is not None:
            self.block.add_op(StoreOp.of(place.at, self.mixed(place, value, place.bits)))
            return self.cut(value, place.bits, 0)
        else:
            self.block.add_op(StoreOp.of(place.at, value))
        return value

    def cut(self, value: SSAValue, held: Field, start: int) -> SSAValue:
        """The bits of a number from `start` on that a bit-field has, as a number."""
        size = size_of(value)
        if is_signed(held.type):
            over = 8 * size - held.width
            up = self.compute("INT_LEFT", [value, self.const(over - start, 4)], size)
            return self.compute("INT_SRIGHT", [up, self.const(over, 4)], size)
        down = self.compute("INT_RIGHT", [value, self.const(start, 4)], size) if start else value
        return self.compute("INT_AND", [down, self.const((1 << held.width) - 1, size)], size)

    def mixed(self, place: Place, value: SSAValue, held: Field) -> SSAValue:
        """The number at a bit-field's address with `value` for the bits it has."""
        size, mask = size_of(value), (1 << held.width) - 1
        old = self.emit(LoadOp.of(place.at, size))
        rest = self.compute("INT_AND", [old, self.const(~(mask << held.start), size)], size)
        new = self.compute("INT_AND", [value, self.const(mask, size)], size)
        if held.start:
            new = self.compute("INT_LEFT", [new, self.const(held.start, 4)], size)
        return self.compute("INT_OR", [rest, new], size)

    def copy(self, to: SSAValue, source: SSAValue, kind: Type) -> None:
        """Copy a structure from one address to another."""
        found = dict.fromkeys(islice(leaves(self.types, kind), FEW_PARTS + 1))
        if len(found) > FEW_PARTS:
            size = self.const(self.types.size(kind), ADDRESS)
            self.called("memcpy", [to, source, size], ADDRESS)
            return
        for offset, size in found:
            value = self.emit(LoadOp.of(self.past(source, offset), size))
            self.block.add_op(StoreOp.of(self.past(to, offset), value))

    def called(
        self,
        callee: str | SSAValue,
        given: Sequence[SSAValue],
        size: int,
        reals: Reals = ((), False),
    ) -> SSAValue | None:
        """A call of a function by its name, or of an address. It gives `size` bytes."""
        told: dict[str, Attribute] = {}
        # In the order `flat.write` takes them in.
        if isinstance(callee, str):
            told["callee"] = StringAttr(callee)
        if reals[0]:
            told["reals"] = ArrayAttr([IntAttr(index) for index in reals[0]])
        if reals[1]:
            told["returns_real"] = UnitAttr()
        results = [[int_type(size)] if size else []]
        if isinstance(callee, str):
            made: Operation = high.CallOp.build(
                operands=[given], properties=told, result_types=results
            )
        else:
            made = CallIndOp.build(operands=[callee, given], properties=told, result_types=results)
        self.block.add_op(made)
        return made.results[0] if size else None


class Lowering(Values):
    """Lowers one function."""

    def __init__(self, program: ProgramDB, types: Types, source: clike.FuncOp) -> None:
        super().__init__(types)
        self.program = program
        self.source = source
        self.returns = described(source.returns)
        self.signature = self.signature_of(source.sym_name.data)
        if not isinstance(self.returns, Record) and not self.signature["returns"]:
            self.returns = VOID
        self.values: dict[SSAValue, SSAValue] = {}
        self.places: dict[SSAValue, Place] = {}
        self.parameters: list[Key] = []
        # Where a structure it gives back is written: its first argument says.
        self.gives = self.given(ADDRESS) if isinstance(self.returns, Record) else None
        self.labels: dict[str, Block] = {}
        # Where `continue` and `break` go, innermost loop last.
        self.around: list[tuple[Block, Block]] = []

    def signature_of(self, name: str) -> dict[str, Any]:
        function = self.program.function_named(name)
        own = function is not None and function.signature
        return json.loads(function.signature) if own else {}

    def lowered(self) -> Region:
        self.statements(self.source.body)
        self.leave(None)
        self.entry.add_op(self.entry_ends)
        # The parameters are the only places that are in a space of a language.
        written = flat.write(self.region, ("register",))
        rebuild.put(self.region, written, _ouro.promote(written.numbers))
        return self.region

    # Variables

    def given(self, size: int) -> SSAValue:
        """The next of the parameters, as it arrives."""
        size = self.signature["param_sizes"].get(str(len(self.parameters)), size)
        self.parameters.append(("register", ARGUMENTS + ROOM * len(self.parameters), size))
        where = {"varnode": VarnodeAttr.of(*self.parameters[-1])}
        made = InputOp.build(properties=where, result_types=[int_type(size)])
        self.entry.add_op(made)
        return made.result

    def parameter(self, op: clike.ParamOp) -> None:
        kind = described(clike.held(op.result))
        value = self.given(self.types.width(kind))
        if isinstance(kind, Record):
            self.places[op.result] = Place(address=value)
            return
        if isinstance(kind, Number) and size_of(value) != self.types.width(kind):
            # Defined in the way of before 1989, it is passed what C widens its type to.
            value = self.converted(value, replace(kind, size=size_of(value)), kind)
        self.declared(op)
        self.store(self.places[op.result], value, kind)

    def declared(self, op: clike.Variable) -> None:
        """Where a variable is kept: in memory if something takes its address."""
        kind = described(clike.held(op.result))
        alone = all(
            isinstance(use.operation, clike.ReadOp | clike.AssignOp) for use in op.result.uses
        )
        value = alone and isinstance(kind, Number | Pointer)
        self.places[op.result] = (
            self.slot(self.types.width(kind)) if value else Place(address=self.room(kind))
        )

    # Statements

    def statements(self, region: Region) -> None:
        for op in region.block.ops if region.blocks else ():
            _STATEMENTS[type(op)](self, op)

    def inside(self, block: Block, region: Region, after: Block) -> None:
        """The statements of a region, in a block of their own that goes on to `after`."""
        self.at(block)
        self.statements(region)
        self.go(after)

    def expression(self, op: clike.ExprOp) -> None:
        self.worked_out(op.value)

    def returned(self, op: clike.ReturnOp) -> None:
        self.leave(self.worked_out(op.value) if op.value.blocks else None)

    def leave(self, value: SSAValue | None) -> None:
        """Go back to the caller. A value it is owed and not given is 0."""
        kind, handed = self.returns, []
        if self.gives is not None and value is not None:
            self.copy(self.gives, value, kind)
        elif self.gives is None and kind != VOID:
            handed = [self.const(0, self.types.width(kind)) if value is None else value]
        told = {"returns_real": UnitAttr()} if is_real(kind) else {}
        self.end(ReturnOp.build(operands=[handed], properties=told))

    def branch(self, op: clike.IfOp) -> None:
        then, after = Block(), Block()
        otherwise = after if op.otherwise.block.first_op is None else Block()
        self.decide(*parts(op.cond), then, otherwise)
        self.inside(then, op.then, after)
        if otherwise is not after:
            self.inside(otherwise, op.otherwise, after)
        self.at(after)

    def turns(self, body: Block, region: Region, again: Block, after: Block) -> None:
        """The body of a loop, which goes on to `again` and leaves to `after`."""
        self.around.append((again, after))
        self.inside(body, region, again)
        self.around.pop()

    def while_(self, op: clike.WhileOp) -> None:
        test, body, after = Block(), Block(), Block()
        self.go(test)
        self.at(test)
        self.decide(*parts(op.cond), body, after)
        self.turns(body, op.body, test, after)
        self.at(after)

    def do(self, op: clike.DoOp) -> None:
        body, test, after = Block(), Block(), Block()
        self.go(body)
        self.turns(body, op.body, test, after)
        self.at(test)
        self.decide(*parts(op.cond), body, after)
        self.at(after)

    def for_(self, op: clike.ForOp) -> None:
        test, body, step, after = Block(), Block(), Block(), Block()
        self.go(test)
        self.at(test)
        if op.cond.blocks:
            self.decide(*parts(op.cond), body, after)
        else:
            self.go(body)
        self.turns(body, op.body, step, after)
        self.at(step)
        if op.step.blocks:
            self.worked_out(op.step)
        self.go(test)
        self.at(after)

    def switch(self, op: clike.SwitchOp) -> None:
        """A `switch`, each of whose cases is a jump to its label."""
        value = self.worked_out(op.value)
        assert value is not None
        default, *cases = (self.labelled(one.block.first_op) for one in (op.default, *op.cases))
        if not cases:
            self.go(default)
            return
        kind = VectorType(value.type, [len(cases)])
        numbers = DenseIntElementsAttr.from_list(  # ty: ignore[no-matching-overload]
            kind, [one.data for one in op.values]
        )
        self.end(cf.SwitchOp(value, default, [], numbers, cases, [[] for _ in cases]))

    def labelled(self, op: Operation | None) -> Block:
        """The block of the label an operation names."""
        assert isinstance(op, clike.LabelOp | clike.GotoOp)
        return self.labels.setdefault(op.label.data, Block())

    def label(self, op: clike.LabelOp) -> None:
        block = self.labelled(op)
        self.go(block)
        self.at(block)

    def goto(self, op: clike.GotoOp) -> None:
        self.go(self.labelled(op))

    def break_(self, _: clike.BreakOp) -> None:
        self.go(self.around[-1][1])

    def continue_(self, _: clike.ContinueOp) -> None:
        self.go(self.around[-1][0])

    # Expressions

    def worked_out(self, region: Region) -> SSAValue | None:
        """Work out an expression. One that gives nothing has no value."""
        ops, value = parts(region)
        self.evaluate(ops)
        return self.found(value)

    def found(self, value: SSAValue) -> SSAValue | None:
        """What an expression gave, or nothing where that is what its type says."""
        return None if isinstance(value.type, clike.VoidType) else self.values[value]

    def evaluate(self, ops: Sequence[Operation]) -> None:
        """Work out operations in their order."""
        waiting: list[Operation] = []
        for op, after in zip_longest(ops, ops[1:]):
            waiting.append(op)
            # Before a choice, or a `!` that turns one round, a truth may be jumps and no value.
            if not isinstance(after, clike.ChooseOp | clike.UnaryOp):
                self.evaluated(*waiting)
                waiting = []

    def evaluated(self, *ops: Operation) -> None:
        """Work out an operation, after those before it whose truth it tests."""
        *before, op = ops
        if isinstance(op, clike.ChooseOp):
            self.choose(op, before)
            return
        for one in before:
            self.evaluated(one)
        made = _EXPRESSIONS[type(op)](self, op)
        if isinstance(made, Place):
            self.places[op.results[0]] = made
        elif made is not None:
            self.values[op.results[0]] = made

    def decide(self, ops: Sequence[Operation], value: SSAValue, yes: Block, no: Block) -> None:
        """Work out a truth, and go to `yes` where it holds and else to `no`. What only turns
        a truth round, or chooses between two, is a jump and no value."""
        last = ops[-1] if ops and ops[-1] is value.owner else None
        if isinstance(last, clike.UnaryOp) and last.op.data == "!":
            self.decide(ops[:-1], last.operand, no, yes)
        elif isinstance(last, clike.ChooseOp):
            then, otherwise = Block(), Block()
            self.decide(ops[:-1], last.cond, then, otherwise)
            for block, side in ((then, last.then), (otherwise, last.otherwise)):
                self.at(block)
                self.decide(*parts(side), yes, no)
        else:
            self.evaluate(ops)
            if isinstance(last, clike.ConstOp):
                self.go(yes if last.value.data else no)
            else:
                self.split(self.values[value], yes, no)

    def choose(self, op: clike.ChooseOp, before: Sequence[Operation]) -> None:
        """`cond ? then : otherwise`, with the operations its test is still to be worked out
        by."""
        kind = described(op.result.type)
        size = ADDRESS if isinstance(kind, Record) else self.types.width(kind)
        kept = self.slot(size) if size else None
        then, otherwise, after = Block(), Block(), Block()
        self.decide(before, op.cond, then, otherwise)
        for block, side in ((then, op.then), (otherwise, op.otherwise)):
            self.at(block)
            value = self.worked_out(side)
            if kept is not None and value is not None:
                self.store(kept, value, VOID)
            self.go(after)
        self.at(after)
        if kept is not None:
            self.values[op.result] = self.load(kept, VOID)

    def constant(self, op: clike.ConstOp) -> SSAValue:
        return self.const(op.value.data, self.types.width(described(op.result.type)))

    def name(self, op: clike.NameOp) -> Place:
        assert op.address is not None
        return Place(address=self.const(op.address.data, ADDRESS))

    def read(self, op: clike.ReadOp) -> SSAValue:
        return self.load(self.places[op.place], described(clike.held(op.place)))

    def assign(self, op: clike.AssignOp) -> SSAValue:
        kind = described(clike.held(op.place))
        return self.store(self.places[op.place], self.values[op.value], kind)

    def address(self, op: clike.AddrOp) -> SSAValue:
        return self.places[op.place].at

    def pointed(self, op: clike.DerefOp) -> Place:
        return Place(address=self.values[op.pointer])

    def held(self, op: clike.CompoundOp) -> Place:
        return Place(address=self.values[op.value])

    def member(self, op: clike.MemberOp) -> Place:
        whole = described(clike.held(op.base))
        assert isinstance(whole, Record)
        found = self.types.layout(whole).fields[op.field.data]
        address = self.past(self.places[op.base].at, found.offset)
        return Place(address=address, bits=found if found.width else None)

    def element(self, op: clike.SubscriptOp) -> Place:
        index = self.index(op.index)
        step = self.types.step(described(clike.held(op.result)))
        return Place(address=self.moved(self.values[op.base], "+", index, step))

    def index(self, value: SSAValue) -> SSAValue:
        """A number of steps, as wide as the address it is added to."""
        return self.resized(self.values[value], is_signed(described(value.type)), ADDRESS)

    def binary(self, op: clike.BinaryOp) -> SSAValue:
        sign, lhs, rhs = op.op.data, op.lhs, op.rhs
        left, right = described(lhs.type), described(rhs.type)
        if sign in ("+", "-") and Pointer in (type(left), type(right)):
            return self.walked(sign, lhs, rhs)
        if sign in TURNED:
            sign, lhs, rhs = TURNED[sign], rhs, lhs
        names = REAL if is_real(left) else SIGNED if is_signed(left) else WHOLE
        size = self.types.width(described(op.result.type))
        return self.compute(names[sign], [self.values[lhs], self.values[rhs]], size)

    def walked(self, sign: str, lhs: SSAValue, rhs: SSAValue) -> SSAValue:
        """A pointer and a number of steps, or how many steps lie between two pointers."""
        left, right = described(lhs.type), described(rhs.type)
        if not isinstance(left, Pointer):
            lhs, rhs, left, right = rhs, lhs, right, left
        assert isinstance(left, Pointer)
        step = self.types.step(left.to)
        if not isinstance(right, Pointer):
            return self.moved(self.values[lhs], sign, self.index(rhs), step)
        sides = [self.values[lhs], self.values[rhs]]
        named = [thing(lhs), thing(rhs)]
        if None not in named and named[0] != named[1]:
            sides = [self.emit(self.symbol(one)) for one in named if one is not None]
        apart = self.compute("INT_SUB", sides, ADDRESS)
        if step == 1:
            return apart
        return self.compute("INT_SDIV", [apart, self.const(step, ADDRESS)], ADDRESS)

    @staticmethod
    def symbol(one: tuple[int, str]) -> high.SymbolOp:
        """The address of a thing as nothing but its name: how far two things are apart is
        for whoever puts them in memory, and not for where they are laid out here."""
        address, name = one
        given = {"address": IntAttr(address), "symbol": StringAttr(name)}
        return high.SymbolOp.build(properties=given, result_types=[int_type(ADDRESS)])

    def unary(self, op: clike.UnaryOp) -> SSAValue:
        names = {"!": "BOOL_NEGATE", "~": "INT_NEGATE", "-": "INT_2COMP"}
        name = "FLOAT_NEG" if is_real(described(op.operand.type)) else names[op.op.data]
        value = self.values[op.operand]
        return self.compute(name, [value], size_of(value))

    def cast(self, op: clike.CastOp) -> SSAValue | None:
        kind = described(op.result.type)
        if kind == VOID:
            return self.found(op.operand)
        return self.converted(self.values[op.operand], described(op.operand.type), kind)

    def call(self, op: clike.CallOp) -> SSAValue | None:
        arguments, returns = list(op.arguments), described(op.result.type)
        callee = self.values[arguments.pop(0)] if op.callee is None else op.callee.data
        given = [(self.values[one], described(one.type)) for one in arguments]
        if isinstance(callee, str):
            self.check(callee, [returns, *(kind for _, kind in given)])
        handed = [self.passed(value, kind) for value, kind in given]
        if not isinstance(returns, Record):
            return self.handed(callee, handed, returns)
        room = self.room(returns)
        self.handed(callee, [(room, Pointer(returns)), *handed], VOID)
        return room

    def handed(
        self, callee: str | SSAValue, given: list[tuple[SSAValue, Type]], returns: Type
    ) -> SSAValue | None:
        """A call with its arguments as they are handed over."""
        said: dict[str, Any] = {}
        if isinstance(callee, str):
            given, said = self.fitted(callee, given), self.signature_of(callee)
        reals = [index for index, (_, kind) in enumerate(given) if is_real(kind)]
        width = self.types.width(returns)
        size = width if said.get("returns", True) else 0
        values = [value for value, _ in given]
        made = self.called(callee, values, size, (reals, size > 0 and is_real(returns)))
        if isinstance(callee, str) and not comes_back(self.program, callee):
            # What is written after it is never reached.
            self.leave(None)
        # A function that gives nothing where its type says it does is asked for in vain.
        return made or (self.const(0, width) if width else None)

    def check(self, name: str, kinds: Sequence[Type]) -> None:
        """Refuse a call that hands a structure to a function of a library, or takes one of
        it: how that is done is the library's to say."""
        function = self.program.function_named(name)
        own = function is not None and not function.thunk
        if not own and any(isinstance(kind, Record) for kind in kinds):
            raise Unsupported(f"a structure passed to or from `{name}`, which is not its own")

    def passed(self, value: SSAValue, kind: Type) -> tuple[SSAValue, Type]:
        """An argument as it is handed over: a structure as the address of a copy."""
        if not isinstance(kind, Record):
            return value, kind
        room = self.room(kind)
        self.copy(room, value, kind)
        return room, Pointer(kind)

    def fitted(self, name: str, given: list[tuple[SSAValue, Type]]) -> list[tuple[SSAValue, Type]]:
        """The arguments a function takes, of those a call without a prototype hands it: one
        it does not take is left out, and one left out is 0."""
        library = library_function(self.program, name)
        if library is not None:
            given = given + [(self.const(0, 8), LONG)] * (len(library.takes) - len(given))
            return given if library.variadic else given[: len(library.takes)]
        function = self.program.function_named(name)
        if function is None or function.thunk or not function.signature:
            return given
        said = json.loads(function.signature)
        taken = []
        for index in range(said["params"]):
            real = index in said.get("reals", ())
            kind = Number(said["param_sizes"][str(index)], real=real)
            value, was = given[index] if index < len(given) else (self.const(0, 8), LONG)
            taken.append((self.converted(value, was, kind), kind))
        return taken


_STATEMENTS: dict[type[Operation], Callable[[Lowering, Any], None]] = {
    clike.ParamOp: Lowering.parameter,
    clike.LocalOp: Lowering.declared,
    clike.ExprOp: Lowering.expression,
    clike.ReturnOp: Lowering.returned,
    clike.IfOp: Lowering.branch,
    clike.WhileOp: Lowering.while_,
    clike.DoOp: Lowering.do,
    clike.ForOp: Lowering.for_,
    clike.SwitchOp: Lowering.switch,
    clike.LabelOp: Lowering.label,
    clike.GotoOp: Lowering.goto,
    clike.BreakOp: Lowering.break_,
    clike.ContinueOp: Lowering.continue_,
}
_EXPRESSIONS: dict[type[Operation], Callable[[Lowering, Any], SSAValue | Place | None]] = {
    clike.ConstOp: Lowering.constant,
    clike.NameOp: Lowering.name,
    clike.ReadOp: Lowering.read,
    clike.AssignOp: Lowering.assign,
    clike.AddrOp: Lowering.address,
    clike.DerefOp: Lowering.pointed,
    clike.CompoundOp: Lowering.held,
    clike.MemberOp: Lowering.member,
    clike.SubscriptOp: Lowering.element,
    clike.BinaryOp: Lowering.binary,
    clike.UnaryOp: Lowering.unary,
    clike.CastOp: Lowering.cast,
    clike.CallOp: Lowering.call,
}


@register_pass
class LowerC:
    """Lowers a function of C source, for the passes that read p-code."""

    name = "c_lower"

    def apply(self, module: ModuleOp, context: FunctionContext) -> None:
        source = module.body.block.first_op
        assert isinstance(source, clike.FuncOp)
        program = context.analysis.program
        lowering = Lowering(program, types_of(program), source)
        region = lowering.lowered()
        context.notes["pairs"] = []
        context.notes["signature"] = lowering.signature
        context.notes["parameters"] = lowering.parameters
        context.notes["frame"] = lowering.frame
        made = module_of(program, context.entry, region).body.block.first_op
        assert isinstance(made, func.FuncOp)
        made.detach()
        module.body.block.insert_op_before(made, source)
        module.body.block.erase_op(source, safe_erase=False)
