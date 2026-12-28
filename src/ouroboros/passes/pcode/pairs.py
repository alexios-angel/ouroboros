"""Finds the results that take two registers.

A number of 128 bits in a 64-bit program, and a small structure, comes back half in
one register and half in another. The code of a function does not say that it hands
one back, as any function may leave something in the second register. It shows where
the two are the halves of one sum or product, and where a caller reads the second
register after the call. So every call is given the register as a result. Where it is
read, the call is made to hand back one number twice as wide, and the callee is noted,
for the pipeline to do it again with both halves returned.

The compiler has functions of its own for arithmetic on such numbers, and no program
calls them by name in its source. A call of one is written as the arithmetic it does.
"""

from __future__ import annotations

from typing import Any

from xdsl.ir import Operation, Region, SSAValue

from ouroboros.dialects.pcode import (
    CallIndOp,
    CallOp,
    ConstOp,
    ReturnOp,
    UndefOp,
    compute,
    constant,
    int_type,
    size_of,
)
from ouroboros.passes.pcode.reals import ANY_CALL, untouched
from ouroboros.passes.pcode.rules import match
from ouroboros.passes.pcode.ssa import Key
from ouroboros.sleigh.types import OPCODE_NUMBERS

PIECE, SUBPIECE = OPCODE_NUMBERS["PIECE"], OPCODE_NUMBERS["SUBPIECE"]
# What is known of the registers a callee gives something back in. The compiled twin
# knows these by their numbers.
#
#   NOTHING  a library's header says that it gives nothing
#   ONE      a library's header names a type that fits one register
#   PAIR     both registers hold the one result
#   KEPT     the second register still holds what it did before the call
#   UNKNOWN  one register holds the result, unless the caller reads the second
NOTHING, ONE, PAIR, KEPT, UNKNOWN = range(5)
# The compiler's own functions for numbers of two registers: the arithmetic each does. The
# end of the name says how many bytes wide the numbers are.
ARITHMETIC = {
    "__udiv": "INT_DIV", "__umod": "INT_REM", "__div": "INT_SDIV", "__mod": "INT_SREM",
    "__mul": "INT_MULT",
}  # fmt: skip
WIDTHS = {"di3": 8, "ti3": 16}


def arithmetic_of(name: str | None, word: int) -> int | None:
    """The operation the compiler's function `name` does on numbers of two words of `word`
    bytes, when it is one of those."""
    # Zig writes the file each of them is in before its name.
    plain = (name or "").rpartition(".")[2]
    operation = ARITHMETIC.get(plain[:-3])
    return OPCODE_NUMBERS[operation] if operation and WIDTHS.get(plain[-3:]) == 2 * word else None


def give_halves(op: Operation, both: SSAValue) -> None:
    """Have what read the two registers after the call `op` read the halves of `both`."""
    block = op.parent
    assert block is not None
    low, *_, high = op.results
    for half, start in ((low, 0), (high, size_of(low))):
        if half.uses:
            skipped = ConstOp.of(start, 4)
            cut = compute(SUBPIECE, [both, skipped.result], size_of(half))
            block.insert_ops_before([skipped, cut], op)
            half.replace_all_uses_with(cut.result)
    forget(op, op.results)


def forget(op: Operation, results: Any) -> None:
    """Have what reads these results of the call `op` read nothing known."""
    block = op.parent
    assert block is not None
    for result in results:
        if result.uses:
            nothing = UndefOp.build(result_types=[result.type])
            block.insert_op_before(nothing, op)
            result.replace_all_uses_with(nothing.results[0])


def is_leftover(value: SSAValue) -> bool:
    """Whether a value is what a call left in the second register of a result, which it is
    not known to have put there."""
    return isinstance(value.owner, ANY_CALL) and value in value.owner.results[2:]


def without_leftovers(op: Operation, kept: list[SSAValue]) -> list[SSAValue]:
    """What the call `op` is thought to pass, where nothing says so but the registers that
    are set: one between them that an earlier call left something in is not read by that."""
    block = op.parent
    assert block is not None
    given = []
    for value in kept:
        if is_leftover(value):
            nothing = UndefOp.build(result_types=[value.type])
            block.insert_op_before(nothing, op)
            value = nothing.results[0]
        given.append(value)
    return given


def do_arithmetic(op: Operation, operation: int, words: list[SSAValue]) -> None:
    """Write a call that does arithmetic on two numbers, each given as its low word and its
    high one, as that arithmetic."""
    block = op.parent
    assert block is not None
    width = 2 * size_of(words[0])
    sides = [compute(PIECE, [words[i + 1], words[i]], width) for i in (0, 2)]
    made = compute(operation, [side.result for side in sides], width)
    block.insert_ops_before([*sides, made], op)
    give_halves(op, made.result)
    block.erase_op(op)


def with_pair(op: Operation) -> None:
    """Make a call hand back one number as wide as both registers."""
    assert isinstance(op, ANY_CALL)
    block = op.parent
    assert block is not None
    made = type(op).build(
        operands=[*([op.callee] if isinstance(op, CallIndOp) else []), list(op.arguments)],
        properties=dict(op.properties),
        attributes=dict(op.attributes),
        result_types=[[int_type(2 * size_of(op.results[0]))]],
    )
    block.insert_op_before(made, op)
    give_halves(op, made.results[0])
    block.erase_op(op)


def before_call(op: CallOp | CallIndOp) -> SSAValue | None:
    """What the second result register holds as the call `op` is made."""
    outputs = [attr.key for attr in op.outputs.data] if op.outputs else []
    held = zip(op.inputs or (), op.arguments, strict=True)
    return next((v for a, v in held if len(outputs) > 2 and a.key == outputs[2]), None)


def settle(op: Operation, gives: int, before: SSAValue | None) -> None:
    """Give up the results of a call that its callee is known not to give."""
    if gives == NOTHING:
        forget(op, op.results)
    elif len(op.results) > 2:
        if gives == PAIR:
            with_pair(op)
        elif gives == KEPT and before is not None:
            op.results[2].replace_all_uses_with(before)
        elif gives != UNKNOWN:
            forget(op, op.results[2:])


def find_pairs(region: Region, targets: dict[Operation, int]) -> list[int]:
    """Make each call whose second register is read hand back both as one number. Gives the
    functions called so, of the `targets` known for the calls."""
    found = set()
    for op in [op for op in region.walk() if isinstance(op, ANY_CALL)]:
        if len(op.results) < 3 or not op.results[2].uses:
            continue
        if op in targets:
            found.add(targets[op])
        with_pair(op)
    return sorted(found)


def has_low_half(wide: SSAValue, half: SSAValue) -> bool:
    """Whether the low half of a wide number is `half`: the number is joined of halves, or
    is a narrow one widened, or both are constants."""
    known = constant(wide)
    if known is not None:
        return constant(half) == known & ((1 << 8 * size_of(half)) - 1)
    parts = match(wide, "PIECE") or match(wide, "INT_ZEXT") or match(wide, "INT_SEXT")
    return parts is not None and parts[-1] is half


def is_upper_half(high: SSAValue, low: SSAValue) -> bool:
    """Whether two values are the halves of one product, sum or difference, as the machine
    works them out. Nobody has the upper half worked out who does not want it."""
    top = match(high, "SUBPIECE")
    if top is not None:
        whole, part = match(top[0], "INT_MULT"), match(low, "INT_MULT")
        if whole is None or part is None:
            return False
        return all(has_low_half(wide, half) for wide, half in zip(whole, part, strict=True))
    for name, flag in (("INT_ADD", "INT_CARRY"), ("INT_SUB", "INT_LESS")):
        part = match(low, name)
        widened = [match(side, "INT_ZEXT") for side in match(high, name) or ()]
        carried = [match(wide[0], flag) for wide in widened if wide]
        if part is not None and any(over and list(over) == list(part) for over in carried):
            return True
    return False


def join_returns(region: Region, second: Key | None, wanted: bool) -> dict[str, bool]:
    """Have the returns, which read both registers, hand back what the function gives: one
    number of the two where a caller `wanted` it or the two are the halves of one, and
    else what the first holds.

    What the signature says of that: `pair`, or `keeps` for a function whose callers want
    the second register and which leaves it as it was.
    """
    exits = [op for op in region.walk() if isinstance(op, ReturnOp) and len(op.values) > 2]
    keeps = all(untouched(op.values[2], second) for op in exits)
    halves = bool(exits) and all(is_upper_half(op.values[2], op.values[0]) for op in exits)
    pair = halves or (wanted and not keeps)
    for op in exits:
        _hand_back(op, pair)
    if pair:
        return {"pair": True}
    return {"keeps": True} if wanted and exits else {}


def _hand_back(op: ReturnOp, pair: bool) -> None:
    """Have a return that reads both registers hand back one number of the two where they are
    a `pair`, and else what the first holds."""
    block = op.parent
    assert block is not None
    low, real, high = op.values
    kept = [low, real]
    if pair:
        both = compute(PIECE, [high, low], 2 * size_of(low))
        block.insert_op_before(both, op)
        kept = [both.result]
    made = ReturnOp.build(
        operands=[kept], properties=dict(op.properties), attributes=dict(op.attributes)
    )
    block.insert_op_before(made, op)
    block.erase_op(op)
