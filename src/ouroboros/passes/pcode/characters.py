"""Names the test of a character that a header wrote out: `isdigit(c)`.

The headers of glibc make `isdigit(c)` a look into the table that `__ctype_b_loc` gives the
address of: there are 16 bits for each character, one for each kind it may be of. The function
of that name gives the same bit, so what the code makes of it stays as it is.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple, cast

from xdsl.dialects.builtin import StringAttr
from xdsl.ir import Block, Operation, Region, SSAValue, Use
from xdsl.rewriter import InsertPoint, Rewriter
from xdsl.traits import Pure

from ouroboros.dialects import high
from ouroboros.dialects.pcode import (
    Compute,
    ConstOp,
    LoadOp,
    compute,
    constant,
    int_type,
    size_of,
)
from ouroboros.passes.pcode.rules import match, name_of
from ouroboros.sleigh.types import OPCODE_NUMBERS

# The function that tells each bit of the table, as a little-endian machine reads it.
KINDS = {
    **{1 << 0: "isblank", 1 << 1: "iscntrl", 1 << 2: "ispunct", 1 << 3: "isalnum"},
    **{1 << 8: "isupper", 1 << 9: "islower", 1 << 10: "isalpha", 1 << 11: "isdigit"},
    **{1 << 12: "isxdigit", 1 << 13: "isspace", 1 << 14: "isprint", 1 << 15: "isgraph"},
}


class Bits(NamedTuple):
    """Some bits of the table: the value they are in, where its lowest is in the table, and
    which of its own they are."""

    value: SSAValue
    at: int
    mask: int


def name_characters(region: Region) -> bool:
    """Call the function for each bit of the table that is asked for by itself; whether there
    was any."""
    loads = [op for op in region.walk() if isinstance(op, LoadOp) and size_of(op.result) == 2]
    looks = [(looked_up(load.address), asked(load.result, 0)) for load in loads]
    found = [(who, asks) for who, all_asks in looks if who is not None for asks in all_asks]
    named = [(who, bits) for who, bits in found if bits.mask << bits.at in KINDS]
    for who, bits in named:
        told(who, bits)
    # What nothing asks for any more goes, the last made first: the looks, then the table.
    for op in reversed(list(region.walk()) if named else []):
        gone = isinstance(op, LoadOp) or is_table(op) or op.has_trait(Pure)
        if gone and not any(result.uses for result in op.results):
            Rewriter.erase_op(op)
    return bool(named)


def is_table(op: Operation | Block) -> bool:
    return isinstance(op, high.CallOp) and op.callee.data == "__ctype_b_loc"


def looked_up(address: SSAValue) -> SSAValue | None:
    """The character whose place in the table an address is."""
    if isinstance(address.owner, high.ArrayIndexOp):
        index = address.owner
        return index.index if index.scale.data == 2 and of_table(index.base) else None
    sides = match(address, "INT_ADD") or ()
    for base, other in (sides, sides[::-1]) if sides else ():
        twice = match(other, "INT_ADD")
        if of_table(base) and twice is not None and twice[0] is twice[1]:
            return twice[0]
    return None


def of_table(base: SSAValue) -> bool:
    load = base.owner
    return isinstance(load, LoadOp) and is_table(load.address.owner)


def asked(value: SSAValue, at: int) -> Iterator[Bits]:
    """What is made of some of the bits of `value`, whose lowest is the bit `at` of the table."""
    for op in dict.fromkeys(use.operation for use in value.uses):
        if not isinstance(op, Compute) or op.operands[0] is not value:
            continue
        name, by = name_of(op.results[0]), constant(op.operands[-1])
        if name == "INT_ZEXT":
            yield from asked(op.results[0], at)
        elif by is not None and name in ("SUBPIECE", "INT_RIGHT", "INT_SRIGHT"):
            yield from asked(op.results[0], at + by * (8 if name == "SUBPIECE" else 1))
        elif by is not None and name == "INT_AND":
            yield Bits(op.results[0], at, by)


def told(character: SSAValue, bits: Bits) -> None:
    """Take a bit of the table from what the function gives, which has it in the same place."""
    test, at, mask = bits
    before = InsertPoint.before(cast(Operation, test.owner))

    def put[T: Operation](op: T) -> T:
        Rewriter.insert_op(op, before)
        return op

    # Of a value and a number; what comes to nothing, as a part that is all, is simplified.
    def made(opcode: str, value: SSAValue, number: int, size: int) -> SSAValue:
        by = put(ConstOp.of(number, 4)).result
        return put(compute(OPCODE_NUMBERS[opcode], [value, by], size)).results[0]

    given = made("SUBPIECE", character, 0, 4)
    name = {"callee": StringAttr(KINDS[mask << at])}
    call = high.CallOp.build(operands=[[given]], properties=name, result_types=[[int_type(4)]])
    bit = put(call).res[0]
    if mask == 1 or all(map(asks_for_zero, test.uses)):
        bit = put(
            compute(OPCODE_NUMBERS["INT_ZEXT"], [made("INT_NOTEQUAL", bit, 0, 1)], 4)
        ).results[0]
    elif at:
        bit = made("INT_RIGHT", bit, at, 4)
    test.replace_all_uses_with(made("SUBPIECE", bit, 0, size_of(test)))


def asks_for_zero(use: Use) -> bool:
    """Whether a value is only compared with 0."""
    result = use.operation.results[0] if use.operation.results else None
    equal = result is not None and name_of(result) in ("INT_EQUAL", "INT_NOTEQUAL")
    return equal and constant(use.operation.operands[1 - use.index]) == 0
