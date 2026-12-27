"""The objects of a function, made or set right from numbers in the layout of `flat.py`.

`put` and `put_nested` give a function the shape an answer of a compiled twin describes,
and `build` makes a function anew from the numbers of one. All three set the fields of
xDSL's objects themselves, and leave them as xDSL's own methods would have.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from typing import Any

from xdsl.dialects import arith, cf, scf
from xdsl.dialects.builtin import (
    UNKNOWN_LOC,
    ArrayAttr,
    DenseArrayBase,
    IndexType,
    IntAttr,
    IntegerType,
    ModuleOp,
    StringAttr,
    i1,
    i32,
    i64,
)
from xdsl.ir import Attribute, Block, BlockArgument, Operation, OpResult, Region, SSAValue
from xdsl.ir.core import SSAValues, _Operand, _Successor

from ouroboros.dialects.pcode import AT, COMPUTE, ConstOp, VarnodeAttr, _number, int_type
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.pcode.flat import (
    _CLASS_OF,
    _FRAME,
    _INDEX,
    _SEGMENTS,
    _TEXTS,
    _WORD,
    ARITH_CONSTANT,
    CONST,
    INDEX_SWITCH,
    MADE,
    VERSION,
    Written,
    words_of,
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


def _whole(words: Sequence[int]) -> int:
    """The number written in `words`, 64 bits each, the lowest first."""
    whole = 0
    for place, word in enumerate(words):
        whole |= (word & _WORD) << 64 * place
    return whole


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
    if type(op) is cf.ConditionalBranchOp:
        # It says how many values it hands each way, as `Edge.assign` has it say.
        op.properties[_SEGMENTS] = _segments(len(blocks[0]._args), len(blocks[1]._args))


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


class _Shape:
    """A function being given the shape an answer describes: how far the answer is read, and
    the objects its numbers stand for, the ones written first and the new ones after them.

    An answer region by region (`nested`) says of a new operation how many results it has,
    and of a new value which of them it is; in the other each new operation has one.
    """

    __slots__ = (
        "answer",
        "arguments",
        "at",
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
        self.answer = answer
        self.nested = nested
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
        # The first two numbers say what the answer is and what the step answered.
        self.at = 2
        self.types += [_type_of(width) for width in self.several()]
        self.ops += [self.new_op() for _ in range(self.next())]
        for _ in range(self.next()):
            self.new_value()

    def next(self) -> int:
        """The next number."""
        number = self.answer[self.at]
        self.at += 1
        return number

    def several(self) -> Sequence[int]:
        """The numbers of a list, which begins with how many they are."""
        start = self.at + 1
        self.at = start + self.answer[self.at]
        return self.answer[start : self.at]

    def new_op(self) -> Operation:
        kind = self.next()
        numbers = self.several() if self.nested else (self.next(),)
        result_types = [self.types[number] for number in numbers]
        if kind in (CONST, ARITH_CONSTANT):
            (made,) = result_types
            assert isinstance(made, IntegerType)
            width = made.width.data
            start = self.at
            self.at += words_of(width)
            whole = _whole(self.answer[start : self.at])
            if kind == ARITH_CONSTANT:
                return arith.ConstantOp.from_int_and_width(whole, width)
            value = {"value": _number(whole, width // 8)}
            return ConstOp.create(properties=value, result_types=result_types)
        if kind == INDEX_SWITCH:
            cases = {"cases": DenseArrayBase.from_list(i64, self.several())}
            return scf.IndexSwitchOp.create(properties=cases, result_types=result_types)
        # What a class always carries (that a poison is one, the flags of a cut that has
        # none) xDSL gives an operation as it is made.
        return (COMPUTE.get(kind) or MADE[kind]).create(result_types=result_types)

    def new_value(self) -> None:
        if self.next() == 0:
            op = self.ops[self.next()]
            self.values.append(op.results[self.next() if self.nested else 0])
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
        answer, at, values = self.answer, self.at, self.values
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
        assert self.at == len(self.answer), (self.at, len(self.answer))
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


class _Record:
    """The numbers of one record, read in their order."""

    __slots__ = ("next", "rest", "spaces")

    def __init__(self, record: Sequence[int], spaces: Sequence[str]) -> None:
        self.rest = iter(record)
        self.next = self.rest.__next__
        self.spaces = spaces

    def number(self) -> IntAttr:
        return IntAttr(self.next())

    def address(self) -> IntAttr:
        return _noted(self.next() & _WORD)

    def addresses(self) -> ArrayAttr[IntAttr]:
        return ArrayAttr([self.address() for _ in range(self.next())])

    def place(self) -> VarnodeAttr:
        space, offset, size = self.next(), self.next(), self.next()
        if space == _FRAME:
            return VarnodeAttr.of(STACK, offset, size)
        return VarnodeAttr.of(self.spaces[space], offset & _WORD, size)

    def places(self) -> ArrayAttr[VarnodeAttr]:
        return ArrayAttr([self.place() for _ in range(self.next())])

    def text(self) -> StringAttr:
        return StringAttr(_TEXTS[self.next()])

    def target(self) -> dict[str, Attribute]:
        """Where a call goes, if that is known."""
        known, target = self.next(), self.address()
        return {"target": target} if known else {}


# What each form of record says an operation carries, by the number of the form.
_FORMS: tuple[Callable[[_Record], dict[str, Attribute]], ...] = (
    lambda record: {},
    lambda record: {"varnode": record.place()},
    lambda record: {"target": record.address()},
    lambda record: {**record.target(), "inputs": record.places(), "outputs": record.places()},
    lambda record: {"userop": record.text()},
    lambda record: {"targets": record.addresses()},
    lambda record: {"callee": record.text()},
    lambda record: {"offset": record.number(), "size": record.number()},
    lambda record: {**record.target(), "outputs": record.places()},
)
_Carried = tuple[Mapping[str, Attribute], Mapping[str, Attribute]]


def _carried(numbers: Sequence[int], spaces: Sequence[str]) -> _Carried:
    """The attributes and the properties a record stands for, as `flat._record` wrote it."""
    record = _Record(numbers, spaces)
    noted, at = record.next(), record.address()
    properties = _FORMS[record.next()](record)
    assert next(record.rest, None) is None, numbers
    return {AT: at} if noted else {}, properties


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


class _Function:
    """A function being made from the numbers `write` gave with the names of the spaces."""

    __slots__ = ("at", "blocks", "carried", "numbers", "ops", "types", "values", "wiring")

    def __init__(self, numbers: Sequence[int], spaces: Sequence[str]) -> None:
        self.numbers = numbers
        assert numbers[0] == VERSION
        at = 2 + numbers[1]
        self.types: list[Any] = [_type_of(width) for width in numbers[2:at]]
        # No class known only by its facts is written with records, so none has to be made.
        assert numbers[at] == 0, numbers[at]
        # What an operation carries, by the number of its record; the first is nothing.
        self.carried: list[_Carried] = [({}, {})]
        count = numbers[at + 1]
        at += 2
        for _ in range(count):
            stop = at + 1 + numbers[at]
            self.carried.append(_carried(numbers[at + 1 : stop], spaces))
            at = stop
        self.blocks = [Block() for _ in range(numbers[at])]
        self.at = at + 1
        self.ops: list[Operation] = []
        self.values: list[SSAValue] = []
        # What each operation reads and where it leads, as numbers, until all are made.
        self.wiring: list[tuple[Sequence[int], Sequence[int]]] = []

    def make_block(self, block: Block) -> None:
        """Give `block` new arguments and operations, as the next numbers say."""
        numbers, at = self.numbers, self.at
        stop = at + 1 + numbers[at]
        kinds = enumerate(numbers[at + 1 : stop])
        own = tuple([BlockArgument(self.types[kind], block, index) for index, kind in kinds])
        block._args = own
        self.values += own
        self.at = stop + 1
        held = [self.made_op() for _ in range(numbers[stop])]
        _fill(block, held)
        self.ops += held

    def made_op(self) -> Operation:
        numbers, at = self.numbers, self.at
        kind = numbers[at]
        attributes, properties = self.carried[numbers[at + 1]]
        stop = at + 3 + numbers[at + 2]
        read = numbers[at + 3 : stop]
        at = stop + 1 + numbers[stop]
        result_types = [self.types[number] for number in numbers[stop + 1 : at]]
        stop = at + 1 + numbers[at]
        self.wiring.append((read, numbers[at + 1 : stop]))
        if kind == CONST:
            width = result_types[0].width.data
            assert width % 8 == 0, width
            at, stop = stop, stop + words_of(width)
            properties = {"value": _number(_whole(numbers[at:stop]), width // 8)}
        self.at = stop
        op = bare(_CLASS_OF[kind], result_types, properties, attributes)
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
