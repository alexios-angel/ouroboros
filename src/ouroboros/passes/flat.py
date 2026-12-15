"""A function's region written out as numbers, and an answer put back onto its objects.

The compiled twin of `simplify` works on a copy of the function that holds no Python
object. `write` makes that copy and `put` gives the function the shape an answer
describes. Between the two nothing on the Python side is touched, so an answer that
says "not done" leaves the function exactly as it was and the Python runs instead.

Both are lists of whole numbers.

What is written:

    2 (the version of this layout)
    how many types, then for each its width in bits, or -1 when it is no plain integer
    how many other classes, then for each: whether it ends a block, whether it is dead
        once nothing reads it
    how many blocks, then for each block:
        how many arguments, then the type of each
        how many operations, then for each operation:
            its kind
            how many operands, then the value each reads
            how many results, then the type of each
            how many successors, then the block each is
            for a constant: its number in 64-bit words, the lowest first: two of
                them, and one more for each 64 bits its width goes beyond 128
    for each value, in the order made (a block's arguments, then the results of its
        operations): how many readers, then for each the operation and which operand
    for each block: how many branches lead to it, then for each the operation and
        which successor

A kind is the p-code number of a computation, one of the numbers below, or 1000 and
upward for the other classes in the order their facts are given.

What comes back, when the twin did the work (when it did not, it gives its reason in
words and no numbers):

    1
    1 when the function came to rest
    how many new types, then the width of each
    how many new operations, then for each: its kind, the type of its result, and for
        a constant its number in words, as a constant is written
    how many new values, then for each: 0 and the new operation that makes it, or 1
        and its type when it is a new argument of a block
    how many blocks are left, then for each: which block, how many arguments and the
        value each is, how many operations and which each is
    for each operation left, in that order: how many operands and the value of each,
        how many successors and the block of each
    for each value left, in that order (a block's arguments, then its operations'
        results): how many readers, then for each the operation and which operand
    for each block left: how many branches lead to it, then for each the operation
        and which successor

New types, operations and values are numbered on from the ones written.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from xdsl.dialects import cf
from xdsl.dialects.builtin import UNKNOWN_LOC, DenseArrayBase, IntegerType, Signedness, i32
from xdsl.ir import Attribute, Block, BlockArgument, Operation, Region, SSAValue
from xdsl.ir.core import SSAValues, _Operand, _Successor

from ouroboros.dialects.pcode import (
    COMPUTE,
    NUMBER_OF,
    BoolOp,
    Compute,
    ConstOp,
    LoadOp,
    _number,
    int_type,
)
from ouroboros.passes.simplify_regions import _FACTS, _learn

VERSION = 2
CONST, BOOL, LOAD, BRANCH, SPLIT, OTHER = 200, 201, 202, 203, 204, 1000
# The widest constant the twin holds, in bits.
WIDEST = 512
_WORD = (1 << 64) - 1
# Where a branch with two ways says how many values it hands each.
_SEGMENTS = "operandSegmentSizes"

# The classes the twin knows by name, and what it takes for granted of each: how many
# successors it hands values to, whether it ends a block, and whether it is dead once
# nothing reads it. A computation is taken for one that does nothing but compute.
_NAMED: dict[type, int] = {
    **NUMBER_OF,
    ConstOp: CONST,
    BoolOp: BOOL,
    LoadOp: LOAD,
    cf.BranchOp: BRANCH,
    cf.ConditionalBranchOp: SPLIT,
}
_COMPUTES = (0, False, True)
_GRANTED = {
    ConstOp: _COMPUTES,
    BoolOp: _COMPUTES,
    LoadOp: (0, False, False),
    cf.BranchOp: (1, True, False),
    cf.ConditionalBranchOp: (2, True, False),
}
# The Python asks whether an operation is one of these or of a class made from one.
# The twin goes by the class itself, so a class made from one of them is not written.
_KNOWN = (Compute, ConstOp, BoolOp, LoadOp, cf.BranchOp, cf.ConditionalBranchOp)
# The property the twin holds itself for a class, as a number of its own or as what a
# branch hands on, and what a class's properties are when it carries nothing more.
_HELD = {ConstOp: "value", cf.ConditionalBranchOp: _SEGMENTS}
_PLAIN = {made: ((held, None),) for made, held in _HELD.items()}
# The kind of each class met so far, and the other classes in the order of their kinds.
# A class gets its kind when it is first met, which is when what is taken for granted
# of it is checked against what its traits say.
_KIND: dict[type, int] = {}
_OTHERS: list[tuple[int, int]] = []
# The class first met under each name. The Python tells two operations apart by their
# names, and the twin by their classes, so a second class of one name is not written.
_NAMES: dict[str, type] = {}


class NotWritten(Exception):
    """The function holds something the twin has no number for."""


def _kind_of(op: Operation) -> int:
    """Give a class met for the first time its kind, or say why it has none."""
    made = type(op)
    if _NAMES.setdefault(made.name, made) is not made:
        raise NotWritten(f"two classes are named {made.name}")
    facts = _FACTS.get(made) or _learn(op)
    named = _NAMED.get(made)
    if named is not None:
        if facts != _GRANTED.get(made, _COMPUTES):
            raise NotWritten(f"{made.name} is not what the twin takes it for")
        _KIND[made] = named
        return named
    if issubclass(made, _KNOWN):
        raise NotWritten(f"{made.name} is made from a class the twin knows by name")
    hands, ends, dead = facts
    if hands or dead is None:
        raise NotWritten(f"{made.name} settles too little by its class")
    _OTHERS.append((int(ends), int(dead)))
    _KIND[made] = kind = OTHER + len(_OTHERS) - 1
    return kind


def _check_handed(branch: Operation, kind: int) -> None:
    """A branch hands each block as many values as the block takes, or is not written.

    The twin goes by what the blocks take, and the Python by what the branch says.
    """
    takes = [len(block._args) for block in branch._successors]
    if kind == SPLIT:
        said: Any = branch.properties[_SEGMENTS]
        agree = said.get_values() == (1, *takes)
    else:
        agree = len(branch._operands) == takes[0]
    if not agree:
        raise NotWritten(f"{branch.name} hands on other than its blocks take")


def _signed(word: int) -> int:
    """A 64-bit word as the signed number that has its bits."""
    return word - (1 << 64) if word >> 63 else word


def words_of(width: int) -> int:
    """How many 64-bit words a constant `width` bits wide is written in."""
    return max(2, (width + 63) // 64)


@dataclass(slots=True)
class Written:
    """A region as numbers, with the objects the numbers stand for."""

    numbers: list[int]
    blocks: list[Block]
    ops: list[Operation]
    values: list[SSAValue]
    types: list[Attribute]


def write(region: Region) -> Written:
    """Write `region` out. Raises `NotWritten` when the twin cannot take it."""
    blocks = list(region.blocks)
    block_id = {block: index for index, block in enumerate(blocks)}
    ops: list[Operation] = []
    values: list[SSAValue] = []
    op_id: dict[Operation, int] = {}
    value_id: dict[SSAValue, int] = {}
    # How many operations each block holds.
    sizes: list[int] = []
    for block in blocks:
        for argument in block._args:
            value_id[argument] = len(values)
            values.append(argument)
        began = len(ops)
        op = block._first_op
        while op is not None:
            op_id[op] = len(ops)
            ops.append(op)
            for result in op.results:
                value_id[result] = len(values)
                values.append(result)
            op = op._next_op
        sizes.append(len(ops) - began)

    types: list[Attribute] = []
    widths: list[int] = []
    by_object: dict[int, int] = {}
    by_value: dict[Attribute, int] = {}

    def type_id(kind: Attribute) -> int:
        found = by_value.get(kind)
        if found is None:
            found = by_value[kind] = len(types)
            types.append(kind)
            plain = isinstance(kind, IntegerType) and kind.signedness.data == Signedness.SIGNLESS
            widths.append(kind.width.data if plain else -1)
        by_object[id(kind)] = found
        return found

    body: list[int] = [len(blocks)]
    add, extend = body.append, body.extend
    kinds = _KIND
    try:
        for block, size in zip(blocks, sizes, strict=True):
            arguments = block._args
            add(len(arguments))
            for argument in arguments:
                if argument.location is not UNKNOWN_LOC:
                    raise NotWritten("an argument has a place in a source")
                kind = argument._type
                found = by_object.get(id(kind))
                add(type_id(kind) if found is None else found)
            add(size)
            op = block._first_op
            while op is not None:
                if op.regions:
                    raise NotWritten(f"{op.name} holds a region of its own")
                number = kinds.get(type(op))
                if number is None:
                    number = _kind_of(op)
                add(number)
                operands = op._operands
                add(len(operands))
                extend([value_id[value] for value in operands])
                results = op.results
                add(len(results))
                for result in results:
                    kind = result._type
                    found = by_object.get(id(kind))
                    add(type_id(kind) if found is None else found)
                successors = op._successors
                add(len(successors))
                if successors:
                    extend([block_id[successor] for successor in successors])
                    if number in (BRANCH, SPLIT):
                        _check_handed(op, number)
                if op.location is not UNKNOWN_LOC:
                    raise NotWritten(f"{op.name} has a place in a source")
                if number == CONST:
                    width = widths[by_object[id(results[0]._type)]]
                    if not 0 < width <= WIDEST:
                        raise NotWritten(f"a constant {width} bits wide")
                    held: Any = op.properties["value"]
                    kind = results[0]._type
                    if held.type is not kind and held.type != kind:
                        # The Python tells constants apart by the type the number has,
                        # and the twin by the type of the result.
                        raise NotWritten("a constant of another type than its result")
                    whole = held.value.data & ((1 << (8 * ((width + 7) // 8))) - 1)
                    add(_signed(whole & _WORD))
                    add(_signed(whole >> 64 & _WORD))
                    if width > 128:
                        for shift in range(128, 64 * words_of(width), 64):
                            add(_signed(whole >> shift & _WORD))
                op = op._next_op
        for value in values:
            if value._name:
                raise NotWritten("a value has a name of its own")
            at = len(body)
            add(0)
            use = value.first_use
            while use is not None:
                add(op_id[use._operation])
                add(use._index)
                use = use._next_use
            body[at] = (len(body) - at - 1) // 2
        for block in blocks:
            at = len(body)
            add(0)
            branch = block.first_use
            while branch is not None:
                add(op_id[branch._operation])
                add(branch._index)
                branch = branch._next_use
            body[at] = (len(body) - at - 1) // 2
    except KeyError as missing:
        raise NotWritten("something outside the region is read or reads it") from missing

    head = [VERSION, len(widths), *widths, len(_OTHERS)]
    for ends, dead in _OTHERS:
        head += (ends, dead)
    return Written(head + body, blocks, ops, values, types)


def extras_of(written: Written) -> Callable[[int], int]:
    """A number for all an operation carries that is not written, for the twin to ask by.

    Two operations of one class get one number exactly when their attributes and their
    properties are equal and in the same order, which is what
    `simplify_regions._signature` asks, but for the property the twin holds itself. Zero
    is for an operation that carries nothing more, as every one the twin makes does.
    """
    numbers: dict[Any, int] = {}
    ops = written.ops

    def extras(index: int) -> int:
        op = ops[index]
        made = type(op)
        held = _HELD.get(made)
        properties = tuple(
            [(name, None if name == held else value) for name, value in op.properties.items()]
        )
        if not op.attributes and properties == _PLAIN.get(made, ()):
            return 0
        try:
            carried = (made, tuple(op.attributes.items()), properties)
            return numbers.setdefault(carried, len(numbers) + 1)
        except TypeError:
            # What cannot be looked up cannot be numbered, and the twin stops at -1.
            return -1

    return extras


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


def put(region: Region, written: Written, answer: list[int]) -> bool:
    """Give `region` the shape `answer` describes. True when the function came to rest.

    Only an answer that describes the function may be put: the caller reads its first
    number. What xDSL would have left of an operation, an argument or a block that is
    gone is left of it here: no place in a block, and nobody reading or read.
    """
    assert answer[0] == 1
    rested = bool(answer[1])
    at = 2
    types = list(written.types)
    count = answer[at]
    at += 1
    for width in answer[at : at + count]:
        assert width % 8 == 0, width
        types.append(int_type(width // 8))
    at += count

    ops = list(written.ops)
    count = answer[at]
    at += 1
    for _ in range(count):
        kind, kind_of_result = answer[at], types[answer[at + 1]]
        at += 2
        if kind == CONST:
            assert isinstance(kind_of_result, IntegerType)
            width = kind_of_result.width.data
            whole = 0
            for shift in range(0, 64 * words_of(width), 64):
                whole |= (answer[at] & _WORD) << shift
                at += 1
            ops.append(
                ConstOp.create(
                    properties={"value": _number(whole, width // 8)},
                    result_types=(kind_of_result,),
                )
            )
        else:
            ops.append(COMPUTE[kind].create(result_types=(kind_of_result,)))

    # A new argument has no object until its block is read, and holds its place with None.
    values: list[Any] = list(written.values)
    # The type of each new argument. Its block and place are known once the block is read.
    arguments: dict[int, Attribute] = {}
    count = answer[at]
    at += 1
    for _ in range(count):
        if answer[at] == 0:
            values.append(ops[answer[at + 1]].results[0])
        else:
            arguments[len(values)] = types[answer[at + 1]]
            values.append(None)
        at += 2

    # The blocks that are left, their arguments and their operations in order.
    kept_blocks: list[Block] = []
    kept_ops: list[Operation] = []
    kept_values: list[SSAValue] = []
    alive_ops: set[Operation] = set()
    alive_values: set[SSAValue] = set()
    count = answer[at]
    at += 1
    before_block: Block | None = None
    for _ in range(count):
        block = written.blocks[answer[at]]
        size = answer[at + 1]
        at += 2
        own: list[BlockArgument] = []
        for index, number in enumerate(answer[at : at + size]):
            argument: Any = values[number]
            if argument is None:
                argument = values[number] = BlockArgument(arguments[number], block, index)
            else:
                argument.index = index
            own.append(argument)
        at += size
        block._args = tuple(own)
        kept_values += own
        size = answer[at]
        at += 1
        before: Operation | None = None
        for number in answer[at : at + size]:
            op = ops[number]
            op.parent = block
            op._prev_op = before
            if before is None:
                block._first_op = op
            else:
                before._next_op = op
            before = op
            kept_ops.append(op)
            kept_values += op.results
        at += size
        if before is None:
            block._first_op = None
        else:
            before._next_op = None
        block._last_op = before
        block._prev_block = before_block
        if before_block is None:
            region._first_block = block
        else:
            before_block._next_block = block
        before_block = block
        kept_blocks.append(block)
    if before_block is not None:
        before_block._next_block = None
    region._last_block = before_block
    alive_ops.update(kept_ops)
    alive_values.update(kept_values)

    for op in kept_ops:
        size = answer[at]
        at += 1
        read = tuple([values[number] for number in answer[at : at + size]])
        at += size
        if read != op._operands:
            op._operands = SSAValues(read)
        uses = op._operand_uses
        if len(uses) != size:
            op._operand_uses = uses[:size] + tuple(
                _Operand(op, index) for index in range(len(uses), size)
            )
        size = answer[at]
        at += 1
        if size or op._successors:
            led = tuple([written.blocks[number] for number in answer[at : at + size]])
            op._successors = led
            branches = op._successor_uses
            if len(branches) != size:
                op._successor_uses = branches[:size] + tuple(
                    _Successor(op, index) for index in range(len(branches), size)
                )
            if size == 2 and type(op) is cf.ConditionalBranchOp:
                # It says how many values it hands each way, as `Edge.assign` has it say.
                sizes = (1, len(led[0]._args), len(led[1]._args))
                said: Any = op.properties[_SEGMENTS]
                if said.get_values() != sizes:
                    op.properties[_SEGMENTS] = DenseArrayBase.from_list(i32, sizes)
        at += size

    for value in kept_values:
        size = answer[at]
        at += 1
        stop = at + 2 * size
        value.first_use = _linked(
            [ops[answer[i]]._operand_uses[answer[i + 1]] for i in range(at, stop, 2)]
        )
        at = stop
    for block in kept_blocks:
        size = answer[at]
        at += 1
        stop = at + 2 * size
        block.first_use = _linked(
            [ops[answer[i]]._successor_uses[answer[i + 1]] for i in range(at, stop, 2)]
        )
        at = stop
    assert at == len(answer), (at, len(answer))

    for op in written.ops:
        if op not in alive_ops:
            op.parent = op._prev_op = op._next_op = None
            for use in op._operand_uses:
                use._prev_use = use._next_use = None
            for branch in op._successor_uses:
                branch._prev_use = branch._next_use = None
            op._operand_uses = op._successor_uses = op._successors = ()
    for value in written.values:
        if value not in alive_values:
            value.first_use = None
    left = set(kept_blocks)
    for block in written.blocks:
        if block not in left:
            block.parent = block._prev_block = block._next_block = None
            block._first_op = block._last_op = None
            block.first_use = None
    return rested
