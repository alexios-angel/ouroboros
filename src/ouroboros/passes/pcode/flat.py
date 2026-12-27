"""A function's region written out as numbers, and the layout of those numbers.

The compiled twins of the decompiler's passes work on a copy of the function that holds
no Python object. `write` makes that copy, and `put` of `rebuild.py` gives the function
the shape an answer describes. Between the two nothing on the Python side is touched, so
an answer that says "not done" leaves the function exactly as it was and the Python runs
instead.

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
from typing import Any

from xdsl.dialects import arith, cf, func, scf, ub
from xdsl.dialects.builtin import (
    UNKNOWN_LOC,
    ArrayAttr,
    IntAttr,
    IntegerType,
    Signedness,
    StringAttr,
)
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    AT,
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
)
from ouroboros.dialects.upstream import IndexCastUIOp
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
