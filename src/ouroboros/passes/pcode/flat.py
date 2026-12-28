"""A function's region written out as numbers, and the layout of those numbers.

The compiled twins of the decompiler's passes work on a copy of the function that holds
no Python object. `write` makes that copy, and `put` of `rebuild.py` gives the function
the shape an answer describes. Between the two nothing on the Python side is touched, so
an answer that says "not done" leaves the function exactly as it was and the Python runs
instead.

Both are lists of whole numbers.

What is written:

    5 (the version of this layout)
    how many types, then for each its width in bits, or -1 when it is no plain integer
    how many other classes, then for each: whether it ends a block, whether it is dead
        once nothing reads it
    1 when all that the operations carry is written; or 0 when only what the twin cannot
        do without is (a constant's number, how many values a branch hands each way, and
        where a computed jump goes), and it asks for the rest
    how many blocks, then for each block:
        how many arguments, then the type of each
        how many operations, then for each operation:
            its class
            how many things it carries, then for each: which it is, and what it holds
            how many operands, then the value each reads
            how many results, then the type of each
            how many successors, then the block each is
    for each value, in the order made (a block's arguments, then the results of its
        operations): how many readers, then for each the operation and which operand
    for each block: how many branches lead to it, then for each the operation and
        which successor

A class is the p-code number of a computation; 200 and upward for the operations the
compiled side has in its tables (`_ouro.OPERATIONS`), in their order; or 1000 and upward
for the other classes, in the order their facts are given.

What an operation carries is named by a number: 0 is the address of the instruction the
operation came from (`at`), and from 1 on its properties are counted as its table has
them. They go in that order, which is the order the dialects' own code gives them: it is
part of what the Python compares when it asks whether two operations carry the same.
What one holds is its form and then:

    0  nothing: it is there, which is all it says
    1  a whole number with a sign
    2  an address, or anything else that is 64 bits and no sign
    3  a text: how many bytes it is in UTF-8, and each
    4  a place: its space, by its place among the language's spaces, its offset and its
       size. A slot of the stack frame is in no space of the language: it has -1 for its
       space, and its offset is counted from the stack pointer on entry and may be below
       zero
    5  several of these: how many, and each with its form
    6  small counts: how many, and each
    7  whole numbers with a sign, or addresses: how many, and each
    8  a constant's number: how many 64-bit words it is, and each, the lowest first

With all of it written, the numbers are all of the function, and `build` makes it anew
from them. A twin that works on a function no Python object was made for answers in this
same layout.

What comes back, when the twin did the work (when it did not, it gives its reason in
words and no numbers):

    1
    what the step answered: for `simplify`, 1 when the function came to rest; where
        it also looked at what is left for the folds of `known_bits.settle`, the
        bit of each fold that would find nothing is added
    how many new types, then the width of each
    how many new operations, then for each: its class and what it carries, as they are
        written, then how many results it has and the type of each
    how many new values, then for each: 0, the new operation that makes it and which
        of its results it is; or 1 and its type when it is a new argument of a block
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
    how many new operations and each, then how many new values and each, as above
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

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from xdsl.dialects import arith, cf, func, scf, ub
from xdsl.dialects.builtin import (
    UNKNOWN_LOC,
    ArrayAttr,
    DenseArrayBase,
    IntAttr,
    IntegerAttr,
    IntegerType,
    Signedness,
    StringAttr,
    UnitAttr,
)
from xdsl.ir import Attribute, Block, Operation, Region, SSAValue

from ouroboros import _ouro
from ouroboros.core.bits import as_signed
from ouroboros.dialects.high import High
from ouroboros.dialects.pcode import (
    AT,
    NUMBER_OF,
    BranchIndOp,
    Compute,
    ConstOp,
    Pcode,
    ReturnOp,
    VarnodeAttr,
)
from ouroboros.dialects.upstream import IndexCastUIOp
from ouroboros.passes.graph.simplify_regions import _FACTS, _learn
from ouroboros.passes.pcode.ssa import STACK

VERSION = 5
# The classes the compiled side has in its tables are numbered from here, and those it
# knows nothing more of from there.
NAMED = 200
OTHER = 1000
# The forms of what an operation carries.
UNIT, INT, ADDRESS, TEXT, PLACE, LIST, COUNTS, INTS, NUMBER = range(9)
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

# The operations the tables have. The Python writes the first of them by their names;
# the others only a twin makes, and only an answer names.
_WRITTEN: tuple[type[Operation], ...] = (
    *(made for made in Pcode.operations if made not in NUMBER_OF),
    *High.operations,
    cf.BranchOp,
    cf.ConditionalBranchOp,
)
_MADE: tuple[type[Operation], ...] = (
    cf.SwitchOp,
    scf.IfOp,
    scf.WhileOp,
    scf.IndexSwitchOp,
    scf.YieldOp,
    scf.ConditionOp,
    arith.ConstantOp,
    arith.TruncIOp,
    arith.XOrIOp,
    IndexCastUIOp,
    ub.PoisonOp,
    func.ReturnOp,
)
_TABLE: dict[str, Any] = {
    name: (NAMED + place, *rest) for place, (name, *rest) in enumerate(_ouro.OPERATIONS)
}
# The class of each number, for whoever makes operations from numbers.
CLASS_OF: dict[int, Any] = {number: made for made, number in NUMBER_OF.items()} | {
    _TABLE[made.name][0]: made for made in (*_WRITTEN, *_MADE)
}
# What an operation of a class may carry, by the class's number: the name of each
# property and, in a word, what it holds. A computation carries nothing.
CARRIES: dict[int, tuple[tuple[str, str], ...]] = {
    number: tuple((name, holds) for name, holds, _optional in carries)
    for number, _reads, _makes, carries, _does in _TABLE.values()
}
# Those of them that it can't be without.
_NEEDS: dict[int, set[str]] = {
    number: needed
    for number, _reads, _makes, carries, _does in _TABLE.values()
    if (needed := {name for name, _holds, optional in carries if not optional})
}
_NAMED: dict[type, int] = NUMBER_OF | {made: _TABLE[made.name][0] for made in _WRITTEN}
CONST, SPLIT = _NAMED[ConstOp], _NAMED[cf.ConditionalBranchOp]
# What the twin takes for granted of a class it knows by name: how many successors it
# hands values to, whether it ends a block, and whether it is dead once nothing reads
# it. A computation is taken for one that does nothing but compute.
_COMPUTES = (0, False, True)
_DOES = {"computes": _COMPUTES, "acts": (0, False, False), "ends": (0, True, False)}
_GRANTED: dict[type, tuple[int, bool, bool]] = {
    made: _DOES[_TABLE[made.name][-1]] for made in _WRITTEN
} | {cf.BranchOp: (1, True, False), cf.ConditionalBranchOp: (2, True, False)}
# The Python asks whether an operation is one of these or of a class made from one.
# The twin goes by the class itself, so a class made from one of them is not written.
_KNOWN = (Compute, *_GRANTED)
# The branches that hand values to the blocks they lead to.
_HANDS = (cf.BranchOp, cf.ConditionalBranchOp)
# The property the twin holds itself for a class, which is written in any case, and what
# a class's properties are when it carries nothing more.
_HELD: dict[type, str] = {
    ConstOp: "value",
    cf.ConditionalBranchOp: _SEGMENTS,
    BranchIndOp: "targets",
}
_PLAIN = {made: ((held, None),) for made, held in _HELD.items()}
# The number of each class met so far, and the other classes in the order of theirs. A
# class gets its number when it is first met, which is when what is taken for granted of
# it is checked against what its traits say.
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


def _address(number: int) -> int:
    """An address or an offset, as one signed 64-bit word."""
    if not 0 <= number <= _WORD:
        raise NotWritten("an address that 64 bits do not hold")
    return as_signed(number, 64)


def _place(held: Any, space_of: Mapping[str, int]) -> tuple[int, int, int, int]:
    """A varnode as a place: the numbers of its space, its offset and its size."""
    if type(held) is not VarnodeAttr:
        raise NotWritten("a place that is no varnode")
    space, offset, size = held.key
    found = space_of.get(space)
    if found is None or not 0 <= size < 1 << 31:
        raise NotWritten(f"a place of {size} bytes in {space} has no number")
    if found == _FRAME:
        if offset not in _SIGNED_WORDS:
            raise NotWritten("a slot of the stack frame that 64 bits do not count to")
        return PLACE, found, offset, size
    return PLACE, found, _address(offset), size


def _text(text: str) -> list[int]:
    try:
        spelled = text.encode()
    except UnicodeEncodeError as error:
        raise NotWritten("a text that UTF-8 has no bytes for") from error
    return [TEXT, len(spelled), *spelled]


def _number(held: IntegerAttr[Any]) -> list[int]:
    """A constant's number, as many whole bytes as its type takes."""
    if not isinstance(held.type, IntegerType):
        raise NotWritten("a constant that is no plain integer")
    whole = held.value.data & ((1 << (8 * ((held.type.width.data + 7) // 8))) - 1)
    words = []
    while whole:
        words.append(as_signed(whole & _WORD, 64))
        whole >>= 64
    return [NUMBER, len(words), *words]


def _several(form: int, held: Iterable[Any], word: Callable[[int], int]) -> list[int]:
    """Several whole numbers, as an array of the dialects' own or one of MLIR's has them."""
    data = held.get_values() if isinstance(held, DenseArrayBase) else [one.data for one in held]
    return [form, len(data), *map(word, data)]


def _holds(what: str, held: Any, space_of: Mapping[str, int]) -> Iterable[int] | None:
    """What a property holds, its form first, or None when it isn't what the table says.

    `what` is the table's word for it.
    """
    match what, held:
        case "flag", UnitAttr():
            return (UNIT,)
        case "int", IntAttr() if held.data in _SIGNED_WORDS:
            return INT, held.data
        case "address", IntAttr():
            return ADDRESS, _address(held.data)
        case "text", StringAttr():
            return _text(held.data)
        case "place", _:
            return _place(held, space_of)
        case "places", ArrayAttr():
            places = [_place(place, space_of) for place in held]
            return [LIST, len(places), *(number for place in places for number in place)]
        case "places", _:
            raise NotWritten("the registers of a call are no list")
        case "counts" | "addresses", ArrayAttr() if not all(type(one) is IntAttr for one in held):
            return None
        case ("counts", ArrayAttr()) | ("handed", DenseArrayBase()):
            return _several(COUNTS, held, int)
        case "addresses", ArrayAttr():
            return _several(INTS, held, _address)
        case "number", IntegerAttr():
            return _number(held)
    return None


def _carried(op: Operation, number: int, space_of: Mapping[str, int]) -> list[int]:
    """What `op` carries: how many things, and each as its number and what it holds.

    Only the attributes and properties the dialects' own code gives an operation have
    numbers, and only in the order it gives them.
    """
    out = [len(op.attributes) + len(op.properties)]
    for name, held in op.attributes.items():
        if name != AT or type(held) is not IntAttr:
            raise NotWritten(f"{op.name} has attributes the twin has no number for")
        out += (0, ADDRESS, _address(held.data))
    known = _NEEDS.get(number, set()) <= op.properties.keys()
    # One walk of the table for all the properties, so that each is after the one before.
    table = enumerate(CARRIES.get(number, ()), start=1)
    for name, held in op.properties.items():
        place, what = next(((at, what) for at, (one, what) in table if one == name), (0, ""))
        holds = _holds(what, held, space_of)
        if holds is None:
            known = False
            break
        out += (place, *holds)
    if not known:
        raise NotWritten(f"{op.name} has properties the twin has no number for")
    return out


def _held_anyway(op: Operation) -> list[int]:
    """What the twin can't do without, when the rest of what `op` carries is not written."""
    held: Any = op.properties[_HELD[type(op)]]
    match op:
        case ConstOp():
            return [1, 1, *_number(held)]
        case BranchIndOp():
            return [1, 1, *_several(INTS, held, _address)]
    return [1, 1, *_several(COUNTS, held, int)]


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

    With `spaces`, the names of the language's address spaces in their order, all that
    every operation carries is written, and `build` makes the function anew from the
    numbers. Only the classes the twin knows by name are written then.
    """
    whole = spaces is not None
    # A language's own space of that name comes before the stack frame's.
    space_of = {STACK: _FRAME, **{name: index for index, name in enumerate(spaces or ())}}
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
                if whole and number >= OTHER:
                    raise NotWritten(f"{op.name} is of a class that is not made anew")
                if whole and (op.attributes or op.properties or number in _NEEDS):
                    extend(_carried(op, number, space_of))
                elif type(op) in _HELD:
                    extend(_held_anyway(op))
                else:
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
                    if type(op) in _HANDS:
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

    if whole and -1 in widths:
        raise NotWritten("a value of a type that is no plain integer")
    # Nothing of a class known only by its facts is in a function written whole.
    others = [] if whole else _OTHERS
    head = [VERSION, len(widths), *widths, len(others)]
    head += [fact for facts in others for fact in facts]
    head.append(int(whole))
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
