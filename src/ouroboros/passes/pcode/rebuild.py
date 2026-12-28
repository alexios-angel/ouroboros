"""The objects of a function, made or set right from numbers in the layout of `flat.py`.

`put` and `put_nested` give a function the shape an answer of a compiled twin describes,
and `build` makes a function anew from the numbers of one. All three set the fields of
xDSL's objects themselves, and leave them as xDSL's own methods would have.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from typing import Any

from xdsl.dialects import arith, cf
from xdsl.dialects.builtin import (
    UNKNOWN_LOC,
    ArrayAttr,
    DenseArrayBase,
    DenseIntElementsAttr,
    IndexType,
    IntAttr,
    IntegerType,
    ModuleOp,
    StringAttr,
    UnitAttr,
    VectorType,
    i1,
    i32,
    i64,
)
from xdsl.ir import Attribute, Block, BlockArgument, Operation, OpResult, Region, SSAValue
from xdsl.ir.core import SSAValues, _Operand, _Successor

from ouroboros.dialects.pcode import AT, VarnodeAttr, _number, int_type
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode.flat import (
    _CASE_SEGMENTS,
    _CASES,
    _FRAME,
    _INDEX,
    _SEGMENTS,
    _WORD,
    CARRIES,
    CLASS_OF,
    VERSION,
    Written,
)
from ouroboros.passes.pcode.ssa import STACK

_NOTHING_READ: SSAValues[SSAValue] = SSAValues()


@lru_cache(maxsize=64)
def _type_of(width: int) -> Attribute:
    """The plain integer type `width` bits wide, as the dialect's own code makes it, or the
    type `index`."""
    if width == _INDEX:
        return IndexType()
    if width == 1:
        return i1
    if width <= 0:
        raise ValueError(f"a type {width} bits wide")
    return int_type(width // 8) if width % 8 == 0 else IntegerType(width)


@lru_cache(maxsize=4096)
def _noted(address: int) -> IntAttr:
    return IntAttr(address)


@lru_cache(maxsize=64)
def _segments(then: int, other: int) -> DenseArrayBase:
    """What a branch two ways says of how many values it hands each way."""
    return DenseArrayBase.from_list(i32, (1, then, other))


# -- numbers read ------------------------------------------------------------------------


class _Numbers:
    """The numbers of a function or of an answer, and how far they are read."""

    __slots__ = ("at", "numbers", "spaces")

    def __init__(self, numbers: Sequence[int], at: int, spaces: Sequence[str]) -> None:
        self.numbers = numbers
        self.at = at
        self.spaces = spaces

    def next(self) -> int:
        """The next number."""
        number = self.numbers[self.at]
        self.at += 1
        return number

    def several(self) -> Sequence[int]:
        """The numbers of a list, which begins with how many they are."""
        start = self.at + 1
        self.at = start + self.numbers[self.at]
        return self.numbers[start : self.at]

    def place(self) -> VarnodeAttr:
        """A place, whose form is read."""
        space, offset, size = self.next(), self.next(), self.next()
        if space == _FRAME:
            return VarnodeAttr.of(STACK, offset, size)
        return VarnodeAttr.of(self.spaces[space], offset & _WORD, size)

    def places(self) -> ArrayAttr[VarnodeAttr]:
        found = []
        for _ in range(self.next()):
            # The form of each, which is a place.
            self.next()
            found.append(self.place())
        return ArrayAttr(found)

    def whole(self) -> int:
        """A constant's number, from its words of 64 bits, the lowest first."""
        whole = 0
        for place, word in enumerate(self.several()):
            whole |= (word & _WORD) << 64 * place
        return whole

    def carried(self, number: int) -> tuple[dict[str, Attribute], dict[str, Any]]:
        """The attributes and the properties of an operation of the class `number`."""
        attributes: dict[str, Attribute] = {}
        properties: dict[str, Any] = {}
        for _ in range(self.next()):
            place, _form = self.next(), self.next()
            if place == 0:
                attributes[AT] = _noted(self.next() & _WORD)
            else:
                name, what = CARRIES[number][place - 1]
                properties[name] = _READ[what](self)
        return attributes, properties


# The attribute a property is, by the table's word for what it holds. A constant's number
# is given as it is: it only gets a type once the operation's result has one.
_READ: dict[str, Callable[[_Numbers], Any]] = {
    "flag": lambda numbers: UnitAttr(),
    "int": lambda numbers: IntAttr(numbers.next()),
    "address": lambda numbers: _noted(numbers.next() & _WORD),
    "text": lambda numbers: StringAttr(bytes(numbers.several()).decode()),
    "place": _Numbers.place,
    "places": _Numbers.places,
    "counts": lambda numbers: ArrayAttr([IntAttr(count) for count in numbers.several()]),
    "handed": lambda numbers: _segments(*numbers.several()[1:]),
    "ints": lambda numbers: DenseArrayBase.from_list(i64, numbers.several()),
    "addresses": lambda numbers: ArrayAttr([_noted(one & _WORD) for one in numbers.several()]),
    "number": _Numbers.whole,
}


# -- the links between objects -----------------------------------------------------------


def _hold(region: Region, blocks: Sequence[Block]) -> None:
    """Make `blocks` all that `region` holds, in their order."""
    before: Block | None = None
    for block in blocks:
        block.parent = region
        block._prev_block = before
        block._next_block = None
        if before is not None:
            before._next_block = block
        before = block
    region._first_block = blocks[0] if blocks else None
    region._last_block = before


def _fill(block: Block, ops: Sequence[Operation]) -> None:
    """Make `ops` all that `block` holds, in their order."""
    before: Operation | None = None
    for op in ops:
        op.parent = block
        op._prev_op = before
        op._next_op = None
        if before is not None:
            before._next_op = op
        before = op
    block._first_op = ops[0] if ops else None
    block._last_op = before


def _read(op: Operation, values: tuple[SSAValue, ...]) -> None:
    """Have `op` read `values`. Who reads each value is for `_link_readers`."""
    if values != op._operands:
        op._operands = SSAValues(values)
    uses, size = op._operand_uses, len(values)
    if len(uses) != size:
        more = [_Operand(op, index) for index in range(len(uses), size)]
        op._operand_uses = (*uses[:size], *more)


def _lead(op: Operation, blocks: tuple[Block, ...]) -> None:
    """Have `op` lead to `blocks`. What leads to each block is for `_link_branches`."""
    op._successors = blocks
    uses, size = op._successor_uses, len(blocks)
    if len(uses) != size:
        more = [_Successor(op, index) for index in range(len(uses), size)]
        op._successor_uses = (*uses[:size], *more)
    # A branch says how many values it hands each way, as `Edge.assign` has it say.
    if type(op) is cf.ConditionalBranchOp:
        op.properties[_SEGMENTS] = _segments(len(blocks[0]._args), len(blocks[1]._args))
    elif type(op) is cf.SwitchOp:
        _hand_each_case(op, [len(block._args) for block in blocks])


def _hand_each_case(op: cf.SwitchOp, handed: list[int]) -> None:
    """Have a switch say how many values it hands its default and each case.

    The numbers of the cases of a new one get the type of the number it goes by. As xDSL
    makes one with no case, it says nothing of their numbers.
    """
    default, *cases = handed
    op.properties[_CASE_SEGMENTS] = DenseArrayBase.from_list(i32, cases)
    op.properties[_SEGMENTS] = DenseArrayBase.from_list(i32, [1, default, sum(cases)])
    numbers = op.properties.get(_CASES)
    if not cases:
        op.properties.pop(_CASES, None)
    elif isinstance(numbers, DenseArrayBase):
        kind: Any = VectorType(op._operands[0].type, [len(cases)])
        op.properties[_CASES] = DenseIntElementsAttr.from_list(kind, numbers.get_values())


def _linked(uses: list[Any]) -> Any:
    """Make `uses` one list of readers, in their order, and give its head."""
    before = None
    for use in uses:
        use._prev_use = before
        if before is not None:
            before._next_use = use
        before = use
    if before is None:
        return None
    before._next_use = None
    return uses[0]


def _link_readers(
    numbers: Sequence[int], at: int, values: Sequence[SSAValue], ops: Sequence[Operation]
) -> int:
    """Link what reads each of `values`, as listed from `at` on. Gives where the lists end."""
    for value in values:
        stop = at + 1 + 2 * numbers[at]
        value.first_use = _linked(
            [ops[numbers[i]]._operand_uses[numbers[i + 1]] for i in range(at + 1, stop, 2)]
        )
        at = stop
    return at


def _link_branches(
    numbers: Sequence[int], at: int, blocks: Sequence[Block], ops: Sequence[Operation]
) -> int:
    """Link what leads to each of `blocks`, as listed from `at` on. Gives where the lists end."""
    for block in blocks:
        stop = at + 1 + 2 * numbers[at]
        block.first_use = _linked(
            [ops[numbers[i]]._successor_uses[numbers[i + 1]] for i in range(at + 1, stop, 2)]
        )
        at = stop
    return at


# -- an answer put back ------------------------------------------------------------------


class _Shape(_Numbers):
    """A function being given the shape an answer describes: how far the answer is read, and
    the objects its numbers stand for, the ones written first and the new ones after them.

    An answer region by region (`nested`) says of no operation where it leads.
    """

    __slots__ = (
        "alike",
        "arguments",
        "blocks",
        "kept_blocks",
        "kept_ops",
        "kept_values",
        "nested",
        "ops",
        "types",
        "values",
    )

    def __init__(self, written: Written, answer: Sequence[int], *, nested: bool) -> None:
        # The first two numbers say what the answer is and what the step answered.
        super().__init__(answer, 2, ())
        self.nested = nested
        self.alike = written.alike
        self.types = list(written.types)
        self.ops = list(written.ops)
        # A new argument has no object until its block is read, and holds its place with None.
        self.values: list[Any] = list(written.values)
        # The type of each new argument. Its block and place are known once the block is read.
        self.arguments: dict[int, Attribute] = {}
        self.blocks = list(written.blocks)
        # What is left, in the order of the answer.
        self.kept_blocks: list[Block] = []
        self.kept_ops: list[Operation] = []
        self.kept_values: list[SSAValue] = []
        self.types += [_type_of(width) for width in self.several()]
        self.ops += [self.new_op() for _ in range(self.next())]
        for _ in range(self.next()):
            self.new_value()

    def new_op(self) -> Operation:
        number, rest = self.next(), self.next()
        attributes, properties = self.carried(number)
        if rest:
            like = self.alike[rest - 1]
            attributes = like.attributes | attributes
            properties = like.properties | properties
        result_types: list[Any] = [self.types[kind] for kind in self.several()]
        made = CLASS_OF[number]
        if made is arith.ConstantOp:
            width = result_types[0].width.data
            return arith.ConstantOp.from_int_and_width(properties["value"], width)
        _type_number(properties, result_types)
        # What a class always carries (that a poison is one, the flags of a cut that has
        # none) xDSL gives an operation as it is made.
        return made.create(result_types=result_types, properties=properties, attributes=attributes)

    def new_value(self) -> None:
        if self.next() == 0:
            op = self.ops[self.next()]
            self.values.append(op.results[self.next()])
        else:
            self.arguments[len(self.values)] = self.types[self.next()]
            self.values.append(None)

    def put_region(self, region: Region) -> None:
        """Have `region` hold the blocks that come next: how many, and each."""
        blocks = []
        for _ in range(self.next()):
            block = self.blocks[self.next()]
            self.put_block(block)
            blocks.append(block)
        _hold(region, blocks)
        self.kept_blocks += blocks

    def put_block(self, block: Block) -> None:
        """Give `block` the arguments and the operations that come next."""
        own: list[BlockArgument] = []
        for index, number in enumerate(self.several()):
            argument = self.values[number]
            if argument is None:
                argument = BlockArgument(self.arguments[number], block, index)
                self.values[number] = argument
            else:
                argument.index = index
            own.append(argument)
        block._args = tuple(own)
        self.kept_values += own
        held = [self.ops[number] for number in self.several()]
        _fill(block, held)
        self.kept_ops += held
        for op in held:
            self.kept_values += op.results

    def put_reads(self) -> None:
        """Give each operation left what it reads, and where branches are left where it leads."""
        answer, at, values = self.numbers, self.at, self.values
        for op in self.kept_ops:
            stop = at + 1 + answer[at]
            _read(op, tuple([values[number] for number in answer[at + 1 : stop]]))
            at = stop
            if self.nested:
                assert not op._successors, op.name
                continue
            stop = at + 1 + answer[at]
            if op._successors or stop > at + 1:
                _lead(op, tuple([self.blocks[number] for number in answer[at + 1 : stop]]))
            at = stop
        self.at = _link_readers(answer, at, self.kept_values, self.ops)

    def finish(self, written: Written) -> None:
        """Let go of what was written and is gone, once all of the answer is read."""
        assert self.at == len(self.numbers), (self.at, len(self.numbers))
        _let_go(written, set(self.kept_ops), set(self.kept_values), self.kept_blocks)


def put(region: Region, written: Written, answer: list[int]) -> bool:
    """Give `region` the shape `answer` describes. True when the function came to rest.

    Only an answer that describes the function may be put: the caller reads its first
    number. What xDSL would have left of an operation, an argument or a block that is
    gone is left of it here: no place in a block, and nobody reading or read.
    """
    assert answer[0] == 1
    shape = _Shape(written, answer, nested=False)
    shape.put_region(region)
    shape.put_reads()
    shape.at = _link_branches(answer, shape.at, shape.kept_blocks, shape.ops)
    shape.finish(written)
    # The lowest bit: a step that looked at more says so in the bits above it.
    return bool(answer[1] & 1)


def put_nested(region: Region, written: Written, answer: list[int]) -> None:
    """Give `region` the shape `answer` describes, region by region.

    Only an answer of that layout may be put: the caller reads its first number. What
    is gone is left as `put` leaves it.
    """
    assert answer[0] == 2
    shape = _Shape(written, answer, nested=True)
    shape.blocks += [Block() for _ in range(shape.next())]
    for index in range(shape.next()):
        holder = shape.next()
        # The function's own region comes first, and no operation holds it.
        assert (holder == -1) == (index == 0), (holder, index)
        inner = region
        if index:
            inner = Region()
            shape.ops[holder].add_region(inner)
        shape.put_region(inner)
    # Nothing that is left leads to a block.
    for block in shape.kept_blocks:
        block.first_use = None
    shape.put_reads()
    shape.finish(written)


def _let_go(
    written: Written,
    alive_ops: set[Operation],
    alive_values: set[SSAValue],
    kept_blocks: Sequence[Block],
) -> None:
    """Leave of what was written and is gone what xDSL would have left of it."""
    for op in written.ops:
        if op in alive_ops:
            continue
        op.parent = None
        op._prev_op = None
        op._next_op = None
        for use in (*op._operand_uses, *op._successor_uses):
            use._prev_use = None
            use._next_use = None
        op._operand_uses = ()
        op._successor_uses = ()
        op._successors = ()
    for value in written.values:
        if value not in alive_values:
            value.first_use = None
    left = set(kept_blocks)
    for block in written.blocks:
        if block not in left:
            block.parent = None
            block._prev_block = None
            block._next_block = None
            block._first_op = None
            block._last_op = None
            block.first_use = None


# -- a function made anew ----------------------------------------------------------------


def _type_number(properties: dict[str, Any], result_types: Sequence[Any]) -> None:
    """Give a constant's number, if it is one that has these, the type of its result."""
    whole = properties.get("value")
    if whole is not None:
        width = result_types[0].width.data
        assert width % 8 == 0, width
        properties["value"] = _number(whole, width // 8)


def bare(
    made: type[Operation],
    result_types: Sequence[Attribute],
    properties: Mapping[str, Attribute],
    attributes: Mapping[str, Attribute],
) -> Operation:
    """What `made.create` gives for these: an operation that reads nothing and leads nowhere.

    `create` goes through xDSL's `__init__`, which links in the operands and successors
    there are none of and reads the class's definition for what it gives by default,
    at three times the cost of setting the fields it leaves. That is only the same
    for a class that is given nothing by default, as every class `build` makes is.
    """
    op = made.__new__(made)
    op._operands = _NOTHING_READ
    op._operand_uses = ()
    op.results = SSAValues([OpResult(kind, op, index) for index, kind in enumerate(result_types)])
    op.properties = dict(properties)
    op.attributes = dict(attributes)
    op.location = UNKNOWN_LOC
    op._successors = ()
    op._successor_uses = ()
    op.regions = ()
    return op


class _Function(_Numbers):
    """A function being made from the numbers `write` gave with the names of the spaces."""

    __slots__ = ("blocks", "ops", "types", "values", "wiring")

    def __init__(self, numbers: Sequence[int], spaces: Sequence[str]) -> None:
        super().__init__(numbers, 1, spaces)
        assert numbers[0] == VERSION
        self.types: list[Any] = [_type_of(width) for width in self.several()]
        # No class known only by its facts is written whole, so none has to be made.
        assert self.next() == 0
        self.blocks = [Block() for _ in range(self.next())]
        self.ops: list[Operation] = []
        self.values: list[SSAValue] = []
        # What each operation reads and where it leads, as numbers, until all are made.
        self.wiring: list[tuple[Sequence[int], Sequence[int]]] = []

    def make_block(self, block: Block) -> None:
        """Give `block` new arguments and operations, as the next numbers say."""
        kinds = enumerate(self.several())
        own = tuple([BlockArgument(self.types[kind], block, index) for index, kind in kinds])
        block._args = own
        self.values += own
        held = [self.made_op() for _ in range(self.next())]
        _fill(block, held)
        self.ops += held

    def made_op(self) -> Operation:
        number, rest = self.next(), self.next()
        assert rest == 0
        attributes, properties = self.carried(number)
        reads = self.several()
        result_types = [self.types[kind] for kind in self.several()]
        self.wiring.append((reads, self.several()))
        _type_number(properties, result_types)
        op = bare(CLASS_OF[number], result_types, properties, attributes)
        self.values += op.results
        return op

    def wire(self) -> None:
        """Have every operation read and lead where the numbers say, once all are made."""
        values, blocks = self.values, self.blocks
        for op, (read, led) in zip(self.ops, self.wiring, strict=True):
            if read:
                _read(op, tuple([values[number] for number in read]))
            if led:
                _lead(op, tuple([blocks[number] for number in led]))
        at = _link_readers(self.numbers, self.at, values, self.ops)
        at = _link_branches(self.numbers, at, blocks, self.ops)
        assert at == len(self.numbers), (at, len(self.numbers))


def build(region: Region, numbers: Sequence[int], spaces: Sequence[str]) -> None:
    """Make the function `numbers` describe, and have `region` hold it in place of its own.

    `numbers` are a function as `write` gives one with `spaces`. Nothing of what the
    region held is read or changed: its blocks only leave it.
    """
    function = _Function(numbers, spaces)
    for block in function.blocks:
        function.make_block(block)
    function.wire()
    for old in tuple(region.blocks):
        old.parent = None
        old._prev_block = None
        old._next_block = None
    _hold(region, function.blocks)


def lay_out(module: ModuleOp, context: FunctionContext) -> None:
    """Make the xDSL objects of a function the compiled twins still hold.

    It is then held no more. A module nothing is held of is not looked at: it need not
    be one function, as a front end for another kind of program makes its own.
    """
    held, context.held = context.held, None
    if held is not None:
        spaces = [space.name for space in context.analysis.language.spaces]
        build(body_of(module), held.numbers(), spaces)


def laid_out(module: ModuleOp, context: FunctionContext) -> Region:
    """The body of the one function a module holds, as xDSL objects."""
    lay_out(module, context)
    return body_of(module)
