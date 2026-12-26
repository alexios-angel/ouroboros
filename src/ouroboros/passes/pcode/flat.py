"""A function's region written out as numbers, and an answer put back onto its objects.

The compiled twins of the decompiler's passes work on a copy of the function that holds
no Python object. `write` makes that copy and `put` gives the function the shape an
answer describes. Between the two nothing on the Python side is touched, so an answer
that says "not done" leaves the function exactly as it was and the Python runs instead.

Both are lists of whole numbers.

What is written:

    4 (the version of this layout)
    how many types, then for each its width in bits, or -1 when it is no plain integer
    how many other classes, then for each: whether it ends a block, whether it is dead
        once nothing reads it
    -1 when what the operations carry is not written, and the twin asks for it; or how
        many records of what they carry are written, then each record (below)
    how many blocks, then for each block:
        how many arguments, then the type of each
        how many operations, then for each operation:
            its kind
            where records are written: the record it carries, the first being 1, or 0
                when it carries nothing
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

A record is what an operation carries besides what it reads, makes and leads to: its
attributes and its properties, but for the two the twin holds itself (a constant's
number, and how many values a branch hands each way). Operations that carry the same
share one record:

    how many numbers the record takes after this one
    1 and the address of the instruction the operation came from (`at`), or 0 and 0
    what else it carries:
        0  nothing
        1  a place (`varnode`): its space, by its place among the language's spaces,
           its offset and its size. A slot of the stack frame is in no space of the
           language: it has -1 for its space, and its offset is counted from the stack
           pointer on entry and may be below zero
        2  where a call goes (`target`)
        3  a call in SSA form: 1 and where it goes, or 0 and 0; then the registers its
           operands arrive in and those its results come back in (`inputs`, `outputs`),
           each as how many places and the places
        4  what a processor does that p-code has no operation for (`userop`): the
           number `text_number` gives its name
        5  where a computed jump leads (`targets`): how many addresses, and each
        6  the function a call by name goes to (`callee`): the number `text_number`
           gives its name
        7  an object in the stack frame (`offset`, `size`): where it starts, counted
           from the stack pointer on entry, and how many bytes it is
        8  a call cut down to the arguments its callee takes: 1 and where it goes, or
           0 and 0; then the registers its results come back in (`outputs`), as how
           many places and the places

With the records written, the numbers are all of the function, and `build` makes it anew
from them. A twin that works on a function no Python object was made for answers in this
same layout.

What comes back, when the twin did the work (when it did not, it gives its reason in
words and no numbers):

    1
    what the step answered: for `simplify`, 1 when the function came to rest; where
        it also looked at what is left for the folds of `known_bits.settle`, the
        bit of each fold that would find nothing is added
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

A twin that raises a function to structured control flow answers region by region, and
`put_nested` gives the function that shape:

    2
    what the step answered
    how many new types, then the width of each, or -2 for the type `index`
    how many new operations, then for each: its kind, how many results it has and the
        type of each; then for a constant its number in words, as a constant is
        written, and for an `scf.index_switch` how many cases it has and the number
        of each
    how many new values, then for each: 0, the new operation that makes it and which
        of its results it is; or 1 and its type when it is a new argument of a block
    how many new blocks
    how many regions are left, the function's own first and then those its operations
        hold, in the order a walk meets them. For each region: the operation that
        holds it, or -1 for the function's own; how many blocks it has; and for each
        block: which block, how many arguments and the value each is, how many
        operations and which each is
    for each operation left, in that order: how many operands and the value of each
    for each value left, in that order (a block's arguments, then its operations'
        results): how many readers, then for each the operation and which operand

New blocks are numbered on from the ones written, as new types, operations and values
are. No operation that is left leads to a block.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from xdsl.dialects import arith, cf, func, scf, ub
from xdsl.dialects.builtin import (
    UNKNOWN_LOC,
    ArrayAttr,
    DenseArrayBase,
    IndexType,
    IntAttr,
    IntegerType,
    ModuleOp,
    Signedness,
    StringAttr,
    i1,
    i32,
    i64,
)
from xdsl.ir import Attribute, Block, BlockArgument, Operation, OpResult, Region, SSAValue
from xdsl.ir.core import SSAValues, _Operand, _Successor

from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    AT,
    COMPUTE,
    NUMBER_OF,
    BoolOp,
    BranchIndOp,
    BranchOp,
    CallIndOp,
    CallOp,
    CallOtherOp,
    CBranchOp,
    Compute,
    ConstOp,
    InputOp,
    LoadOp,
    ReadOp,
    ReturnOp,
    StoreOp,
    UndefOp,
    VarnodeAttr,
    WriteOp,
    _number,
    int_type,
)
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.context import FunctionContext, body_of
from ouroboros.passes.graph.simplify_regions import _FACTS, _learn
from ouroboros.passes.pcode.ssa import STACK

VERSION = 4
CONST, BOOL, LOAD, BRANCH, SPLIT = 200, 201, 202, 203, 204
READ, WRITE, INPUT, UNDEF, STORE = 205, 206, 207, 208, 209
CALL, CALLIND, CALLOTHER = 210, 211, 212
# The branches of a function as decoded, before the `cf` dialect's take their place.
JUMP, CJUMP, JUMPIND, RETURN = 213, 214, 215, 216
# What `heritage` makes of a function in SSA form: a call by name, and an object in the
# stack frame.
HIGH_CALL, HIGH_VAR = 217, 218
# What only a twin makes, and only an answer names: the branch that the raising to
# structured control flow makes for itself, and the operations it leaves.
SWITCH, IF, WHILE, INDEX_SWITCH, YIELD, CONDITION = 219, 220, 221, 222, 223, 224
ARITH_CONSTANT, TRUNCI, XORI, POISON, INDEX_CAST, FUNC_RETURN = 225, 226, 227, 228, 229, 230
OTHER = 1000
# What a new type is written with for its width when it is the type `index`.
_INDEX = -2
# The widest constant the twin holds, in bits.
WIDEST = 512
_WORD = (1 << 64) - 1
# The numbers one signed 64-bit word holds.
_SIGNED_WORDS = range(-(1 << 63), 1 << 63)
# What a slot of the stack frame is written with for its space.
_FRAME = -1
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
    ReadOp: READ,
    WriteOp: WRITE,
    InputOp: INPUT,
    UndefOp: UNDEF,
    StoreOp: STORE,
    CallOp: CALL,
    CallIndOp: CALLIND,
    CallOtherOp: CALLOTHER,
    BranchOp: JUMP,
    CBranchOp: CJUMP,
    BranchIndOp: JUMPIND,
    ReturnOp: RETURN,
    high.CallOp: HIGH_CALL,
    high.VarOp: HIGH_VAR,
}
# The class of each kind, for `build`.
_CLASS_OF: dict[int, Any] = {number: made for made, number in _NAMED.items()}
# The class of each kind that only a twin makes.
MADE: dict[int, Any] = {
    SWITCH: cf.SwitchOp,
    IF: scf.IfOp,
    WHILE: scf.WhileOp,
    INDEX_SWITCH: scf.IndexSwitchOp,
    YIELD: scf.YieldOp,
    CONDITION: scf.ConditionOp,
    ARITH_CONSTANT: arith.ConstantOp,
    TRUNCI: arith.TruncIOp,
    XORI: arith.XOrIOp,
    POISON: ub.PoisonOp,
    INDEX_CAST: IndexCastUIOp,
    FUNC_RETURN: func.ReturnOp,
}
_COMPUTES = (0, False, True)
_ACTS = (0, False, False)
_ENDS = (0, True, False)
_GRANTED: dict[type, tuple[int, bool, bool]] = {
    **dict.fromkeys((ConstOp, BoolOp, InputOp, UndefOp, high.VarOp), _COMPUTES),
    **dict.fromkeys(
        (LoadOp, ReadOp, WriteOp, StoreOp, CallOp, CallIndOp, CallOtherOp, high.CallOp), _ACTS
    ),
    **dict.fromkeys((BranchOp, CBranchOp, BranchIndOp, ReturnOp), _ENDS),
    cf.BranchOp: (1, True, False),
    cf.ConditionalBranchOp: (2, True, False),
}
# The Python asks whether an operation is one of these or of a class made from one.
# The twin goes by the class itself, so a class made from one of them is not written.
_KNOWN = (Compute, *_GRANTED)
# The property the twin holds itself for a class, as a number of its own or as what a
# branch hands on, and what a class's properties are when it carries nothing more.
_HELD = {ConstOp: "value", cf.ConditionalBranchOp: _SEGMENTS}
_PLAIN = {made: ((held, None),) for made, held in _HELD.items()}
# The names of the properties an operation of a kind has when it carries nothing more.
_HELD_NAMES = {_NAMED[made]: (held,) for made, held in _HELD.items()}
# The kinds whose every operation carries something more.
_CARRIES = frozenset({READ, WRITE, INPUT, CALL, CALLOTHER, JUMPIND, HIGH_CALL, HIGH_VAR})
# The names of what processors do besides p-code, each written as its place here. They
# are few: what a language declares, and the system calls programs make.
_TEXTS: list[str] = []
_TEXT_NUMBERS: dict[str, int] = {}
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
    kind = OTHER + len(_OTHERS) - 1
    _KIND[made] = kind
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


def _address(number: int) -> int:
    """An address or an offset, as one signed 64-bit word."""
    if not 0 <= number <= _WORD:
        raise NotWritten("an address that 64 bits do not hold")
    return _signed(number)


def text_number(text: str) -> int:
    """The number `text` is written as, in this process."""
    found = _TEXT_NUMBERS.get(text)
    if found is None:
        found = len(_TEXTS)
        _TEXT_NUMBERS[text] = found
        _TEXTS.append(text)
    return found


def _place(held: Any, space_of: Mapping[str, int]) -> tuple[int, int, int]:
    """A varnode as the numbers of its space, its offset and its size."""
    if type(held) is not VarnodeAttr:
        raise NotWritten("a place that is no varnode")
    space, offset, size = held.key
    found = space_of.get(space)
    if found is None or not 0 <= size < 1 << 31:
        raise NotWritten(f"a place of {size} bytes in {space} has no number")
    if found == _FRAME:
        if offset not in _SIGNED_WORDS:
            raise NotWritten("a slot of the stack frame that 64 bits do not count to")
        return found, offset, size
    return found, _address(offset), size


def _places(held: Any, space_of: Mapping[str, int]) -> list[int]:
    """The registers of a call: how many, and each as a place."""
    if type(held) is not ArrayAttr:
        raise NotWritten("the registers of a call are no list")
    out = [len(held.data)]
    for place in held.data:
        out += _place(place, space_of)
    return out


# The names of what a call of a known address carries: as decoded, in SSA form, and
# once it is cut down to the arguments its callee takes.
_CALL_NAMES = (("target",), ("target", "outputs"), ("target", "inputs", "outputs"))


def _record(op: Operation, kind: int, space_of: Mapping[str, int]) -> tuple[int, ...]:
    """What `op` carries, as its record without the count that goes before it.

    Only the attributes and properties the dialect's own code gives an operation have
    numbers, and only in the order it gives them, which is part of what the Python
    compares when it asks whether two operations carry the same.
    """
    noted = (0, 0)
    attributes = op.attributes
    if attributes:
        at = attributes.get(AT)
        if len(attributes) != 1 or type(at) is not IntAttr:
            raise NotWritten(f"{op.name} has attributes the twin has no number for")
        noted = (1, _address(at.data))
    properties = op.properties
    names = tuple(properties)
    held: Any
    if kind in (READ, WRITE, INPUT) and names == ("varnode",):
        return (*noted, 1, *_place(properties["varnode"], space_of))
    if kind == CALL and names in _CALL_NAMES:
        held = properties["target"]
        if type(held) is IntAttr and len(names) == 1:
            return (*noted, 2, _address(held.data))
        if type(held) is IntAttr and len(names) == 2:
            outputs = _places(properties["outputs"], space_of)
            return (*noted, 8, 1, _address(held.data), *outputs)
        if type(held) is IntAttr:
            inputs = _places(properties["inputs"], space_of)
            outputs = _places(properties["outputs"], space_of)
            return (*noted, 3, 1, _address(held.data), *inputs, *outputs)
    elif kind == CALLIND and names == ("inputs", "outputs"):
        inputs = _places(properties["inputs"], space_of)
        return (*noted, 3, 0, 0, *inputs, *_places(properties["outputs"], space_of))
    elif kind == CALLIND and names == ("outputs",):
        return (*noted, 8, 0, 0, *_places(properties["outputs"], space_of))
    elif kind == HIGH_CALL and names == ("callee",):
        held = properties["callee"]
        if type(held) is StringAttr:
            return (*noted, 6, text_number(held.data))
    elif kind == HIGH_VAR and names == ("offset", "size"):
        held = [part.data for part in properties.values() if type(part) is IntAttr]
        if len(held) == 2 and all(part in _SIGNED_WORDS for part in held):
            return (*noted, 7, *held)
    elif kind == CALLOTHER and names == ("userop",):
        held = properties["userop"]
        if type(held) is StringAttr:
            return (*noted, 4, text_number(held.data))
    elif kind == JUMPIND and names == ("targets",):
        held = properties["targets"]
        if type(held) is ArrayAttr:
            targets = [target.data for target in held.data if type(target) is IntAttr]
            if len(targets) == len(held.data):
                return (*noted, 5, len(targets), *map(_address, targets))
    elif kind not in _CARRIES and names == _HELD_NAMES.get(kind, ()):
        return (*noted, 0)
    raise NotWritten(f"{op.name} has properties the twin has no number for")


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


def write(region: Region, spaces: Sequence[str] | None = None) -> Written:
    """Write `region` out. Raises `NotWritten` when the twin cannot take it.

    With `spaces`, the names of the language's address spaces in their order, what every
    operation carries is written as well, and `build` makes the function anew from the
    numbers. Only the classes the twin knows by name are written then.
    """
    # The record of what an operation carries, and the number it is written as.
    records: dict[tuple[int, ...], int] | None = None
    space_of: dict[str, int] = {}
    if spaces is not None:
        records = {}
        # A language's own space of that name comes before the stack frame's.
        space_of = {STACK: _FRAME, **{name: index for index, name in enumerate(spaces)}}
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
            found = len(types)
            by_value[kind] = found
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
                if records is not None:
                    if number >= OTHER:
                        raise NotWritten(f"{op.name} is of a class that is not made anew")
                    if (
                        op.attributes
                        or number in _CARRIES
                        or len(op.properties) != (number in _HELD_NAMES)
                    ):
                        record = _record(op, number, space_of)
                        add(records.setdefault(record, len(records) + 1))
                    else:
                        # It carries nothing, or only what the twin holds itself.
                        add(0)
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

    head = [VERSION, len(widths), *widths]
    if records is None:
        head.append(len(_OTHERS))
        for ends, dead in _OTHERS:
            head += (ends, dead)
        head.append(-1)
    else:
        if -1 in widths:
            raise NotWritten("a value of a type that is no plain integer")
        # No operation of a class known only by its facts was written.
        head += (0, len(records))
        for record in records:
            head += (len(record), *record)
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
    # The lowest bit: a step that looked at more says so in the bits above it.
    rested = bool(answer[1] & 1)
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
        at = _put_block(block, answer, at + 1, values, arguments, ops, kept_ops, kept_values)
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
    _let_go(written, alive_ops, alive_values, kept_blocks)
    return rested


def _put_block(
    block: Block,
    answer: Sequence[int],
    at: int,
    values: list[Any],
    arguments: Mapping[int, Attribute],
    ops: Sequence[Operation],
    kept_ops: list[Operation],
    kept_values: list[SSAValue],
) -> int:
    """Give `block` the arguments and the operations `answer` lists for it from `at` on.

    `values` holds None for a new argument until its block is read, and `arguments` its
    type. What the block then holds is added to `kept_ops` and `kept_values`. Gives where
    the numbers of the block end.
    """
    size = answer[at]
    at += 1
    own: list[BlockArgument] = []
    for index, number in enumerate(answer[at : at + size]):
        argument: Any = values[number]
        if argument is None:
            argument = BlockArgument(arguments[number], block, index)
            values[number] = argument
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
    if before is None:
        block._first_op = None
    else:
        before._next_op = None
    block._last_op = before
    return at + size


def _let_go(
    written: Written,
    alive_ops: set[Operation],
    alive_values: set[SSAValue],
    kept_blocks: Sequence[Block],
) -> None:
    """Leave of what was written and is gone what xDSL would have left of it."""
    for op in written.ops:
        if op not in alive_ops:
            op.parent = None
            op._prev_op = None
            op._next_op = None
            for use in op._operand_uses:
                use._prev_use = None
                use._next_use = None
            for branch in op._successor_uses:
                branch._prev_use = None
                branch._next_use = None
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


def exits_of(written: Written) -> Callable[[int], int]:
    """A number for the kind of way out an operation is, for the twin to ask by.

    Two operations get one number exactly when they have one name and their attributes
    and properties are equal and in the same order, which is what
    `cfg_to_scf._ExitCombiner` asks of two ways out besides what they read and make.
    Where a return came from is left out: the pass drops that before it lifts, and
    the twin works on a function no object of which was changed. Zero is for a
    `func.return` that carries nothing, the one way out the twin makes itself.
    """
    numbers: dict[Any, int] = {(func.ReturnOp.name, (), ()): 0}
    ops = written.ops

    def exits(index: int) -> int:
        op = ops[index]
        attributes = op.attributes
        if type(op) is ReturnOp and AT in attributes:
            attributes = {name: held for name, held in attributes.items() if name != AT}
        carried = (op.name, tuple(op.properties.items()), tuple(attributes.items()))
        return numbers.setdefault(carried, len(numbers))

    return exits


def put_nested(region: Region, written: Written, answer: list[int]) -> None:
    """Give `region` the shape `answer` describes, region by region.

    Only an answer of that layout may be put: the caller reads its first number. What
    is gone is left as `put` leaves it.
    """
    assert answer[0] == 2
    at = 2
    types = list(written.types)
    count = answer[at]
    at += 1
    for width in answer[at : at + count]:
        types.append(IndexType() if width == _INDEX else _type_of(width))
    at += count

    ops = list(written.ops)
    count = answer[at]
    at += 1
    for _ in range(count):
        kind, size = answer[at], answer[at + 1]
        at += 2
        result_types = [types[number] for number in answer[at : at + size]]
        at += size
        made: Operation
        if kind in (CONST, ARITH_CONSTANT):
            (kind_of_result,) = result_types
            assert isinstance(kind_of_result, IntegerType)
            width = kind_of_result.width.data
            whole = 0
            for shift in range(0, 64 * words_of(width), 64):
                whole |= (answer[at] & _WORD) << shift
                at += 1
            if kind == CONST:
                made = ConstOp.create(
                    properties={"value": _number(whole, width // 8)}, result_types=result_types
                )
            else:
                made = arith.ConstantOp.from_int_and_width(whole, width)
        elif kind == INDEX_SWITCH:
            size = answer[at]
            cases = DenseArrayBase.from_list(i64, answer[at + 1 : at + 1 + size])
            at += 1 + size
            made = scf.IndexSwitchOp.create(result_types=result_types, properties={"cases": cases})
        elif kind in COMPUTE:
            made = COMPUTE[kind].create(result_types=result_types)
        else:
            # What a class always carries (that a poison is one, the flags of a cut
            # that has none) xDSL gives an operation as it is made.
            made = MADE[kind].create(result_types=result_types)
        ops.append(made)

    # A new argument has no object until its block is read, and holds its place with None.
    values: list[Any] = list(written.values)
    arguments: dict[int, Attribute] = {}
    count = answer[at]
    at += 1
    for _ in range(count):
        if answer[at] == 0:
            values.append(ops[answer[at + 1]].results[answer[at + 2]])
            at += 3
        else:
            arguments[len(values)] = types[answer[at + 1]]
            values.append(None)
            at += 2

    blocks = [*written.blocks, *(Block() for _ in range(answer[at]))]
    count = answer[at + 1]
    at += 2
    kept_blocks: list[Block] = []
    kept_ops: list[Operation] = []
    kept_values: list[SSAValue] = []
    for index in range(count):
        holder, size = answer[at], answer[at + 1]
        at += 2
        # The function's own region comes first, and no operation holds it.
        assert (holder == -1) == (index == 0), (holder, index)
        inner = region
        if index:
            inner = Region()
            ops[holder].add_region(inner)
        before_block: Block | None = None
        for _ in range(size):
            block = blocks[answer[at]]
            at = _put_block(block, answer, at + 1, values, arguments, ops, kept_ops, kept_values)
            block.parent = inner
            block._prev_block = before_block
            if before_block is None:
                inner._first_block = block
            else:
                before_block._next_block = block
            before_block = block
            # Nothing that is left leads to a block.
            block.first_use = None
            kept_blocks.append(block)
        if before_block is None:
            inner._first_block = None
        else:
            before_block._next_block = None
        inner._last_block = before_block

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
        assert not op._successors, op.name
    for value in kept_values:
        size = answer[at]
        at += 1
        stop = at + 2 * size
        value.first_use = _linked(
            [ops[answer[i]]._operand_uses[answer[i + 1]] for i in range(at, stop, 2)]
        )
        at = stop
    assert at == len(answer), (at, len(answer))
    _let_go(written, set(kept_ops), set(kept_values), kept_blocks)


@lru_cache(maxsize=64)
def _type_of(width: int) -> IntegerType:
    """The plain integer type `width` bits wide, as the dialect's own code makes it."""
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


def _carried(
    record: Sequence[int], spaces: Sequence[str]
) -> tuple[dict[str, Attribute], dict[str, Attribute]]:
    """The attributes and the properties a record stands for, as `_record` wrote it."""
    read = iter(record)
    take = read.__next__

    def address() -> int:
        return take() & _WORD

    def place() -> VarnodeAttr:
        space, offset, size = take(), take(), take()
        if space == _FRAME:
            return VarnodeAttr.of(STACK, offset, size)
        return VarnodeAttr.of(spaces[space], offset & _WORD, size)

    def places() -> ArrayAttr[VarnodeAttr]:
        return ArrayAttr([place() for _ in range(take())])

    noted, at = take(), address()
    attributes: dict[str, Attribute] = {AT: _noted(at)} if noted else {}
    properties: dict[str, Attribute] = {}
    form = take()
    if form == 1:
        properties["varnode"] = place()
    elif form == 2:
        properties["target"] = _noted(address())
    elif form == 3:
        known, target = take(), address()
        if known:
            properties["target"] = _noted(target)
        properties["inputs"] = places()
        properties["outputs"] = places()
    elif form == 4:
        properties["userop"] = StringAttr(_TEXTS[take()])
    elif form == 5:
        properties["targets"] = ArrayAttr([_noted(address()) for _ in range(take())])
    elif form == 6:
        properties["callee"] = StringAttr(_TEXTS[take()])
    elif form == 7:
        properties["offset"] = IntAttr(take())
        properties["size"] = IntAttr(take())
    elif form == 8:
        known, target = take(), address()
        if known:
            properties["target"] = _noted(target)
        properties["outputs"] = places()
    else:
        assert form == 0, form
    assert next(read, None) is None, record
    return attributes, properties


_NOTHING_READ: SSAValues[SSAValue] = SSAValues()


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


def build(region: Region, numbers: Sequence[int], spaces: Sequence[str]) -> None:
    """Make the function `numbers` describe, and have `region` hold it in place of its own.

    `numbers` are a function as `write` gives one with `spaces`. Nothing of what the
    region held is read or changed: its blocks only leave it.
    """
    assert numbers[0] == VERSION
    count = numbers[1]
    at = 2 + count
    types = [_type_of(width) for width in numbers[2:at]]
    # No class known only by its facts is written with records, so none has to be made.
    assert numbers[at] == 0, numbers[at]
    count = numbers[at + 1]
    at += 2
    carried = [({}, {})]
    for _ in range(count):
        stop = at + 1 + numbers[at]
        carried.append(_carried(numbers[at + 1 : stop], spaces))
        at = stop

    blocks = [Block() for _ in range(numbers[at])]
    at += 1
    ops: list[Operation] = []
    values: list[SSAValue] = []
    # What each operation reads and where it leads, as numbers, until all are made.
    wiring: list[tuple[Sequence[int], Sequence[int]]] = []
    for block in blocks:
        stop = at + 1 + numbers[at]
        own = tuple(
            [
                BlockArgument(types[kind], block, index)
                for index, kind in enumerate(numbers[at + 1 : stop])
            ]
        )
        block._args = own
        values += own
        at = stop + 1
        before: Operation | None = None
        for _ in range(numbers[stop]):
            kind = numbers[at]
            attributes, properties = carried[numbers[at + 1]]
            stop = at + 3 + numbers[at + 2]
            read = numbers[at + 3 : stop]
            at = stop + 1 + numbers[stop]
            result_types = tuple([types[number] for number in numbers[stop + 1 : at]])
            stop = at + 1 + numbers[at]
            led = numbers[at + 1 : stop]
            at = stop
            if kind == CONST:
                width = result_types[0].width.data
                assert width % 8 == 0, width
                whole = 0
                for shift in range(0, 64 * words_of(width), 64):
                    whole |= (numbers[at] & _WORD) << shift
                    at += 1
                properties = {"value": _number(whole, width // 8)}
            op = bare(_CLASS_OF[kind], result_types, properties, attributes)
            op.parent = block
            op._prev_op = before
            if before is None:
                block._first_op = op
            else:
                before._next_op = op
            before = op
            ops.append(op)
            wiring.append((read, led))
            values += op.results
        block._last_op = before

    for op, (read, led) in zip(ops, wiring, strict=True):
        if read:
            op._operands = SSAValues([values[number] for number in read])
            op._operand_uses = tuple([_Operand(op, index) for index in range(len(read))])
        if led:
            successors = tuple([blocks[number] for number in led])
            op._successors = successors
            op._successor_uses = tuple([_Successor(op, index) for index in range(len(led))])
            if type(op) is cf.ConditionalBranchOp:
                # It says how many values it hands each way, as `Edge.assign` has it say.
                op.properties[_SEGMENTS] = _segments(
                    len(successors[0]._args), len(successors[1]._args)
                )

    for value in values:
        stop = at + 1 + 2 * numbers[at]
        value.first_use = _linked(
            [ops[numbers[i]]._operand_uses[numbers[i + 1]] for i in range(at + 1, stop, 2)]
        )
        at = stop
    for block in blocks:
        stop = at + 1 + 2 * numbers[at]
        block.first_use = _linked(
            [ops[numbers[i]]._successor_uses[numbers[i + 1]] for i in range(at + 1, stop, 2)]
        )
        at = stop
    assert at == len(numbers), (at, len(numbers))

    for old in tuple(region.blocks):
        old.parent = None
        old._prev_block = None
        old._next_block = None
    before_block: Block | None = None
    for block in blocks:
        block.parent = region
        block._prev_block = before_block
        if before_block is None:
            region._first_block = block
        else:
            before_block._next_block = block
        before_block = block
    if before_block is None:
        region._first_block = None
    region._last_block = before_block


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
